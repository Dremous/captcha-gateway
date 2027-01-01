FROM node:22-alpine AS webui-build

WORKDIR /webui
COPY webui/package*.json ./
RUN npm ci --no-audit --no-fund
COPY webui/ ./
RUN npm run build

FROM python:3.11-slim

WORKDIR /app

ARG HF_ENDPOINT=https://huggingface.co
ENV WULU_CACHE_DIR=/app/model-cache

# 识别内核与 ONNX 运行时依赖较大，单独成层便于缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 构建阶段预下载 v4 公开模型（fixed SHA256 by upstream hub），运行时无需访问 HuggingFace
COPY prepare_v4_models.py ./
RUN HF_ENDPOINT="${HF_ENDPOINT}" python prepare_v4_models.py

# v3 使用 Playwright 浏览器求解，安装 Chromium 与 Xvfb/xdotool
# Playwright 版本固定，保证与对应 Chromium 浏览器一致；升级时同步修改版本号
RUN apt-get update && \
    apt-get install -y --no-install-recommends libatomic1 xvfb xdotool && \
    rm -rf /var/lib/apt/lists/* && \
    pip install --no-cache-dir playwright==1.66.1 && \
    playwright install --with-deps chromium

COPY main.py blocking.py config.py nine_solver.py gt_nine.py slide_browser.py icon_click_solver.py v4_solvers.py errors.py admin.py access.py public.py landing.py runtime_settings.py storage.py rate_limit.py request_utils.py labels.txt v4_phrase_lexicon.txt ./
COPY --from=webui-build /webui/dist ./webui_dist

# 构建阶段下载并校验九宫格 CLIP 模型（固定 HuggingFace 提交与 sha256），
# 同时预计算标签文本向量，运行时无需访问外网。
RUN python nine_solver.py --prepare \
      --model clip-vit-base-patch32 \
      --model-dir /app/models/clip-vit-base-patch32

# 入口脚本放在模型层之后，避免普通代码改动导致九宫格模型大层失效重传
COPY docker-entrypoint.sh ./
RUN chmod +x /app/docker-entrypoint.sh && mkdir -p /app/data /app/model-cache

ENV V3_WORKERS=1 \
    V4_MAX_CONCURRENCY=2 \
    QUEUE_TIMEOUT=10 \
    SOLVE_TIMEOUT=100 \
    PLAYWRIGHT_TIMEOUT=30 \
    RETRY_AFTER=5 \
    RATE_LIMIT_RPM=0 \
    NINE_SOLVER_ENABLED=1 \
    NINE_MODEL_DIR=/app/models/clip-vit-base-patch32 \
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
# 当前仅支持单进程单副本，必须保持单 worker（不要添加 --workers）
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
