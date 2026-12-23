FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
WORKDIR /srv/backend
ENV PYTHONUNBUFFERED=1 STATIC_DIR=/srv/web
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY --from=web /web/dist /srv/web
USER nobody
EXPOSE 8000
# One worker: the login lockout is kept in memory. See the README before raising it.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
