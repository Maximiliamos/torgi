ARG SOURCE
FROM ${SOURCE} AS home
FROM python:3.11-slim@sha256:9534e5a8e315485d4061ed659af0fd78a284c015f9b73661b41d6bab25604534
COPY --from=home /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY reserve.py /app/reserve.py
WORKDIR /app
ENV API_READ_ONLY=true APP_ENV=production PYTHONDONTWRITEBYTECODE=1 DATABASE_URL=sqlite:////db/active.db
USER 65534
CMD ["python","-m","uvicorn","reserve:app","--host","0.0.0.0","--port","8000","--no-access-log"]
