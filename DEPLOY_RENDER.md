# Deploying FinTrustX to Render

FinTrustX is configured as a **single-origin Docker web service** for Render:
- FastAPI (`api/main.py`) serves both the REST API (`/health`, `/model-info`, `/predict`, `/predict/batch`, `/explain`, `/docs`) **and** the web dashboard (`/` for browsers, `/dashboard`, `/css`, `/js`).
- `render.yaml` and `Dockerfile` build a slim Python 3.13 container containing only the API, frontend, and production XGBoost + preprocessing artifacts (~3 MB).

---

## 1. Before You Push to GitHub

Ensure these files are committed and pushed to your GitHub repository:
- `Dockerfile`
- `.dockerignore`
- `render.yaml`
- `api/` (including updated `api/requirements.txt`, `api/config.py`, `api/main.py`)
- `frontend/`
- `scripts/render_start.py`
- `models/xgboost.joblib`, `models/preprocessing_pipeline.joblib`, `models/preprocessed_feature_names.csv`
- `reports/model_comparison.csv`

> **Note on `data/feature_store.db` (170.7 MB):**
> `data/feature_store.db` is gitignored because it exceeds GitHub's 100 MB file limit.
> - **Default behavior (no extra setup):** The API starts and scores every applicant using form inputs and schema defaults.
> - **Optional historical ID lookups (`SK_ID_CURR`):** Upload `data/feature_store.db` (or gzipped `feature_store.db.gz`) to object storage / a GitHub Release / Hugging Face dataset and set the `FEATURE_STORE_URL` environment variable in Render. `scripts/render_start.py` will download it automatically on startup. (Or attach a Render Persistent Disk mounted at `/var/data` and set `FEATURE_STORE_DB_PATH=/var/data/feature_store.db`.)

---

## 2. Deploy on Render (Blueprint — Fastest)

1. Push your branch to GitHub.
2. Open the [Render Dashboard](https://dashboard.render.com/) -> **New +** -> **Blueprint**.
3. Connect your `Credit-risk-ai` GitHub repository. Render automatically detects `render.yaml`.
4. Click **Apply** to create `fintrustx-credit-risk-ai`.
5. Wait for the Docker build & `/health` check to turn green, then open your live URL:
   - **Dashboard UI:** `https://<your-service>.onrender.com/`
   - **Swagger API Docs:** `https://<your-service>.onrender.com/docs`
   - **Health Check:** `https://<your-service>.onrender.com/health`

---

## 3. Environment Variables Reference

| Variable | Default | Notes |
| :--- | :--- | :--- |
| `FINTRUSTX_API_KEY` | `dev_api_key_123` | Must match `API_KEY` in `frontend/js/app.js` if you use the built-in UI demo. |
| `FEATURE_STORE_DB_PATH` | `data/feature_store.db` | Path where SQLite feature store is read/stored. |
| `FEATURE_STORE_URL` | *(unset)* | Optional HTTPS URL to `feature_store.db` or `.db.gz` downloaded at boot. |
| `CORS_ORIGINS` | *(unset)* | Optional comma-separated extra allowed origins. (`RENDER_EXTERNAL_URL` is added automatically.) |
