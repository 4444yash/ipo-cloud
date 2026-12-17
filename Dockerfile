# Web service only. The scraping / prediction pipeline runs in GitHub Actions,
# so this image needs neither Chrome nor any ML libraries.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements-web.txt .
RUN pip install --no-cache-dir -r requirements-web.txt

COPY app.py .
COPY templates/ templates/
# Seed database (shadowed if a Railway volume is mounted at /app/data, which is recommended
# so VIP keys and sent-alert history survive redeploys)
COPY data/ipo_ml_withsme.db data/ipo_ml_withsme.db

# Railway injects PORT
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers"]
