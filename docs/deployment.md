# 部署与运行

> 返回 [README](../README.md)

## 快速开始

### Docker Compose（推荐）

**方式 A：直接使用 GHCR 镜像**（启动时自动拉取 `latest`）

```bash
cd captcha-gateway
ADMIN_PASSWORD=你的管理密码 API_KEY=你的密钥 \
  docker compose -f docker-compose.image.yml up -d
```

**方式 B：本地构建**

```bash
cd captcha-gateway
ADMIN_PASSWORD=你的管理密码 API_KEY=你的密钥 docker compose up -d --build
```

需要固定版本时，把 `docker-compose.image.yml` 中的镜像改为：

```text
ghcr.io/dremous/captcha-gateway:sha-<短提交>
```

> [!NOTE]
> - 首次本地构建会下载识别依赖（`onnxruntime`、`opencv` 等）、九宫格 MobileCLIP-S0 ONNX 模型（视觉模型 fp32 + 文本模型 int8，约 90 MB，固定 HuggingFace 提交与 sha256 校验，同时预计算 1971 个物体标签的文本向量）以及 v4 `phrase`/`word`/`icon` 公开模型（约 84 MB，SHA256 校验），并打包进镜像，因此镜像较大属正常现象。构建时如需走镜像站可传 `--build-arg HF_ENDPOINT=https://hf-mirror.com`。
> - v4 `phrase`/`word`/`icon` 公开模型已内置在镜像的 `/app/model-cache`，运行时不访问 HuggingFace，也无需挂载模型缓存目录；`nine` 模型仍需通过 `WULU_NINE_MODEL_PATH` 或 `HF_TOKEN` 提供。
> - 九宫格模型已内置在镜像的 `/app/models/mobileclip-s0`，运行时直接使用镜像内模型，无需联网，也无需在 Compose 中挂载目录或设置 `NINE_MODEL_DIR`。
> - 不设置 `API_KEY` 时，可在管理后台下发持久化 API Key；`API_KEY` 与 WebUI Key 同时生效。

### Docker 直接运行

GitHub Actions 在 `main` 更新时只会构建并校验镜像，**不会自动推送 GHCR**。只有在 Actions 手动触发 `docker` 工作流并勾选 `push_image` 后，才会推送镜像，标签包括 `latest`、`main`、`sha-<短提交>`：

```bash
docker volume create captcha-gateway-data

docker run -d --name captcha-gateway --restart unless-stopped \
  -p 8000:8000 \
  -e API_KEY=你的密钥 \
  -e ADMIN_PASSWORD=你的管理密码 \
  -v captcha-gateway-data:/app/data \
  ghcr.io/dremous/captcha-gateway:latest
```

启动后访问：

- 导航页：`http://<服务器IP>:8000/`
- 管理后台：`http://<服务器IP>:8000/admin`
- 打码接口：`http://<服务器IP>:8000/solve`

### 从旧版本升级（CLIP → MobileCLIP-S0）

- 未设置 `NINE_MODEL_DIR` 时无需额外操作，升级后会自动使用镜像内置的 `/app/models/mobileclip-s0`。
- 自定义了 `NINE_MODEL_DIR` 时，入口脚本会比较目录中的 `.nine-model-id` 与镜像种子模型：目录为空、缺少标识或仍为旧 CLIP 模型时会自动从镜像重新复制 MobileCLIP-S0 模型文件；若挂载目录只读，请改用可写目录或手动指向已准备好的 MobileCLIP-S0 模型目录（可用 `python nine_solver.py --prepare --model mobileclip-s0 --model-dir <目录>` 准备）。
- 如果曾在 WebUI 保存过九宫格配置，或通过环境变量显式设置了 `NINE_SCORE_METHOD`、`NINE_SCORE_TEMPERATURE`、`NINE_SCORE_THRESHOLD` 等旧参数，这些覆盖仍优先于新的默认值；请在 WebUI 重置对应设置或删除环境变量后重启，以使用 MobileCLIP-S0 的默认 `direct` / 温度 `10` / 阈值 `0.493094`。

### 部署约束

当前版本仅支持**单进程单副本**运行：不要为 uvicorn 添加 `--workers`，也不要直接部署多个容器副本。管理后台会话、限流器、Key/设置缓存、九宫格/v4 单例和 Playwright 浏览器会话都保存在进程内，SQLite 也不适合多进程并发写入；多进程会导致登录随机失效、限流不共享、后台配置在其他进程不生效。

### 手动运行与开发

