FROM python:3.12-slim
WORKDIR /app
COPY refer/deploy/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ ./src/
ENV PYTHONPATH=/app/src
RUN mkdir -p /data
ENV PHOEYAIN_DATA_DIR=/data
EXPOSE 8710
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8710"]
