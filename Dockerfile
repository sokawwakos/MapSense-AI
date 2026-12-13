FROM node:22-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home mapsense && mkdir data && chown mapsense data
COPY backend/app ./backend/app
COPY examples ./examples
COPY --from=ui /ui/dist ./frontend/dist
USER mapsense
CMD ["sh","-c","exec python -m uvicorn app.site:app --app-dir backend --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --no-access-log"]
