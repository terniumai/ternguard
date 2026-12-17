FROM python:3.11-slim

WORKDIR /app

COPY pyproject.toml README.md LICENSE NOTICE ./
COPY licenses ./licenses
COPY ternguard ./ternguard
COPY tools ./tools

RUN pip install --no-cache-dir -e ".[openrouter]"

ENV TERNGUARD_APP_PORT=8765
ENV TERNGUARD_EVALUATION_STORE=/app/reports/evaluations.sqlite3
ENV TERNGUARD_SETTINGS_STORE=/app/reports/evaluations.sqlite3

EXPOSE 8765

CMD ["ternguard-app", "--host", "0.0.0.0"]
