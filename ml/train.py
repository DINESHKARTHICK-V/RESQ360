"""Train and evaluate accident severity models for RESQ360 on US Accidents data."""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

import joblib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.model_selection import RandomizedSearchCV, StratifiedKFold, cross_validate, train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.tree import DecisionTreeClassifier

from ml.features import (
    CATEGORICAL_FEATURE_COLS,
    NUMERIC_FEATURE_COLS,
    ROAD_FEATURE_COLS,
    extract_features,
)

RANDOM_STATE = 42
TARGET_SAMPLE_SIZE = 300_000
CHUNK_SIZE = 500_000
CV_SUBSET_SIZE = 50_000
PERM_IMP_SUBSET_SIZE = 10_000

ROOT_DIR = Path(__file__).resolve().parent.parent
RAW_CSV_PATH = ROOT_DIR / "data" / "US_Accidents_March23.csv"
SAMPLE_CSV_PATH = ROOT_DIR / "data" / "sample_300k.csv"
MODELS_DIR = ROOT_DIR / "models"
RESULTS_DIR = ROOT_DIR / "results"

# DATA LEAKAGE CONTROL:
# We intentionally NEVER load or use End_Time, Weather_Timestamp, Description,
# Distance(mi), End_Lat, or End_Lng as features.
# - End_Time and Distance(mi) directly reflect how long and how far traffic was
#   disrupted, which is only known *after* the accident resolves and is closely
#   tied to the definition of Severity (traffic impact 1-4).
# - Weather_Timestamp is an auxiliary timestamp recorded after/around observation.
# - Description is post-hoc operator/text narrative that often contains phrases
#   directly revealing severity/lane-closure duration.
# Including any of these would cause severe target leakage and unrealistic accuracy.
RAW_USECOLS = [
    "ID",
    "Source",
    "Severity",
    "Start_Time",
    "Start_Lat",
    "Start_Lng",
    "City",
    "County",
    "State",
    "Zipcode",
    "Temperature(F)",
    "Wind_Chill(F)",
    "Humidity(%)",
    "Pressure(in)",
    "Visibility(mi)",
    "Wind_Speed(mph)",
    "Precipitation(in)",
    "Weather_Condition",
    *ROAD_FEATURE_COLS,
]

RAW_DTYPES = {
    "ID": "string",
    "Source": "string",
    "City": "string",
    "County": "string",
    "State": "string",
    "Zipcode": "string",
    "Weather_Condition": "string",
}


def set_seeds(seed: int = RANDOM_STATE) -> None:
    """Set deterministic random seeds for reproducibility."""
    random.seed(seed)
    np.random.seed(seed)


def load_or_create_stratified_sample() -> pd.DataFrame:
    """Load cached 300k sample or build one via chunked stratified reading."""
    if SAMPLE_CSV_PATH.exists():
        print(f"[Data] Loading cached stratified sample from {SAMPLE_CSV_PATH}")
        df = pd.read_csv(SAMPLE_CSV_PATH, dtype=RAW_DTYPES, low_memory=False)
        return df

    if not RAW_CSV_PATH.exists():
        raise FileNotFoundError(
            f"Dataset not found at {RAW_CSV_PATH}. Place US_Accidents_March23.csv there first."
        )

    print(f"[Data] Building stratified ~{TARGET_SAMPLE_SIZE:,} sample in chunks from {RAW_CSV_PATH}...")

    # Pass 1: Read only Severity in chunks to compute exact class indices without high RAM usage
    severity_chunks = []
    for chunk in pd.read_csv(
        RAW_CSV_PATH,
        usecols=["Severity"],
        dtype={"Severity": "int8"},
        chunksize=CHUNK_SIZE,
    ):
        severity_chunks.append(chunk["Severity"].to_numpy())

    all_severities = np.concatenate(severity_chunks)
    total_rows = len(all_severities)
    classes, counts = np.unique(all_severities, return_counts=True)
    print(f"[Data] Full dataset rows scanned: {total_rows:,}")
    for cls, cnt in zip(classes, counts):
        print(f"  Full Severity {cls}: {cnt:,} ({cnt / total_rows:.4%})")

    rng = np.random.default_rng(RANDOM_STATE)
    target_total = min(TARGET_SAMPLE_SIZE, total_rows)

    allocations = {
        int(cls): max(1, int(round(target_total * cnt / total_rows)))
        for cls, cnt in zip(classes, counts)
    }
    diff = target_total - sum(allocations.values())
    majority_cls = int(classes[np.argmax(counts)])
    allocations[majority_cls] += diff

    keep_mask = np.zeros(total_rows, dtype=bool)
    for cls in classes:
        cls_int = int(cls)
        cls_indices = np.flatnonzero(all_severities == cls_int)
        chosen = rng.choice(cls_indices, size=allocations[cls_int], replace=False)
        keep_mask[chosen] = True

    del all_severities, severity_chunks

    # Pass 2: Read only needed raw columns in chunks and filter via keep_mask
    sampled_parts = []
    offset = 0
    for idx, chunk in enumerate(
        pd.read_csv(
            RAW_CSV_PATH,
            usecols=RAW_USECOLS,
            dtype=RAW_DTYPES,
            chunksize=CHUNK_SIZE,
            low_memory=False,
        )
    ):
        n = len(chunk)
        chunk_mask = keep_mask[offset : offset + n]
        if chunk_mask.any():
            sampled_parts.append(chunk.iloc[chunk_mask].copy())
        offset += n
        if (idx + 1) % 4 == 0:
            print(f"  Processed {offset:,} / {total_rows:,} rows...")

    sample_df = pd.concat(sampled_parts, ignore_index=True)
    sample_df = sample_df.sample(frac=1.0, random_state=RANDOM_STATE).reset_index(drop=True)

    SAMPLE_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    sample_df.to_csv(SAMPLE_CSV_PATH, index=False)
    print(f"[Data] Cached stratified sample to {SAMPLE_CSV_PATH}")
    return sample_df


