FROM python:3.12-slim
WORKDIR /app
COPY cloud/requirements.txt ./cloud/requirements.txt
RUN pip install --no-cache-dir -r cloud/requirements.txt
COPY jarvis-web/ ./jarvis-web/
COPY jarvis-voice.py ./
COPY cloud/*.py ./cloud/
ENV PORT=8090 JARVIS_DATA_DIR=/app/data
RUN mkdir -p /app/data
EXPOSE 8090
CMD ["gunicorn", "-w", "2", "-k", "gthread", "--threads", "4", "-b", "0.0.0.0:8090", "cloud.server:app"]
