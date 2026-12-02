FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    API_HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

# libgomp1 is required by XGBoost on Debian slim images
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY api/requirements.txt ./api/requirements.txt
RUN pip install --upgrade pip && pip install -r api/requirements.txt

# Copy production API, static dashboard, and required runtime artifacts only
COPY api/ ./api/
COPY frontend/ ./frontend/
COPY scripts/render_start.py ./scripts/render_start.py
COPY models/xgboost.joblib ./models/xgboost.joblib
COPY models/preprocessing_pipeline.joblib ./models/preprocessing_pipeline.joblib
COPY models/preprocessed_feature_names.csv ./models/preprocessed_feature_names.csv
COPY reports/model_comparison.csv ./reports/model_comparison.csv

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["python", "scripts/render_start.py"]