def preprocess_raw_dataframe(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Clean raw sample, drop IDs/high-cardinality columns, and extract features."""
    cleaned = df.drop_duplicates().copy()

    # Drop identifier and high-cardinality location columns; keep State
    cols_to_drop = [c for c in ("ID", "Source", "Description", "City", "County", "Zipcode") if c in cleaned.columns]
    cleaned = cleaned.drop(columns=cols_to_drop)

    # Extract leak-free temporal, weather-group, and road-flag features
    X = extract_features(cleaned)
    y = pd.to_numeric(cleaned["Severity"], errors="coerce")

    valid_mask = y.notna() & X["hour"].notna()
    X = X.loc[valid_mask].reset_index(drop=True)
    y = y.loc[valid_mask].astype("int64").reset_index(drop=True)
    return X, y


def build_preprocessor() -> ColumnTransformer:
    """Create ColumnTransformer (fitted on training split only)."""
    numeric_pipe = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
        ]
    )
    categorical_pipe = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="most_frequent")),
            ("onehot", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
        ]
    )
    road_pipe = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="most_frequent")),
        ]
    )

    return ColumnTransformer(
        transformers=[
            ("num", numeric_pipe, NUMERIC_FEATURE_COLS),
            ("cat", categorical_pipe, CATEGORICAL_FEATURE_COLS),
            ("road", road_pipe, ROAD_FEATURE_COLS),
        ],
        remainder="drop",
    )


def get_candidate_models() -> dict[str, object]:
    """Return the 4 classification models with balanced class weighting."""
    return {
        "Logistic Regression": LogisticRegression(
            max_iter=500,
            class_weight="balanced",
            random_state=RANDOM_STATE,
        ),
        "Decision Tree": DecisionTreeClassifier(
            max_depth=16,
            min_samples_leaf=20,
            class_weight="balanced",
            random_state=RANDOM_STATE,
        ),
        "Random Forest": RandomForestClassifier(
            n_estimators=100,
            max_depth=20,
            min_samples_leaf=10,
            class_weight="balanced",
            n_jobs=-1,
            random_state=RANDOM_STATE,
        ),
        "Gradient Boosting": HistGradientBoostingClassifier(
            max_iter=150,
            max_depth=8,
            learning_rate=0.1,
            min_samples_leaf=20,
            class_weight="balanced",
            random_state=RANDOM_STATE,
        ),
    }


def get_tuning_space(model_name: str) -> dict[str, list]:
    """Return a compact RandomizedSearchCV parameter space for the winning family."""
    spaces = {
        "Logistic Regression": {
            "clf__C": [0.1, 0.5, 1.0, 2.0, 5.0],
        },
        "Decision Tree": {
            "clf__max_depth": [12, 16, 20, 24],
            "clf__min_samples_leaf": [10, 20, 40],
        },
        "Random Forest": {
            "clf__n_estimators": [100, 150],
            "clf__max_depth": [16, 20, 26],
            "clf__min_samples_leaf": [5, 10, 20],
        },
        "Gradient Boosting": {
            "clf__max_iter": [150, 220, 300],
            "clf__max_depth": [6, 8, 10],
            "clf__learning_rate": [0.05, 0.1, 0.15],
            "clf__min_samples_leaf": [20, 40],
        },
    }
    return spaces[model_name]


def evaluate_model(
    name: str,
    estimator: object,
    X_train: pd.DataFrame,
    y_train: pd.Series,
    X_test: pd.DataFrame,
    y_test: pd.Series,
    X_cv: pd.DataFrame,
    y_cv: pd.Series,
    classes: list[int],
) -> tuple[dict, Pipeline, np.ndarray]:
    """Fit pipeline on train, run 5-fold CV on subset, and compute test metrics."""
    pipe = Pipeline(
        steps=[
            ("preprocess", build_preprocessor()),
            ("clf", clone(estimator)),
        ]
    )

    t0 = time.perf_counter()
    pipe.fit(X_train, y_train)
    train_time = time.perf_counter() - t0

    y_pred = pipe.predict(X_test)

    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=RANDOM_STATE)
    cv_scores = cross_validate(
        Pipeline([("preprocess", build_preprocessor()), ("clf", clone(estimator))]),
        X_cv,
        y_cv,
        cv=cv,
        scoring={"f1_macro": "f1_macro", "accuracy": "accuracy"},
        n_jobs=1,
    )

    per_class_p = precision_score(y_test, y_pred, labels=classes, average=None, zero_division=0)
    per_class_r = recall_score(y_test, y_pred, labels=classes, average=None, zero_division=0)

    metrics = {
        "model": name,
        "accuracy": float(accuracy_score(y_test, y_pred)),
        "balanced_accuracy": float(balanced_accuracy_score(y_test, y_pred)),
        "precision_weighted": float(precision_score(y_test, y_pred, average="weighted", zero_division=0)),
        "recall_weighted": float(recall_score(y_test, y_pred, average="weighted", zero_division=0)),
        "f1_weighted": float(f1_score(y_test, y_pred, average="weighted", zero_division=0)),
        "precision_macro": float(precision_score(y_test, y_pred, average="macro", zero_division=0)),
        "recall_macro": float(recall_score(y_test, y_pred, average="macro", zero_division=0)),
        "f1_macro": float(f1_score(y_test, y_pred, average="macro", zero_division=0)),
        "cv_f1_macro_5fold": float(np.mean(cv_scores["test_f1_macro"])),
        "cv_f1_macro_std": float(np.std(cv_scores["test_f1_macro"])),
        "cv_acc_5fold": float(np.mean(cv_scores["test_accuracy"])),
        "train_time_sec": float(train_time),
    }

    for cls, p_val, r_val in zip(classes, per_class_p, per_class_r):
        metrics[f"prec_class_{cls}"] = float(p_val)
        metrics[f"rec_class_{cls}"] = float(r_val)

    print(f"\n=== {name} ===")
    print(
        f"Train time: {train_time:.2f}s | Acc: {metrics['accuracy']:.4f} | "
        f"Balanced Acc: {metrics['balanced_accuracy']:.4f} | "
        f"Weighted F1: {metrics['f1_weighted']:.4f} | Macro F1: {metrics['f1_macro']:.4f} | "
        f"5-Fold CV Macro-F1: {metrics['cv_f1_macro_5fold']:.4f} (+/- {metrics['cv_f1_macro_std']:.4f})"
    )
    print(classification_report(y_test, y_pred, digits=4, zero_division=0))

    return metrics, pipe, y_pred


def plot_model_comparison(results_df: pd.DataFrame, out_path: Path) -> None:
    """Save grouped bar chart comparing key metrics across models."""
    metric_cols = ["accuracy", "balanced_accuracy", "f1_weighted", "f1_macro"]
    melted = results_df.melt(id_vars="model", value_vars=metric_cols, var_name="Metric", value_name="Score")
    label_map = {
        "accuracy": "Accuracy",
        "balanced_accuracy": "Balanced Accuracy",
        "f1_weighted": "Weighted F1",
        "f1_macro": "Macro F1",
    }
    melted["Metric"] = melted["Metric"].map(label_map)

    plt.figure(figsize=(10, 6))
    ax = sns.barplot(data=melted, x="model", y="Score", hue="Metric", palette="Set2")
    ax.set_ylim(0, 1.0)
    ax.set_title("RESQ360 Model Comparison (US Accidents Severity 1-4)")
    ax.set_xlabel("")
    ax.set_ylabel("Score")
    plt.xticks(rotation=12)
    plt.legend(title="Metric", loc="upper right")
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close()


def plot_confusion_matrices(y_test: pd.Series, y_pred: np.ndarray, classes: list[int], best_name: str) -> None:
    """Save raw and row-normalized confusion matrices for the best model."""
    cm_raw = confusion_matrix(y_test, y_pred, labels=classes)
    cm_norm = confusion_matrix(y_test, y_pred, labels=classes, normalize="true")
    tick_labels = [f"Sev {c}" for c in classes]

    plt.figure(figsize=(7, 6))
    sns.heatmap(cm_raw, annot=True, fmt="d", cmap="Blues", xticklabels=tick_labels, yticklabels=tick_labels)
    plt.title(f"Confusion Matrix (Raw Counts) - {best_name}")
    plt.xlabel("Predicted Severity")
    plt.ylabel("True Severity")
    plt.tight_layout()
    plt.savefig(RESULTS_DIR / "confusion_matrix_raw.png", dpi=150)
    plt.close()

    plt.figure(figsize=(7, 6))
    sns.heatmap(cm_norm, annot=True, fmt=".2%", cmap="YlGnBu", xticklabels=tick_labels, yticklabels=tick_labels)
    plt.title(f"Confusion Matrix (Normalized Recall) - {best_name}")
    plt.xlabel("Predicted Severity")
    plt.ylabel("True Severity")
    plt.tight_layout()
    plt.savefig(RESULTS_DIR / "confusion_matrix_normalized.png", dpi=150)
    plt.close()


def plot_feature_importance(
    best_pipe: Pipeline,
    X_test: pd.DataFrame,
    y_test: pd.Series,
    best_name: str,
    out_path: Path,
) -> pd.DataFrame:
    """Compute and plot permutation feature importance (Macro-F1) on a 10k test subset."""
    n_sub = min(PERM_IMP_SUBSET_SIZE, len(X_test))
    X_sub, _, y_sub, _ = train_test_split(
        X_test, y_test, train_size=n_sub, stratify=y_test, random_state=RANDOM_STATE
    )

    perm = permutation_importance(
        best_pipe,
        X_sub,
        y_sub,
        scoring="f1_macro",
        n_repeats=5,
        random_state=RANDOM_STATE,
        n_jobs=-1,
    )
    imp_df = pd.DataFrame(
        {
            "feature": X_sub.columns,
            "importance_mean": perm.importances_mean,
            "importance_std": perm.importances_std,
        }
    ).sort_values("importance_mean", ascending=False)

    top_df = imp_df.head(15).iloc[::-1]
    plt.figure(figsize=(9, 6))
    plt.barh(top_df["feature"], top_df["importance_mean"], xerr=top_df["importance_std"], color="#2b6cb0")
    plt.title(f"Top 15 Feature Importances (Permutation Macro-F1) - {best_name}")
    plt.xlabel("Mean Macro-F1 Drop When Permuted")
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close()
    return imp_df


def main() -> None:
    set_seeds(RANDOM_STATE)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    raw_df = load_or_create_stratified_sample()
    print(f"\n[Sample] Shape: {raw_df.shape}")
    print(f"[Sample] Columns ({len(raw_df.columns)}): {list(raw_df.columns)}")
    print("[Sample] Class distribution:")
    dist = raw_df["Severity"].value_counts().sort_index()
    for cls, cnt in dist.items():
        print(f"  Severity {cls}: {cnt:,} ({cnt / len(raw_df):.4%})")

    X, y = preprocess_raw_dataframe(raw_df)
    classes = sorted(y.unique().tolist())
    print(f"\n[Preprocess] Cleaned feature matrix shape: {X.shape}, target length: {len(y)}")

    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.2, stratify=y, random_state=RANDOM_STATE
    )
    print(f"[Split] Train: {X_train.shape[0]:,} rows | Test: {X_test.shape[0]:,} rows")

    # 50k stratified subset of train for 5-fold CV & light tuning speed
    n_cv = min(CV_SUBSET_SIZE, len(X_train))
    X_cv, _, y_cv, _ = train_test_split(
        X_train, y_train, train_size=n_cv, stratify=y_train, random_state=RANDOM_STATE
    )
    print(f"[CV Subset] Using {len(X_cv):,} stratified training rows for 5-fold CV & tuning")

    results = []
    fitted_pipes: dict[str, Pipeline] = {}
    preds_map: dict[str, np.ndarray] = {}

    for name, est in get_candidate_models().items():
        metrics, pipe, y_pred = evaluate_model(
            name, est, X_train, y_train, X_test, y_test, X_cv, y_cv, classes
        )
        results.append(metrics)
        fitted_pipes[name] = pipe
        preds_map[name] = y_pred

    # Select best model family using CV Macro-F1 to avoid test-set selection bias
    results_df = pd.DataFrame(results)
    best_cv_row = results_df.sort_values("cv_f1_macro_5fold", ascending=False).iloc[0]
    best_family = str(best_cv_row["model"])
    print(f"\n[Tuning] Best model family by 5-fold CV Macro-F1: {best_family} ({best_cv_row['cv_f1_macro_5fold']:.4f})")

    # Light hyperparameter tuning (RandomizedSearchCV, small) on the 50k CV subset
    base_est = get_candidate_models()[best_family]
    search_pipe = Pipeline([("preprocess", build_preprocessor()), ("clf", clone(base_est))])
    search = RandomizedSearchCV(
        search_pipe,
        param_distributions=get_tuning_space(best_family),
        n_iter=6,
        cv=3,
        scoring="f1_macro",
        random_state=RANDOM_STATE,
        n_jobs=1,
    )
    t_tune = time.perf_counter()
    search.fit(X_cv, y_cv)
    tune_elapsed = time.perf_counter() - t_tune
    print(f"[Tuning] Completed in {tune_elapsed:.2f}s | Best CV params: {search.best_params_} | Best 3-fold Macro-F1: {search.best_score_:.4f}")

    tuned_clf = clone(search.best_estimator_.named_steps["clf"])
    tuned_name = f"{best_family} (Tuned)"
    tuned_metrics, tuned_pipe, tuned_pred = evaluate_model(
        tuned_name, tuned_clf, X_train, y_train, X_test, y_test, X_cv, y_cv, classes
    )
    results.append(tuned_metrics)
    fitted_pipes[tuned_name] = tuned_pipe
    preds_map[tuned_name] = tuned_pred

    results_df = pd.DataFrame(results)
    comparison_path = RESULTS_DIR / "model_comparison.csv"
    results_df.to_csv(comparison_path, index=False)
    print(f"\n[Results] Saved comparison table to {comparison_path}")

    # Pick final best deployed model between baseline best_family and tuned version by CV Macro-F1
    final_candidates = results_df[results_df["model"].isin([best_family, tuned_name])]
    final_best_row = final_candidates.sort_values("cv_f1_macro_5fold", ascending=False).iloc[0]
    best_name = str(final_best_row["model"])
    best_pipe = fitted_pipes[best_name]
    best_pred = preds_map[best_name]
    print(f"[Best Model] Selected {best_name} (Test Macro-F1={final_best_row['f1_macro']:.4f}, CV Macro-F1={final_best_row['cv_f1_macro_5fold']:.4f})")

    # Save plots
    plot_model_comparison(results_df, RESULTS_DIR / "model_comparison.png")
    plot_confusion_matrices(y_test, best_pred, classes, best_name)
    imp_df = plot_feature_importance(best_pipe, X_test, y_test, best_name, RESULTS_DIR / "feature_importance.png")
    imp_df.to_csv(RESULTS_DIR / "feature_importance.csv", index=False)
    print("[Results] Saved plots and feature_importance.csv to results/")

    # Save best pipeline & metadata
    joblib.dump(best_pipe, MODELS_DIR / "best_model.pkl")
    metadata = {
        "best_model_name": best_name,
        "class_labels": [int(c) for c in classes],
        "severity_note": "In US Accidents, Severity 1-4 measures traffic impact delay (1=short delay, 4=long delay), not medical injury severity.",
        "feature_columns": list(X.columns),
        "tuned_params": search.best_params_,
    }
    (MODELS_DIR / "model_metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(f"[Model] Saved best pipeline to {MODELS_DIR / 'best_model.pkl'} and metadata to {MODELS_DIR / 'model_metadata.json'}")


if __name__ == "__main__":
    main()
