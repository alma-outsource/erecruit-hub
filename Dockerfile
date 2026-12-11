# Erecruit Hub as one container image, for Cloudflare Containers (see docs/DEPLOY-CLOUDFLARE.md).
# Local use does not need this file: setup.ps1 + run.py serve still work as before.

# ---- 1. build the React frontend --------------------------------------------------
FROM node:22-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- 2. Python runtime ------------------------------------------------------------
FROM python:3.12-slim
# HUB_TRUST_USER_HEADER: this image only ever runs behind the Worker, which sets X-Hub-User /
# X-Hub-User-Name from the verified sign-in, so the app records them as "Run by". Baked in here (not only
# in wrangler.jsonc) because Cloudflare can restart the container with the environment it first started with.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HUB_WORK_DIR=/app/var \
    HUB_TRUST_USER_HEADER=1
WORKDIR /app
COPY requirements.txt requirements-cloudflare.txt ./
RUN pip install --no-cache-dir -r requirements-cloudflare.txt
COPY backend/ backend/
COPY data/ data/
COPY run.py ./
COPY --from=frontend /app/frontend/dist frontend/dist
# Run as an unprivileged user; it owns only the work dir.
RUN useradd --create-home hub && mkdir -p /app/var && chown hub /app/var
USER hub
EXPOSE 8080
# 0.0.0.0 is safe here only because the container is reachable solely through the Worker,
# which checks the Cloudflare Access login first (cloudflare/src/index.ts).
CMD ["python", "run.py", "serve", "--host", "0.0.0.0", "--port", "8080"]
