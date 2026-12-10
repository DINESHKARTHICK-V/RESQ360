# RESQ360 — Multi-Agency Emergency Response & Smart Ambulance Coordination System

A full-stack emergency response and ambulance dispatch web application with real-time GPS tracking, sequential nearest-driver dispatch, and traffic-impact severity prioritization.

Demo video: available on request

---

## Problem Statement

During medical and road emergencies, manual phone-based dispatch delays ambulance assignment, lacks live location visibility for citizens and control rooms, and fails to account for traffic-impact severity at the incident site. RESQ360 streamlines emergency reporting, automates nearest-driver dispatch one driver at a time, and gives citizens, drivers, and control-room administrators a unified real-time web interface.

---

## Key Features

- **User SOS with Live GPS:** One-tap SOS with a 5-second cancelable countdown, browser geolocation, Medical ID attachment, live ambulance tracking on an OpenStreetMap/Leaflet map, nearby hospitals search (0–20 km), first-aid reference, and incident history.
- **Sequential Nearest-Driver Dispatch:** Evaluates online, non-busy drivers within a 20 km radius using Haversine distance and sends the request to only the nearest eligible driver at a time (20-second timeout, immediate fallback on decline/offline, 20-second retry rounds, 5-minute escalation to admin).
- **Driver Accept / Decline Console:** Online/Offline shift toggle with live GPS heartbeat, full-screen incoming rescue alert with server-synced countdown ring, atomic race-safe Accept/Decline handling, turn-by-turn Google Maps navigation link, and trip status progression (`On the way`, `Reached`, `Hospital`, `Closed`).
- **Admin Control Room & Users Module:** Live map of incidents and ambulances, KPI dashboard, status/priority charts, incident timeline & dispatch attempts log, manual assign override (online non-busy drivers only), driver fleet CRUD, and a read-only Users directory with IST timestamps and profile history.
- **RESQ360 Assistant (Chatbot):** Deterministic, rule-based assistant supporting English, Tamil, and Tanglish queries for ambulance location, driver details, request status, nearby hospitals, emergency numbers (`112`/`108`/`100`/`101`), Medical ID, SOS countdown guidance, and basic first aid.

---

## System Architecture

```text
Browser (User / Driver / Admin HTML+CSS+JS + Leaflet + Chart.js)
        │  REST JSON + Session Cookies (Flask-Login)
        ▼
Flask Backend (backend/app.py)
  ├── Sequential Dispatch Engine & 1s Worker (backend/dispatch.py)
  ├── Severity Priority Service (backend/ml_service.py + ml/features.py)
  ├── Rule-Based Assistant (backend/chatbot.py)
  └── SQLAlchemy ORM ──▶ SQLite WAL Database (data/resq360.db)
        │
        └── External APIs: Open-Meteo (weather), Overpass & Nominatim (hospitals/area), OSRM (routes)
```

---

## Tech Stack

- **Frontend:** HTML5, CSS3, Vanilla JavaScript, Bootstrap 5.3.3 (CDN), Leaflet 1.9.4 (CDN), Chart.js 4.4.4 (CDN), PWA Web App Manifest.
- **Backend:** Python, Flask, Flask-SQLAlchemy, Flask-Login, Flask-CORS, Werkzeug, `python-dotenv`, `requests`.
- **Database:** SQLite (`WAL` journal mode, `busy_timeout=5000`, foreign keys enabled).
- **Machine Learning:** `pandas`, `numpy`, `scikit-learn`, `joblib`, `matplotlib`, `seaborn`.

---

## Dataset & Machine Learning Results

