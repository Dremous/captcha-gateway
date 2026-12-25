FROM python:3.11-slim

WORKDIR /app

# 识别内核与 ONNX 运行时依赖较大，单独成层便于缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py grid_solver.py gt_nine.py labels.txt ./

# 构建阶段下载并校验九宫格 CLIP 模型（固定 HuggingFace 提交与 sha256），
# 同时预计算标签文本向量，运行时无需访问外网。
RUN python grid_solver.py --prepare \
      --model clip-vit-base-patch32 \
      --model-dir /app/models/clip-vit-base-patch32

ENV MAX_CONCURRENCY=2 \
    QUEUE_TIMEOUT=10 \
    SOLVE_TIMEOUT=100 \
    RETRY_AFTER=5 \
    RATE_LIMIT_RPM=0 \
    GRID_SOLVER_ENABLED=1 \
    GRID_MODEL_NAME=clip-vit-base-patch32 \
    GRID_MODEL_DIR=/app/models/clip-vit-base-patch32

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
