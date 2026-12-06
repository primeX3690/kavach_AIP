FROM python:3.12-slim
WORKDIR /app
COPY services/gis-tile-server/src /app/src
ENV PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8090
USER 10001:10001
ENTRYPOINT ["python", "-m", "gis_tile_server.server"]
