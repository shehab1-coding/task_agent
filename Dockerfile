# Smart Academic Advisor — production image (v14)
FROM python:3.12-slim

WORKDIR /app

# System deps for psycopg2-binary are none (wheel), but curl is handy for
# container healthchecks. postgresql-client-16 is REQUIRED in production:
# backup.py dumps PostgreSQL via pg_dump, and the subscription/delete
# protocols hard-stop when no backup can be taken (found live 2026-12-10:
# the slim image had no pg_dump, so every mandatory backup failed).
# PGDG repo is used so the client major (16) matches the database server.
# tesseract (ara+eng) + poppler: OCR for scanned-PDF warning notices
# (post-judging review 2026-12-10 — the feature existed but the tools
# were not in the image, so it could never run live).
RUN apt-get update && apt-get install -y --no-install-recommends curl gnupg \
        tesseract-ocr tesseract-ocr-ara poppler-utils \
    && . /etc/os-release \
    && echo "deb http://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
       > /etc/apt/sources.list.d/pgdg.list \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
       | gpg --dearmor -o /etc/apt/trusted.gpg.d/postgresql.gpg \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-16 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Production defaults — real values come from the environment / .env file.
# Startup REFUSES to run if SECRET_KEY or ADMIN_PASSWORD are unset/default
# while APP_ENV=production (see app.py production guard).
ENV APP_ENV=production \
    SEED_DEMO=0 \
    FLASK_DEBUG=0 \
    PYTHONUNBUFFERED=1

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
    CMD curl -fs http://127.0.0.1:5000/health || exit 1

CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "180", "app:app"]
