FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBUG=false

WORKDIR /app

COPY pyproject.toml README.md manage.py ./
COPY config ./config
COPY accounts ./accounts
COPY trainer ./trainer
COPY club_admin ./club_admin

RUN pip install --no-cache-dir . && \
    SECRET_KEY=build-only-placeholder python manage.py collectstatic --noinput

EXPOSE 8000

CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py ensure_superadmin && python manage.py seed_starter && gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 1 --threads 8 --timeout 60"]
