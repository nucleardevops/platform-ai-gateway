# One image for both the API (default command) and the ingestion CronJob
# (command: python -m ai_gateway.ingestion.main).
FROM python:3.12-slim AS build

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt


FROM python:3.12-slim

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app

COPY --from=build /install /usr/local
WORKDIR /app
COPY src/ /app/src/
COPY config/ /app/config/

ENV PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOG_FORMAT=json

USER 10001
EXPOSE 8080

CMD ["uvicorn", "--factory", "ai_gateway.main:build_app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]
