FROM python:3.12.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PATH="/srv/.venv/bin:$PATH"
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libstdc++6 libssl3 ca-certificates && apt-get clean
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project
COPY . .
CMD ["python", "-m", "uvicorn", "nimbus.api:app", "--host", "0.0.0.0", "--port", "18000"]
