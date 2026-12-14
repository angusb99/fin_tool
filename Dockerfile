FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY fin_tool/ fin_tool/

# Run as an unprivileged user; instance/ holds the database, secret key and uploads
# and is expected to be mounted as a volume.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/instance \
    && chown app:app /app/instance
USER app

VOLUME ["/app/instance"]
EXPOSE 5050

# Bind to all interfaces inside the container; docker-compose publishes the port
# on 127.0.0.1 only, so the app is still not reachable from the network.
ENTRYPOINT ["python", "-m", "fin_tool"]
CMD ["serve", "--host", "0.0.0.0", "--port", "5050"]
