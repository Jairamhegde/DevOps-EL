FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as a normal user, with /data as the only place the app writes to.
RUN useradd --uid 1000 --no-create-home appuser \
    && mkdir /data \
    && chown appuser /data
USER 1000

ENV DB_PATH=/data/lost_found.db

EXPOSE 5000

# Requests are logged to standard output, so "kubectl logs" shows them.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--access-logfile", "-", "app:app"]