- **Dataset:** US Accidents (`US_Accidents_March23.csv`) — Kaggle: [sobhanmoosavi/us-accidents](https://www.kaggle.com/datasets/sobhanmoosavi/us-accidents) (Moosavi et al.).
- **Severity Definition Note:** In this dataset, `Severity` (`1–4`) measures **traffic impact delay** (`1` = short delay, `4` = long delay), not clinical injury severity. The trained pipeline provides a contextual dispatch priority score at SOS time.
- **Subset & Split:** 300,000-row stratified subset (`random_state=42`), split 80/20 stratified train/test with preprocessing fitted on training data only (`SimpleImputer`, `StandardScaler`, `OneHotEncoder`).
- **Features Used (30 leak-free features from `ml/features.py`):**
  - *Location & Weather (9):* `Start_Lat`, `Start_Lng`, `Temperature(F)`, `Wind_Chill(F)`, `Humidity(%)`, `Pressure(in)`, `Visibility(mi)`, `Wind_Speed(mph)`, `Precipitation(in)`
  - *Extracted Time Features (6):* `hour`, `day_of_week`, `month`, `is_weekend`, `is_rush_hour`, `is_night`
  - *Categorical (2):* `State`, `weather_group`
  - *Road Flags (13):* `Amenity`, `Bump`, `Crossing`, `Give_Way`, `Junction`, `No_Exit`, `Railway`, `Roundabout`, `Station`, `Stop`, `Traffic_Calming`, `Traffic_Signal`, `Turning_Loop`
  - *Excluded for Leakage Control:* `End_Time`, `Weather_Timestamp`, `Description`, `Distance(mi)`, `End_Lat`, `End_Lng`.

| Model | Accuracy | Balanced Accuracy | Macro F1 | Weighted F1 | 5-Fold CV Macro F1 | Train Time (s) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Logistic Regression | 36.88% | 51.93% | 0.2557 | 0.4551 | 0.2545 ± 0.0041 | 37.72 |
| Decision Tree | 46.40% | 53.67% | 0.3014 | 0.5472 | 0.2851 ± 0.0063 | 9.10 |
| Random Forest | 53.68% | 60.08% | 0.3446 | 0.6126 | 0.3384 ± 0.0023 | 23.57 |
| Gradient Boosting | 53.18% | 62.90% | 0.3478 | 0.6075 | 0.3388 ± 0.0077 | 24.10 |
| **Gradient Boosting (Tuned)** | **52.60%** | **62.56%** | **0.3443** | **0.6030** | **0.3447 ± 0.0033** | **15.67** |

Saved production pipeline: `models/best_model.pkl` (`Gradient Boosting (Tuned)`).

---

## Folder Structure

```text
RESQ360/
├── backend/
│   ├── app.py                  # Flask app factory, API routes, and page routes
│   ├── chatbot.py              # Rule-based multilingual assistant
│   ├── create_admin.py         # Interactive CLI to create an admin account
│   ├── dispatch.py             # Sequential nearest-driver dispatch & background worker
│   ├── extensions.py           # SQLAlchemy & Flask-Login extensions
│   ├── ml_service.py           # Model loader & Open-Meteo weather fetcher
│   ├── models.py               # Database models (Account, Profiles, Incident, DispatchOffer)
│   └── remove_demo_accounts.py # Optional cleanup utility
├── ml/
│   ├── features.py             # Shared leak-free feature engineering
│   └── train.py                # Dataset chunking, training, evaluation, and plot generation
├── models/
│   ├── best_model.pkl          # Saved scikit-learn pipeline
│   └── model_metadata.json     # Model name, labels, feature list, and tuned parameters
├── results/
│   ├── model_comparison.csv    # Evaluation metrics table
│   └── *.png                   # Comparison, confusion matrix, and feature importance charts
├── static/
│   ├── css/                    # Shared design system, role themes, nav, and chat styles
│   ├── js/                     # Live maps, animations, nav controller, and chat widget
│   └── manifest.json           # PWA manifest
├── templates/                  # Jinja2 HTML pages for Login, Register, User, Driver, Admin
├── .env.example                # Environment variable template
├── .gitignore
└── requirements.txt
```

---

## Setup & Run Steps (Windows PowerShell)

1. **Create and activate a virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```
2. **Install dependencies:**
   ```powershell
   python -m pip install -r requirements.txt
   ```
3. **Create `.env` from `.env.example`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Open `.env` and set `RESQ360_SECRET_KEY` to a random secret string.
4. **Create the first administrator account:**
   ```powershell
   python -m backend.create_admin
   ```
   *(The SQLite database `data/resq360.db` and its tables are created automatically on first run.)*
5. **Start the server:**
   ```powershell
   python -m backend.app
   ```
6. **Open in browser:**
   `http://localhost:5000`

*(If `models/best_model.pkl` is not present, download `US_Accidents_March23.csv` into `data/` and run `python -m ml.train` to generate it; otherwise the server starts with a fallback priority.)*

---

## Creating Accounts & Logging In

- **Admin:** Created via `python -m backend.create_admin` and logs in at `/login` to reach `/admin`.
- **Driver:** Created only by a logged-in Admin from `/admin/drivers`, then logs in at `/login` to reach `/driver`.
- **Citizen User:** Self-registers at `/register` (public registration always creates `role="user"`), then logs in at `/login` to reach `/user`.

---

## Future Improvements

- Push notifications / WebSockets for sub-second dispatch updates without polling.
- Multi-hospital bed availability integration and automatic nearest-hospital routing after patient pickup.
- Migration from SQLite to PostgreSQL + PostGIS for high-concurrency production deployments.

---

**Author:** Dinesh Karthick V  
**GitHub:** [https://github.com/DINESHKARTHICK-V](https://github.com/DINESHKARTHICK-V)
