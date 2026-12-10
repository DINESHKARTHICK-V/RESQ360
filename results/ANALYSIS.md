# RESQ360 Machine Learning Evaluation & Analysis

> **Important Dataset Definition Note:** In the US Accidents dataset (`US_Accidents_March23.csv`), `Severity` (1–4) measures **impact on traffic delay** (`1` = short delay, `4` = long delay), **not** medical injury severity. RESQ360 uses predicted traffic-impact severity as an operational proxy for dispatch prioritization while keeping this limitation explicit.

## 1. Dataset & Leakage-Free Experimental Setup

- **Source:** `data/US_Accidents_March23.csv` (`7,728,394` total rows scanned in 500k-row chunks).
- **Stratified Sample:** `data/sample_300k.csv` (`300,000` rows, `random_state=42`):
  - **Severity 1:** `2,615` (`0.8717%`)
  - **Severity 2:** `239,001` (`79.6670%`)
  - **Severity 3:** `50,438` (`16.8127%`)
  - **Severity 4:** `7,946` (`2.6487%`)
- **Train / Test Split:** Stratified 80/20 (`240,000` train / `60,000` test, `random_state=42`). All imputers, scalers, and one-hot encoders were fitted exclusively on the training split inside `sklearn.pipeline.Pipeline` / `ColumnTransformer`.
- **5-Fold Cross-Validation & Tuning:** Evaluated on a `50,000`-row stratified subset of the training set (`StratifiedKFold(n_splits=5)` and `RandomizedSearchCV(n_iter=6, cv=3, scoring='f1_macro')`).
- **Leakage Control:** `End_Time`, `Weather_Timestamp`, `Description`, `Distance(mi)`, `End_Lat`, and `End_Lng` were excluded completely because they capture post-incident duration/extent or post-hoc descriptions rather than information available at dispatch time. High-cardinality identifiers/location strings (`ID`, `Source`, `City`, `County`, `Zipcode`) were also dropped.

## 2. Model Comparison (Real Test Run on 60,000 Rows)

| Model | Accuracy | Balanced Acc | Weighted F1 | Macro F1 | 5-Fold CV Macro-F1 (50k) | Train Time (s) |
|---|---:|---:|---:|---:|---:|---:|
| Logistic Regression | 0.3688 | 0.5193 | 0.4551 | 0.2557 | 0.2545 ± 0.0041 | 37.72 |
| Decision Tree | 0.4640 | 0.5367 | 0.5472 | 0.3014 | 0.2851 ± 0.0063 | 9.10 |
| Random Forest | 0.5368 | 0.6008 | 0.6126 | 0.3446 | 0.3384 ± 0.0023 | 23.57 |
| Gradient Boosting | 0.5318 | 0.6290 | 0.6075 | 0.3478 | 0.3388 ± 0.0077 | 24.10 |
| **Gradient Boosting (Tuned)** | **0.5260** | **0.6256** | **0.6030** | **0.3443** | **0.3447 ± 0.0033** | **15.67** |

### Per-Class Precision & Recall (Test Set)

| Model | Sev 1 P / R | Sev 2 P / R | Sev 3 P / R | Sev 4 P / R |
|---|---|---|---|---|
| Logistic Regression | 0.0318 / 0.7304 | 0.8925 / 0.3388 | 0.2919 / 0.4644 | 0.0626 / 0.5437 |
| Decision Tree | 0.0555 / 0.6864 | 0.9103 / 0.4444 | 0.3199 / 0.5441 | 0.0575 / 0.4720 |
| Random Forest | 0.0673 / 0.7610 | 0.9179 / 0.5257 | 0.3650 / 0.5777 | 0.0797 / 0.5387 |
| Gradient Boosting | 0.0615 / 0.8298 | 0.9263 / 0.5099 | 0.3760 / 0.6155 | 0.0881 / 0.5607 |
| **Gradient Boosting (Tuned)** | **0.0587 / 0.8279** | **0.9264 / 0.5042** | **0.3732 / 0.6079** | **0.0879 / 0.5626** |

## 3. Why Accuracy Alone Is Misleading Here

In this dataset, **Severity 2 alone makes up 79.67%** (`47,800` of `60,000` test rows), while Severity 1 (`0.87%`, `523` rows) and Severity 4 (`2.65%`, `1,589` rows) are rare minorities:

