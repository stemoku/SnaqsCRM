FROM node:22-alpine AS ui
WORKDIR /ui
COPY frontend/ .
RUN npm install --no-audit --no-fund && npm run build

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY parser_jobs.py catalog.py import_tables.py app.py access.py login.html password.html ./
COPY inputs/*.xlsx ./inputs/
COPY --from=ui /ui/dist ./dist
CMD ["uvicorn","app:app","--host","0.0.0.0","--port","8000"]

