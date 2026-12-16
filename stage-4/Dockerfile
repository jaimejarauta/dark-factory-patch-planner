FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=8080
WORKDIR /srv
COPY app ./app
RUN mkdir -p /data && python -m compileall -q app
EXPOSE 8080
CMD ["python", "-m", "app.server"]
