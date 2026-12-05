FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

RUN mkdir -p /app/data /app/exports && \
    if [ ! -f /app/data/logistics.db ]; then python /app/init_db.py; fi

EXPOSE 5000

ENV PORT=5000
ENV PYTHONUNBUFFERED=1
ENV LOGISTICS_DB_PATH=/app/data/logistics.db
ENV LOGISTICS_EXPORT_DIR=/app/exports

CMD ["python", "server.py"]
