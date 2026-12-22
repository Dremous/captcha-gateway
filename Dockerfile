FROM python:3.11-slim

WORKDIR /app

# 识别内核依赖较大（onnxruntime / opencv 等），单独成层便于缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .

ENV MAX_CONCURRENCY=2 \
    QUEUE_TIMEOUT=10 \
    SOLVE_TIMEOUT=100 \
    RETRY_AFTER=5 \
    RATE_LIMIT_RPM=0

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
