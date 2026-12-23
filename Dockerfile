FROM node:22-alpine AS ui
WORKDIR /ui
COPY frontend/ .
RUN npm install --no-audit --no-fund && npm run build

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY parser_jobs.py parser_storage.py catalog.py app.py models.py access.py login.html password.html ./
COPY scripts/migrate_parser_storage.py ./scripts/migrate_parser_storage.py
COPY --from=ui /ui/dist ./dist
CMD ["uvicorn","app:app","--host","0.0.0.0","--port","8000"]

