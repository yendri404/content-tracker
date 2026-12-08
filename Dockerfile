FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn

COPY . .

ENV SECRET_KEY=change-this-secret-key \
    ADMIN_MASTER_PASSWORD=change-this-master-password \
    DATA_DIR=/app/data \
    MAX_UPLOAD_MB=100 \
    PORT=5000 \
    FLASK_DEBUG=0 \
    PYTHONUNBUFFERED=1

# Pass your .env file at runtime:
#   docker run -d -p 5000:5000 --env-file .env -v content_tracker_data:/app/data content-tracker
VOLUME ["/app/data"]
EXPOSE 5000

CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT} --workers 2 --threads 4 app:app"]
