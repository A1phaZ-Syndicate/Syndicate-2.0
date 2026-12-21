FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py .
COPY backup_tools.py .
COPY static ./static

ENV DB_PATH=/data/messenger.db \
    PORT=8000

VOLUME ["/data"]
EXPOSE 8000

CMD ["python3", "server.py"]
