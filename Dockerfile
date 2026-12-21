FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY receiving/ ./receiving/
COPY data/ ./data/

# An empty named volume receives this writable subdirectory on first start.
RUN install -d -o 10001 -g 10001 -m 0750 /var/lib/vendor-invoice-receiving/db

USER 10001:10001
EXPOSE 8000
STOPSIGNAL SIGINT
CMD ["python", "-m", "receiving", "run", "--host", "0.0.0.0", "--db", "/var/lib/vendor-invoice-receiving/db/receiving.sqlite3"]
