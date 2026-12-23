FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends chromium chromium-driver && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt selenium psutil beautifulsoup4 lxml
COPY catalog.py models.py parser_jobs.py parser_storage.py parser_worker.py ./
COPY parser/ ./parser/
ENV PYTHONPATH=/app
CMD ["python", "-u", "parser_worker.py"]