前端为 React 18 + Vite，构建产物由 FastAPI 直接托管：

```bash
# 1. 构建管理后台静态资源（产物在 webui/dist）
cd webui && npm ci && npm run build && cd ..

# 2. 启动后端（需 Python 3.11+）
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
rm -rf webui_dist && cp -r webui/dist webui_dist

# v3 依赖 Playwright + Chromium（Docker 镜像已内置）
pip install playwright
playwright install --with-deps chromium
# 如需镜像默认的 Xvfb + xdotool 系统级鼠标后端（缺失时自动回退 CDP）：
# apt-get install -y xvfb xdotool

# 可选但推荐：提前下载九宫格模型并预计算文本向量；
# 不执行会回退 gtlv 经典点选
python nine_solver.py --prepare \
  --model mobileclip-s0 --model-dir models/mobileclip-s0

ADMIN_PASSWORD=你的管理密码 \
  NINE_MODEL_DIR=$PWD/models/mobileclip-s0 \
  API_KEY=你的密钥 \
  uvicorn main:app --host 0.0.0.0 --port 8000
```

前端热更新开发：后端保持运行在 `8000`，另开终端执行：

```bash
cd webui && npm run dev
```

访问 `http://127.0.0.1:5173/admin/`（Vite 已将 `/api` 代理到 `http://127.0.0.1:8000`）。

## 健康检查

`GET /health` 返回示例：

```json
{
  "ok": true,
  "status": "ok",
  "mode": "live",
  "database": {"ok": true, "error": null},
  "v3_click": true,
  "v3_nine": true,
  "v3_slide": true,
  "v4": true,
  "playwright": {"available": true, "ready": true},
  "timestamp": 1760000000
}
```

- `status`：`ok` 全部主要能力可用；`degraded` 部分能力不可用（例如 Playwright/Chromium 不可用或九宫格模型缺失）；`unavailable` 数据库异常，此时 HTTP 状态码为 `503`
- 健康检查不会加载 ONNX 模型，也不会启动 Playwright 浏览器页面；Chromium 就绪检查结果会缓存
- 所有状态码为 200 的 `uvicorn.access` 访问日志会被自动过滤，减少管理后台轮询、健康检查和识别请求刷屏；非 200 访问日志（如 401/4xx/5xx）及业务日志仍保留
- `Dockerfile` 和两个 Compose 文件都已内置 `HEALTHCHECK` / `healthcheck`，默认每 30 秒访问一次 `/health`（启动后 40 秒内不将失败计入重试）

## 调试保存验证码样本

排查真实 v3 点选失败时，可挂载目录并设置 `CAPTURE_DIR`：

```bash
docker network create captcha-gateway-net 2>/dev/null || true

docker run -d --name captcha-gateway --restart unless-stopped \
  --network captcha-gateway-net -p 8000:8000 \
  -e API_KEY=你的密钥 -e CAPTURE_DIR=/captures \
  -v /root/captcha-samples:/captures \
  ghcr.io/dremous/captcha-gateway:latest
```

每个 v3 请求生成一个子目录，包含：

| 文件 | 说明 |
| --- | --- |
| `meta.json` | 请求元信息 |
| `click_XX.*` | 实际送入点选模型的图片 |
| `click_XX.json` | 检测/指派结果 |
| `slide.json` | Playwright 滑块诊断信息：`distance`、`slider_moved`、`matchScore`、`mouse_backend`、`stage`、`error` 等，成功与失败均记录 |
| `outcome.json` | 最终成功或失败原因 |

v4 设置 `V4_CAPTURE_DIR` 后同样按请求生成独立子目录：

| 文件 | 说明 |
| --- | --- |
| `meta.json` | 请求元信息（`captcha_id`、`risk_type`、题型、开始时间） |
| `attempt_XX/` | 每次尝试加载到的题图/背景图及 `meta.json`，识别答案 `answer.json` 或求解错误 `error.json`，以及 `debug_*.json` 诊断信息 |
| `outcome.json` | 最终成功结果或失败阶段/原因 |

调试完成后去掉 `CAPTURE_DIR` / `V4_CAPTURE_DIR` 即可关闭。项目中的 `docker-compose.yml` 与 `docker-compose.image.yml` 已预留 `CAPTURE_DIR`、`V4_CAPTURE_DIR` 及对应 `./captures:/app/captures`、`./v4_captures:/app/v4_captures` 挂载，分别设置 `CAPTURE_DIR=/app/captures`、`V4_CAPTURE_DIR=/app/v4_captures` 后重新创建容器即可启用。