- A naive dummy classifier that always predicts `Severity = 2` would score **79.67% accuracy** and **~0.706 weighted F1**, yet achieve **0% recall** on Severity 1, 3, and 4—missing every severe/long-duration incident (`Severity 4`).
- Using `class_weight="balanced"` intentionally shifts decision boundaries away from the dominant class 2 so rare classes are detected. As a result, overall accuracy drops to **52.60%–53.68%**, while **Balanced Accuracy rises to 62.56%–62.90%** and **Severity 4 recall reaches 56.26%** (and **Severity 1 recall reaches 82.79%–82.98%**).
- **Macro-F1** (`0.3443–0.3478`) weights all four severity classes equally regardless of frequency and immediately exposes the minority precision-recall trade-off that raw accuracy hides.

## 4. Per-Class Strengths & Weaknesses

- **Severity 1 (0.87% of data, 523 test rows):** High recall (`0.8279` on Tuned Gradient Boosting) but low precision (`0.0587`). Because Severity 2 outnumbers Severity 1 by ~91:1, even a small fraction of Severity 2 samples predicted as Severity 1 creates many false alarms relative to 523 true positives.
- **Severity 2 (79.67% of data, 47,800 test rows):** Very high precision (`0.9264`) and moderate recall (`0.5042`), as balanced weighting pushes borderline Severity 2 incidents into adjacent classes 1, 3, or 4.
- **Severity 3 (16.81% of data, 10,088 test rows):** Balanced intermediate behavior (`0.3732` precision, `0.6079` recall, `0.4624` F1).
- **Severity 4 (2.65% of data, 1,589 test rows):** Critical priority tier achieves `0.5626` recall and `0.0879` precision (`0.1521` F1). In emergency triage, higher recall for critical events is desirable compared to missing severe incidents, though secondary dispatcher verification is necessary to manage false escalations.

## 5. Best Model Selection & Feature Insights

- **Selected Model:** **Gradient Boosting (`HistGradientBoostingClassifier`, Tuned)** with `max_depth=10`, `max_iter=150`, `learning_rate=0.15`, `min_samples_leaf=20`, `class_weight='balanced'`.
- **Why it wins:**
  1. Highest 5-fold CV Macro-F1 (**0.3447 ± 0.0033**) with low fold-to-fold variance, and fastest training among ensemble methods (**15.67s** on 240,000 rows).
  2. Substantially outperforms Logistic Regression (`0.2557` Macro-F1) and single Decision Tree (`0.3014` Macro-F1), showing non-linear geographic/temporal interactions matter.
  3. Beats Random Forest on Balanced Accuracy (`0.6256` vs `0.6008`), Severity 1 recall (`0.8279` vs `0.7610`), Severity 3 recall (`0.6079` vs `0.5777`), and Severity 4 recall (`0.5626` vs `0.5387`).
  4. *(Note: untuned Gradient Boosting achieved slightly higher test Macro-F1 at `0.3478` vs `0.3443`, while CV selection chose the tuned configuration due to its higher 5-fold CV Macro-F1 `0.3447` vs `0.3388`.)*
- **Top Permutation Feature Importances (Macro-F1 drop on 10k test subset):**
  1. `Start_Lng` (`0.0581`) and `Start_Lat` (`0.0522`) — spatial/corridor risk differences dominate.
  2. `Wind_Chill(F)` (`0.0247`) and `State` (`0.0246`) — regional reporting and weather conditions.
  3. `month` (`0.0151`), `Pressure(in)` (`0.0140`), `hour` (`0.0109`), and road infrastructure flags (`Traffic_Signal` `0.0074`, `Crossing` `0.0038`, `Stop` `0.0036`).
- **Honest Performance Ceiling:** Once post-incident leakage features (`End_Time`, `Distance(mi)`, `Description`) are properly removed, pre-crash weather, time, and road flags alone only partially explain traffic delay duration, capping Macro-F1 near `0.35`.

## 6. Generated Artifacts

- `results/model_comparison.csv`
- `results/model_comparison.png`
- `results/confusion_matrix_raw.png`
- `results/confusion_matrix_normalized.png`
- `results/feature_importance.png` and `results/feature_importance.csv`
- `models/best_model.pkl` and `models/model_metadata.json`
