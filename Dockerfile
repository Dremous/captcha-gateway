FROM node:22-alpine AS webui-build

WORKDIR /webui
COPY webui/package*.json ./
RUN npm install --no-audit --no-fund
COPY webui/ ./
RUN npm run build

FROM python:3.11-slim

WORKDIR /app

# 识别内核与 ONNX 运行时依赖较大，单独成层便于缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 默认镜像安装 Playwright 与 Chromium；构建轻量版可传 --build-arg INSTALL_PLAYWRIGHT=0
ARG INSTALL_PLAYWRIGHT=1
RUN if [ "$INSTALL_PLAYWRIGHT" = "1" ]; then \
      apt-get update && \
      apt-get install -y --no-install-recommends libatomic1 xvfb xdotool && \
      rm -rf /var/lib/apt/lists/* && \
      pip install --no-cache-dir playwright && \
      playwright install --with-deps chromium; \
    fi

COPY main.py blocking.py grid_solver.py gt_nine.py slide_browser.py icon_click_solver.py v4_solvers.py errors.py admin.py access.py public.py landing.py storage.py rate_limit.py labels.txt v4_phrase_lexicon.txt ./
COPY --from=webui-build /webui/dist ./webui_dist

# 构建阶段下载并校验九宫格 CLIP 模型（固定 HuggingFace 提交与 sha256），
# 同时预计算标签文本向量，运行时无需访问外网。
RUN python grid_solver.py --prepare \
      --model clip-vit-base-patch32 \
      --model-dir /app/models/clip-vit-base-patch32

# 入口脚本放在模型层之后，避免普通代码改动导致九宫格模型大层失效重传
COPY docker-entrypoint.sh ./
RUN chmod +x /app/docker-entrypoint.sh && mkdir -p /app/data /app/model-cache

ENV MAX_CONCURRENCY=2 \
    QUEUE_TIMEOUT=10 \
    SOLVE_TIMEOUT=100 \
    RETRY_AFTER=5 \
    RATE_LIMIT_RPM=0 \
    GRID_SOLVER_ENABLED=1 \
    GRID_MODEL_NAME=clip-vit-base-patch32 \
    GRID_MODEL_DIR=/app/models/clip-vit-base-patch32 \
    WULU_CACHE_DIR=/app/model-cache \
    SLIDE_PLAYWRIGHT_FALLBACK=1 \
    WEBUI_DIST=/app/webui_dist \
    DATA_DIR=/app/data \
    ADMIN_USERNAME=admin \
    ADMIN_SESSION_HOURS=24 \
    LOG_RETENTION_DAYS=30 \
    LOG_MAX_ROWS=20000 \
    SELF_SERVICE_ENABLED=0 \
    SELF_SERVICE_IP_DAILY_LIMIT=1

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"
ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
