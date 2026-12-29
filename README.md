<div align="center">

# captcha-gateway

[![smoke-test](https://github.com/Dremous/captcha-gateway/actions/workflows/smoke-test.yml/badge.svg?branch=main)](https://github.com/Dremous/captcha-gateway/actions/workflows/smoke-test.yml)
[![docker](https://github.com/Dremous/captcha-gateway/actions/workflows/docker.yml/badge.svg?branch=main)](https://github.com/Dremous/captcha-gateway/actions/workflows/docker.yml)
[![GHCR](https://img.shields.io/badge/GHCR-ghcr.io%2Fdremous%2Fcaptcha--gateway-2496ED?style=flat-square&logo=docker&logoColor=white)](https://github.com/Dremous/captcha-gateway/pkgs/container/captcha-gateway)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React%2018%20%2B%20Vite-61DAFB?style=flat-square&logo=react&logoColor=black)](https://react.dev/)

**统一极验 v3 / v4 验证码求解接口的开源适配服务**

同一个 `GET /solve` 接口同时支持极验三代（v3）与四代（v4），按 `version` 参数分流，并内置 WebUI 管理后台、API Key 分发和自助申请。

</div>

> [!WARNING]
> 仅供学习交流。请遵守极验及相关服务条款，勿用于商业用途。

## 目录

| 快速上手 | 配置与参考 |
| --- | --- |
| [功能与入口](#features)<br>[架构与流程](#architecture)<br>[快速开始](#quick-start)<br>[接入说明](#integration)<br>[WebUI 管理后台](#webui)<br>[健康检查](#health) | [环境变量](#env)<br>[测试与验证](#testing)<br>[调试保存验证码样本](#debug-capture)<br>[Playwright 浏览器求解](#playwright)<br>[已知限制](#limits) |

<a id="features"></a>
## 功能与入口

- **统一接口**：`GET /solve` 兼容 v3/v4，支持 `X-API-Key`、本机免鉴权、IP 子网白名单和无效 Key 限流。
- **多内核求解**：v3 由 Playwright 在浏览器内直接判型并求解直通/滑块/图标点选/文字点选/九宫格（点选复用自建 CLIP/图标方向/经典求解器）；v4 使用 `wulu-geetest-bypass` 0.6.x，兼容层仅保留缺省 `risk_type` 不发送的规范差异处理。
- **管理后台**：React 18 + Vite，提供仪表盘、API Key 管理、打码记录、错误日志和系统设置。
- **自助申请**：可选开放 `/apply`，访客可自助领取 `cgw_` API Key。
- **可观测性**：`/health` 健康检查、失败阶段字段、SQLite 持久化与自动日志清理。
- **开箱即用**：GitHub Actions 自动测试并构建 GHCR 镜像，内置 Docker Compose 与健康检查。

### 入口速览

| 入口 | 地址 | 说明 |
| --- | --- | --- |
| 导航页 | `http://<服务器IP>:8000/` | 展示管理后台、自助申请和接口地址 |
| 管理后台 | `http://<服务器IP>:8000/admin` | 仪表盘、API Key、打码记录、错误日志与系统设置 |
| 健康检查 | `http://<服务器IP>:8000/health` | 返回服务状态、数据库连通性与各求解能力（不加载模型） |
| 自助申请 | `http://<服务器IP>:8000/apply` | 公开申请 API Key（需开启自助申请） |
| 打码接口 | `http://<服务器IP>:8000/solve` | 唯一打码接口地址，兼容 `/solve/` |

### 识别内核

| 版本 | 内核 | 说明 |
| --- | --- | --- |
| v3 | Playwright 浏览器统一求解 + 自建九宫格/图标方向点选求解器 + [gtlv](https://pypi.org/project/gtlv/) 经典点选回退 + `gt_nine.py` 结果适配 | 直接加载页面并在浏览器内点击开始验证，由页面实际出现的组件区分直通、滑块、图标点选、文字点选和 3×3 九宫格（`pic_type=nine` 由 CLIP 标签分布匹配求解，按 1 基 `col_row` 编码答案；`pic_type=icon` 优先用 `wulu-geetest-bypass-icon` 方向检测 + 提示条箭头抽取匹配，失败自动回退经典点选）；不提前请求 `get.php`/`ajax.php`，避免破坏同一 challenge；遇到 `pic_type=space` 快速报不支持 |
| v4 | [wulu-geetest-bypass 0.6.x](https://github.com/wulu007/geetest-bypass) | 纯 Python；已支持并实测可用：`slide` / `match` / `word` / `phrase` / `winlinze` / `ai` / `svg_seed` / `icon` / `svg_icon` / `voice`；`phrase` 增强 OCR 与离线词表语序校正，`word` 增强候选字重试，`icon` 未知方向资源回退 `similarity`；`nine` 依赖本地/授权模型；`canvas` / `pencil` / `space` 不支持 |

> v3 文字点选（`pic_type=word`）按底部提示字顺序点击；v4 `phrase`（语序点选）不提供目标字提示，由字典/语序模型推断点击顺序。

<a id="architecture"></a>
## 架构与流程

```mermaid
flowchart LR
    Client["上游业务系统"] -->|"GET /solve<br/>X-API-Key"| Gateway["captcha-gateway<br/>FastAPI"]
    Browser["浏览器"] -->|"/ · /admin · /apply"| Web["React WebUI<br/>Vite 构建产物"]
    Web -->|"/api/admin<br/>/api/public"| Gateway
    Gateway --> Auth["鉴权 / 限流 / 排队"]
    Auth --> V3["v3 适配层"]
    Auth --> V4["v4 适配层"]
    V3 --> PW["Playwright<br/>v3 浏览器统一求解"]
    PW --> Solvers["本地点选求解器<br/>CLIP 九宫格 / 图标方向 / gtlv 经典点选"]
    V4 --> Wulu["wulu-geetest-bypass"]
    Gateway --> SQLite[("SQLite<br/>Key / 记录 / 设置")]
    Gateway --> Health["/health"]
    Gateway --> Pages["/ · /admin · /apply"]
```

- **v3 调用链**：`/solve` 直接进入 Playwright 页面加载流程，在浏览器内完成题型判别与求解（直通/滑块/图标点选/文字点选/九宫格），不做 `get.php`/`ajax.php` 预检；`pic_type=icon` 为方向箭头匹配题时，由 `icon_click_solver.py` 抽取提示条方向并调用方向检测模型，结果与提示方向不匹配时自动回退经典点选；九宫格交给本地 CLIP 求解器。
- **v4 调用链**：由 `wulu-geetest-bypass` 统一求解，首次使用时会自动下载所需模型（国内可设置 `HF_ENDPOINT=https://hf-mirror.com`）；`v4_solvers.py` 为 `phrase` 增加定位低阈值兜底、缺字 OCR 重试、CTC 候选字与离线四字词表辅助语序，为 `word` 增加候选不足时的置信度/图像变体重试，为 `icon` 未知方向资源增加 `similarity` 相似度回退；`canvas` / `pencil` / `space` 在入口直接返回 `error_stage=unsupported`，不消耗上游验证码。
- **数据面**：API Key、打码记录、错误日志和系统设置保存在 SQLite；管理后台通过 `/api/admin/*` 访问，自助申请走 `/api/public/*`。

<a id="quick-start"></a>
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
> - 首次本地构建会下载识别依赖（`onnxruntime`、`opencv` 等）和九宫格 CLIP 量化 ONNX 模型（约 154 MB，固定 HuggingFace 提交与 sha256 校验，同时预计算 1971 个物体标签的文本向量），镜像较大属正常现象。
> - v4 内核及图标方向模型首次使用时自动下载（托管在 HuggingFace，国内可设置 `HF_ENDPOINT=https://hf-mirror.com`），默认缓存到 `/app/model-cache`；Compose 已把 `./model-cache` 挂载到该目录，容器重建后缓存保留，不会重复下载。
> - 九宫格模型已内置在镜像的 `/app/models/clip-vit-base-patch32`，运行时直接使用镜像内模型，无需联网，也无需在 Compose 中挂载目录或设置 `GRID_MODEL_DIR`。
> - 不设置 `API_KEY` 时，可在管理后台下发持久化 API Key；`API_KEY` 与 WebUI Key 同时生效。

### Docker 直接运行

`main` 更新后 GitHub Actions 会自动构建并推送 GHCR 镜像，标签包括 `latest`、`main`、`sha-<短提交>`：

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

### 部署约束

当前版本仅支持**单进程单副本**运行：不要为 uvicorn 添加 `--workers`，也不要直接部署多个容器副本。管理后台会话、限流器、Key/设置缓存、九宫格/v4 单例和 Playwright 浏览器会话都保存在进程内，SQLite 也不适合多进程并发写入；多进程会导致登录随机失效、限流不共享、后台配置在其他进程不生效。

### 手动运行与开发

前端为 React 18 + Vite，构建产物由 FastAPI 直接托管：

```bash
# 1. 构建管理后台静态资源（产物在 webui/dist）
cd webui && npm install && npm run build && cd ..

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
python grid_solver.py --prepare \
  --model clip-vit-base-patch32 --model-dir models/clip-vit-base-patch32

ADMIN_PASSWORD=你的管理密码 \
  GRID_MODEL_DIR=$PWD/models/clip-vit-base-patch32 \
  API_KEY=你的密钥 \
  uvicorn main:app --host 0.0.0.0 --port 8000
```

前端热更新开发：后端保持运行在 `8000`，另开终端执行：

```bash
cd webui && npm run dev
```

访问 `http://127.0.0.1:5173/admin/`（Vite 已将 `/api` 代理到 `http://127.0.0.1:8000`）。

<a id="integration"></a>
## 接入说明

在上游业务系统中选择「自定义接口」，接口地址填写：

```text
http://<服务器IP>:8000/solve
```

API Key 与服务端 `API_KEY` 或管理后台下发的 Key 一致。等价 YAML：

```yaml
captcha:
  max_retries: 3
  channels:
    - provider: custom
      enable: true
      url: "http://<服务器IP>:8000/solve"
      api_key: "你的密钥"
      timeout: 120
```

> [!IMPORTANT]
> 根路径 `/` 只用于导航，不再受理打码请求；旧配置里的 `http://<IP>:8000/` 需要改成 `/solve`。

### 接口参数

| 参数 | 版本 | 说明 |
| --- | --- | --- |
| `version` | v3 / v4 | 缺省按 `3` 处理 |
| `gt`、`challenge` | v3 | 极验三代验证参数，例如 `GET /solve?version=3&gt=...&challenge=...` |
| `captcha_id`、`risk_type`、`user_info` | v4 | 极验四代验证参数，例如 `GET /solve?version=4&captcha_id=...&risk_type=...&user_info=...` |
| `risk_type` | v4 | 有值时原样发送，不做截断；基础题型为 `canvas` / `pencil` / `space`（含签名串）时在入口直接返回 `error_stage=unsupported`，其余不做枚举校验；未传时不发送（签名串格式见下方说明） |
| `user_info` | v4 | 有值时在 v4 `load` 请求中原样作为查询参数带上；未传时不发送（`wulu-geetest-bypass` 0.6.x 原生支持） |

`risk_type` 的签名串形如 `icon|<ts>|<nonce>|<hmac>`，会原样发送。

请求头使用：

```http
X-API-Key: <你的Key>
```

### 响应与错误码

统一返回 JSON 信封：

```json
{"code": 0, "message": "ok", "request_id": "...", "data": {}}
```

- **成功**：`code=0`
  - v3：`data` 包含 `challenge`、`validate`
  - v4：`data` 包含 `captcha_id`、`lot_number`、`captcha_output`、`pass_token`、`gen_time`
  - 必填字段为空视为识别失败
- **失败**：非 `0` 的 `code` + `message` + `request_id`，`data=null`，返回对应 4xx/5xx；未知路由和非 GET 方法也转换为相同 JSON 信封
- 只有未进入识别就拒绝的限流/繁忙/排队超时错误带 `Retry-After`；识别失败或超时统一返回 `50001`，客户端应重新获取验证码后再请求
- **`50001` 失败阶段字段**（在原有信封顶层额外附带，其他错误码不带）：

  | 字段 | 说明 |
  | --- | --- |
  | `error_stage` | `load` 取图/初始化、`recognize` 本地识别、`verify` 向极验提交校验、`timeout` 总超时、`unsupported` 不支持的题型、`unknown` 未知 |
  | `captcha_type` | `click` 点选、`nine` 九宫格、`slide` 滑块、`v4` 极验四代、`space` 3D 空间点选等 |
  | `challenge_expired` | 本次失败是否可能已消耗 challenge，`true` 时客户端必须重新获取验证码 |
  | `solver` | 本次使用的求解器：`playwright`（v3）、`wulu`（v4）、`none`（不支持的题型）或 `mock`（模拟模式） |

  这些字段同时写入打码记录，可在管理后台「打码记录」中查看。
- 同一来源 IP 在时间窗内连续提交无效 API Key 超过阈值后，接口返回 `429 / 42901` 和 `Retry-After`；被前置限流的请求不再写入错误日志
- 管理后台登录接口连续输错密码超过阈值后返回 `429` 和 `Retry-After`，按 IP 独立计数，登录成功后清空失败计数
- 重试策略：v3 单次请求内不重试，失败统一返回 `50001`，调用方遇到 `50001`（包括滑块风控 `error_113`）需重新获取 `gt + challenge` 后再发起请求；v4 使用 `resolve(retry=3)`

<details>
<summary><b>展开查看完整错误码表（10 项）</b></summary>

| code | 含义 | HTTP |
| --- | --- | --- |
| `0` | 成功 | 200 |
| `40001` | 缺少必填参数 | 400 |
| `40002` | 不支持的 `version` | 400 |
| `40101` | API Key 无效 | 401 |
| `40400` | 路由不存在 | 404 |
| `40500` | 请求方法不允许 | 405 |
| `50000` | 未处理异常 | 500 |
| `42901` | 频率超限或无效 API Key 次数过多（带 `Retry-After`） | 429 |
| `50301` / `50302` | 服务繁忙 / 排队超时（带 `Retry-After`） | 503 |
| `50001` | 识别失败或超时 | 500 / 504 |

</details>

<a id="webui"></a>
## WebUI 管理后台

访问 `http://<服务器IP>:8000/admin`，使用环境变量 `ADMIN_PASSWORD` 登录（`ADMIN_USERNAME` 默认 `admin`，仅用于后台右上角显示，不参与登录校验；未设置 `ADMIN_PASSWORD` 时管理后台禁用）。

| 页面 | 功能 |
| --- | --- |
| **仪表盘** | 今日打码数、今日打码成功率、平均耗时、启用 Key 数；24 小时 / 7 天打码趋势；v3/v4 版本分布、结果码分布和最近打码记录。只统计真正进入识别流程的请求 |
| **API Key** | 下发、启停和撤销 API Key；完整 Key 只在创建时显示一次，数据库仅保存 SHA-256 哈希和前缀；列表展示累计调用、打码成功率、来源、用途与申请 IP |
| **打码记录** | 只显示已进入识别流程的记录，可按版本、结果、API Key 筛选 |
| **错误日志** | 单独显示未进入识别的调用，例如 `40101` 鉴权失败、`40001` 缺少参数、限流、排队失败 |
| **运行配置** | 在 WebUI 中配置并发、限流、自助申请、Playwright、九宫格和日志/样本目录，支持保存并重启服务 |
| **系统设置** | 配置接口访问域名、本机免鉴权开关和 IP 子网白名单 |

后台数据保存在 SQLite（默认 `/app/data/captcha-gateway.db`），Docker 部署请挂载 `/app/data` 持久化。打码记录和错误日志默认保留 30 天、最多 20000 条，自动清理。

### API Key 与调用鉴权

- 调用方把 Key 放到请求头 `X-API-Key: cgw_...`，不要放进 URL 查询参数（避免被访问日志记录下来）。
- 环境变量 `API_KEY` 作为固定 Key 继续兼容。
- `API_KEY` 为空且数据库里没有任何 WebUI Key 时，服务进入开放模式，不校验调用方 Key；如果需要严格控制访问，请保留至少一个可用 Key 或设置 `API_KEY`。
- 每个来源 IP 默认在 60 秒内最多产生 60 次无效 Key 尝试，超过后临时返回 `42901`；可用 `AUTH_FAIL_MAX`、`AUTH_FAIL_WINDOW` 调整或关闭。

### 自助申请 API Key

设置环境变量 `SELF_SERVICE_ENABLED=1`（Compose 中修改后重启容器）即可开放 `http://<服务器IP>:8000/apply`，无需管理员登录：

- 填写应用名称和用途说明（可选）后立即发放 `cgw_` 开头的 Key，完整 Key 只显示一次。
- 同一来源 IP 每 24 小时默认最多申请 1 个 Key，可用 `SELF_SERVICE_IP_DAILY_LIMIT` 调整。
- 只按实际来源 IP 限频，不信任 `X-Forwarded-For`；放在反向代理后时注意所有请求可能共享代理 IP。
- 页面展示当前接口地址，支持复制接口地址、复制 API Key，或一键复制接口地址和 API Key。
- 管理员可在「API Key」列表看到来源标签「自助申请」、用途说明和申请 IP，并可随时停用或撤销。
- 自助申请默认关闭；`/api/public/keys` 只负责创建 Key，不能查询列表、统计或其他用户数据。

### 运行配置

管理后台「运行配置」提供独立的可视化运行参数配置页，无需再为了改并发、限流或 Playwright 参数频繁编辑 Docker Compose：

- 配置持久化到 SQLite `settings` 表，随 `/app/data` 数据卷保留。
- 优先级：**WebUI 覆盖 > 环境变量 > 默认值**；每项显示当前生效值来源（WebUI / 环境变量 / 默认值）。
- 支持分组配置：并发与超时、调用限流、自助申请、Playwright 浏览器、九宫格求解器、日志与样本。
- 「恢复默认」清除 WebUI 覆盖，回退到环境变量或默认值。
- 「保存配置」立即应用无需重启的项，并提示哪些修改需要重启。
- 「保存并重启服务」会先保存全部修改，再在容器内原地重启服务进程，使 `V3_WORKERS`、`V4_MAX_CONCURRENCY`、`PLAYWRIGHT_CHROMIUM_PATH` 等启动期配置生效；不依赖 Docker restart 策略。
- 重启会中断当前正在处理的识别请求，并清空内存中的管理员会话，重启完成后需要重新登录管理后台；页面会自动等待 `/health` 恢复后刷新。
- 修改 `CAPTURE_DIR`、`V4_CAPTURE_DIR` 前需确保对应目录已挂载进容器并可写。
- `DATA_DIR`、`DB_PATH`、`WEBUI_DIST`、`TZ`、`ADMIN_USERNAME`、`ADMIN_PASSWORD`、`ADMIN_SESSION_HOURS`、`COOKIE_SECURE`、`API_KEY`、`TLS_CA_CERT`、`SSL_CERT_FILE`、`MOCK_MODE`、`MOCK_DELAY`、`GRID_MODEL_DIR`、`WULU_CACHE_DIR`、`WULU_NINE_MODEL_PATH`、`HF_TOKEN` 仍只能通过环境变量配置。

管理接口：`GET /api/admin/runtime-settings`、`PUT /api/admin/runtime-settings`、`DELETE /api/admin/runtime-settings/{key}`、`POST /api/admin/restart`（均需要管理员登录）。

### 系统设置

管理后台「系统设置」包含以下项目，修改后立即生效并持久化到 SQLite：

#### 接口访问域名

例如填写 `https://captcha.example.com`：

- 用于 `/apply` 和导航页展示、复制接口地址，最终地址为 `<域名>/solve`。
- 支持完整 `http(s)` 地址或裸域名；裸域名自动补全 `https://`，末尾斜杠自动去除。
- 不允许包含路径、查询参数或锚点。
- 留空时回退到当前访问页面的域名；该配置只影响页面展示，不改变服务监听地址。

#### 本机免鉴权与 IP 子网白名单

- **本机免鉴权**：默认开启。来源为 `127.0.0.0/8`、`::1` 或 IPv4 映射回环地址的请求免 Key。
- **IP 子网白名单**：支持多行 IPv4/IPv6 CIDR 或单个 IP，也支持逗号分隔，例如 `192.168.0.0/24`、`10.0.0.0/8`、`fd00::/8`；留空表示关闭。单个 IP 自动规范化为 `/32` 或 `/128`，非法 CIDR 会拒绝保存且不会部分更新。

> [!IMPORTANT]
> - 免鉴权只作用于 `/solve`（含 `/solve/`）；`/`、`/admin` 和 `/api/admin` 始终不受免鉴权影响。
> - 只按实际 TCP 连接来源 IP 判断，不读取可伪造的 `X-Forwarded-For`。放在反向代理后时看到的是代理地址，应把代理地址/子网加入白名单或让代理透传连接信息。
> - 命中免鉴权的请求在记录中 Key 名称显示为「本机免鉴权」或「IP 白名单免鉴权」，不占用 API Key 计数。
> - Docker 默认 `-p 8000:8000` 映射下，宿主机访问容器端口通常显示为 Docker 网桥网关 IP（如 `172.17.0.1`），不会被识别为回环地址。需要本机免鉴权时可用 `--network host`，或把 Docker 子网加入白名单；只应放行可信子网。
> - 旧的 `AUTH_BYPASS_LOCALHOST`、`AUTH_BYPASS_CIDRS` 环境变量已移除，不再读取。

管理接口：`GET /api/admin/settings`、`PUT /api/admin/settings`（需要管理员登录），以及公开的 `GET /api/public/status`（返回自助申请状态、`public_base_url`、`api_url`）。

<a id="health"></a>
## 健康检查

`GET /health` 返回示例：

```json
{
  "ok": true,
  "status": "ok",
  "mode": "live",
  "database": {"ok": true, "error": null},
  "v3_click": true,
  "v3_grid": true,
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

<a id="env"></a>
## 环境变量

以下变量均可继续在 Docker Compose 的 `environment` 或 `docker run -e` 中覆盖。其中并发、限流、自助申请、Playwright、九宫格、日志与样本目录等运行参数也可以直接在管理后台「运行配置」中修改（优先级：WebUI 覆盖 > 环境变量 > 默认值）；`DATA_DIR`、`DB_PATH`、`ADMIN_PASSWORD`、`TZ`、模型路径与 `HF_TOKEN` 等启动/安全配置仍需通过环境变量设置。点击分组展开查看完整说明。

<details open>
<summary><b>基础运行与并发</b>（10 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `API_KEY` | 空 | 固定调用 Key，设置后校验请求头 `X-API-Key`，不匹配返回 `40101`；与 WebUI Key 同时生效 |
| `TZ` | `Asia/Shanghai`（Compose） | 容器时区 |
| `DATA_DIR` | 项目目录下 `data`（镜像内 `/app/data`） | SQLite 数据目录 |
| `DB_PATH` | `<DATA_DIR>/captcha-gateway.db` | 数据库文件路径，设置后覆盖默认值 |
| `WEBUI_DIST` | 项目目录下 `webui_dist`（镜像内 `/app/webui_dist`） | 管理后台前端构建产物目录 |
| `V3_WORKERS` | `1` | v3 浏览器 worker 数量（`1–4`）；每个 worker 独占线程、Xvfb 虚拟显示和 Chromium 进程，同时只处理 1 个 v3 请求。建议内存充足时先设为 `2` |
| `V4_MAX_CONCURRENCY` | `2` | v4 并发上限；未设置时兼容读取旧变量 `MAX_CONCURRENCY`。总并发上限为 `V3_WORKERS + V4_MAX_CONCURRENCY` |
| `QUEUE_TIMEOUT` | `10` | 对应版本配额满时排队秒数，超时返回 `50302`；`0` 表示不排队，直接返回 `50301` |
| `SOLVE_TIMEOUT` | `100` | 单次识别总预算（秒），须大于 0 且小于客户端 120 秒超时 |
| `RETRY_AFTER` | `5` | `42901` / `50301` / `50302` 响应的 `Retry-After`（秒） |

</details>

<details>
<summary><b>管理后台与自助申请</b>（8 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `ADMIN_USERNAME` | `admin` | 管理后台显示名称，仅用于界面展示，不参与登录校验；登录只校验 `ADMIN_PASSWORD` |
| `ADMIN_PASSWORD` | 空 | 管理后台登录密码；留空则管理后台禁用 |
| `ADMIN_SESSION_HOURS` | `24` | 管理后台会话有效期（小时） |
| `ADMIN_LOGIN_MAX_FAILURES` | `10` | 同一来源 IP 在时间窗内允许的管理登录失败次数；`0` 关闭登录限流 |
| `ADMIN_LOGIN_WINDOW` | `300` | 管理登录失败计数窗口（秒） |
| `COOKIE_SECURE` | `0` | `1` 时会话 Cookie 仅通过 HTTPS 发送；纯 HTTP 部署保持 `0` |
| `SELF_SERVICE_ENABLED` | `0` | `1` 开启公开申请页 `/apply` 和 `POST /api/public/keys` |
| `SELF_SERVICE_IP_DAILY_LIMIT` | `1` | 每个来源 IP 每 24 小时最多自助申请的 Key 数量 |

</details>

<details>
<summary><b>限流与日志</b>（7 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `RATE_LIMIT_RPM` | `0` | 每来源 IP 每分钟请求上限，超出返回 `42901`；`0` 关闭 |
| `AUTH_FAIL_MAX` | `60` | 同一来源 IP 在时间窗内允许的无效 API Key 次数，超出返回 `42901` 且不写日志；`0` 关闭 |
| `AUTH_FAIL_WINDOW` | `60` | 无效 API Key 限流统计窗口（秒） |
| `INVALID_PARAM_MAX` | `60` | 同一来源 IP 在时间窗内允许的已鉴权非法参数请求次数，超出返回 `42901` 且不写日志；`0` 关闭 |
| `INVALID_PARAM_WINDOW` | `60` | 已鉴权非法参数请求限流统计窗口（秒） |
| `LOG_RETENTION_DAYS` | `30` | 打码记录保留天数，`0` 表示不按时间清理 |
| `LOG_MAX_ROWS` | `20000` | 打码记录最大保留条数，`0` 表示不限制 |

</details>

<details>
<summary><b>九宫格求解器</b>（8 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `GRID_SOLVER_ENABLED` | `1` | `0` 关闭九宫格求解器，v3 点选不使用本地九宫格识别，直接由经典点选求解器处理 |
| `GRID_MODEL_DIR` | `/app/models/clip-vit-base-patch32` | 九宫格 ONNX 模型与文本向量缓存目录；默认使用镜像内置模型，无需挂载或设置。仅手动覆盖该变量时才需确保目录可用，入口脚本会从镜像内置目录复制初始模型 |
| `GRID_SCORE_METHOD` | `dot` | 打分方式：`dot`（标签分布点积，推荐）、`hist`（直方图交集）、`direct`（图像向量直接相似度） |
| `GRID_SCORE_TEMPERATURE` | `150` | softmax 温度；默认 150，基于内置九宫格评测样本校准 |
| `GRID_SCORE_THRESHOLD_MODE` | `absolute` | 选格阈值模式：`absolute`（绝对分数，默认校准值）或 `relative_max`（最高分相对比例） |
| `GRID_SCORE_THRESHOLD` | `0.003` | 阈值；`absolute` 下为绝对分数，`relative_max` 下为最高分比例 |
| `GRID_MAX_MATCHES` | `5` | 单张九宫格最多点击格数（兼容最多 5 个正确答案）；阈值筛不出时至少点最高分 1 格 |
| `GRID_ORT_THREADS` | `2` | ONNX Runtime 推理线程数 |

</details>

<details>
<summary><b>Playwright 浏览器求解</b>（7 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PLAYWRIGHT_MOUSE_BACKEND` | `auto` | 鼠标输入后端：`auto` 在镜像内自动启用 `Xvfb + xdotool` 系统级鼠标；`xdotool` 强制启用；`cdp` 使用 Playwright/CDP 合成鼠标（无 Xvfb 环境会自动回退 `cdp`） |
| `PLAYWRIGHT_HEADLESS` | `1` | `cdp` 模式下是否无头运行；系统级 `xdotool` 模式会忽略该值并在 Xvfb 中有头运行，需无头时请同时设置 `PLAYWRIGHT_MOUSE_BACKEND=cdp` |
| `PLAYWRIGHT_TIMEOUT` | `30` | Playwright 单次浏览器求解总预算（秒），各步骤共享该预算，不是单步超时 |
| `PLAYWRIGHT_CHROMIUM_PATH` | 空 | 自定义 Chromium/Chrome 可执行文件路径；留空自动探测 |
| `PLAYWRIGHT_LOADER_JS` | `https://static.geetest.com/static/js/gt.0.4.9.js` | 浏览器求解加载的极验加载器 JS 地址 |
| `PLAYWRIGHT_CORE_JS` | `https://static.geetest.com/static/js/geetest.6.0.9.js` | 浏览器求解加载的极验核心 JS 地址 |
| `PLAYWRIGHT_API_SERVER` | `apiv6.geetest.com` | 浏览器初始化极验组件时使用的 `api_server`；不同站点/版本可能不同 |

</details>

<details>
<summary><b>v4 资源与模型</b>（3 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WULU_NINE_MODEL_PATH` | 空 | 第三方合法获取的 v4 `nine.onnx` 本地路径；设置后 `wulu-geetest-bypass-nine` 直接使用该文件，不再联网下载 |
| `HF_TOKEN` | 空 | 可选 HuggingFace 只读 Token；用于下载上游受权限保护的 v4 模型文件（如 `nine.onnx`） |
| `WULU_CACHE_DIR` | `/app/model-cache` | `wulu-geetest-bypass` 系列模型缓存目录（v3 图标方向，v4 `phrase`/`word`/`icon` 等共用）；镜像内已设置为 `/app/model-cache`，Compose 默认把 `./model-cache` 挂载到这里并在重建容器后保留缓存。手动覆盖时请填容器内绝对路径，并确保与实际挂载目标一致 |

</details>

<details open>
<summary><b>样本捕获</b>（2 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `CAPTURE_DIR` | 空 | v3 验证码样本保存目录；设置后所有进入识别流程的 v3 请求（成功与失败）都会保存样本、点选图和结果；留空关闭。目录需可写，Compose 已预留 `./captures:/app/captures` 挂载，设置 `CAPTURE_DIR=/app/captures` 即可启用 |
| `V4_CAPTURE_DIR` | 空 | v4 验证码样本保存目录；设置后所有进入识别流程的 v4 请求（成功与失败）都会保存加载到的题图/背景图、每次尝试结果和最终结果；留空关闭。目录需可写，Compose 已预留 `./v4_captures:/app/v4_captures` 挂载，设置 `V4_CAPTURE_DIR=/app/v4_captures` 即可启用 |

</details>

<details>
<summary><b>网络、Mock 与调试</b>（5 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `TLS_CA_CERT` | 未设时回退 `SSL_CERT_FILE` | 自定义 CA PEM 文件路径，用于代理拦截 HTTPS 等环境 |
| `SSL_CERT_FILE` | 空 | 标准 CA 证书环境变量，作为 `TLS_CA_CERT` 的回退 |
| `MOCK_MODE` | `0` | `1` = 不加载内核、返回模拟结果，仅用于协议自测和联调 |
| `MOCK_DELAY` | `0` | Mock 模式下每次识别延迟（秒） |

</details>

<a id="testing"></a>
## 测试与验证

### 1. 协议与接口自测（Mock 模式，不触网）

```bash
pip install fastapi uvicorn httpx numpy pillow opencv-python-headless gtlv
python smoke_test.py
python test_admin.py
python test_auth_bypass.py
python test_self_service.py
python test_capture.py
python test_v3_direct_pass.py
python test_grid_layout.py
python test_icon_click.py
python test_health_stage.py
python test_runtime.py

# v4 内核参数兼容与 phrase/icon 兜底回归（升级 wulu-geetest-bypass 前必须运行）
pip install "wulu-geetest-bypass>=0.6.0,<0.7.0" "wulu-geetest-bypass-phrase>=0.1.1,<0.2.0" "wulu-geetest-bypass-word>=0.1.1,<0.2.0" "wulu-geetest-bypass-icon>=0.2.1,<0.3.0"
python test_v4_compat.py
python test_v4_solvers.py
```

也可以直接在 GitHub Actions 查看 `smoke-test` 工作流结果；提交代码前建议在 Actions 或本地跑一遍上述脚本。

### 2. 本地测真实 v4 识别

```bash
docker run -d --name captcha-test -p 8000:8000 -e API_KEY=test \
  ghcr.io/dremous/captcha-gateway:latest
```

用极验官方 v4 演示（<https://gt4.geetest.com/demov4/slide-float-en.html>）的 `captcha_id` 发起真实滑动识别：

```bash
curl -H "X-API-Key: test" \
  "http://127.0.0.1:8000/solve?version=4&captcha_id=54088bb07d2df3c46b79f80300b0abbe&risk_type=slide"
```

期望返回 `"code":0`，`data` 内含 `lot_number / captcha_output / pass_token / gen_time` 等字段（通常 1–5 秒）。演示 `captcha_id` 失效时，从演示页 F12 的 `/load` 请求中重新获取。可顺带验证：去掉或改错 Key 返回 `40101`，`version=9` 返回 `40002`。

> [!TIP]
> 联调阶段可加 `-e MOCK_MODE=1` 返回模拟成功结果，用来确认上游系统能按规范解析响应；模拟结果不能通过真实校验。

### 3. 接入上游系统做端到端测试

1. 把服务部署到上游系统能访问的地址（同机 Docker 使用 `http://宿主机IP:8000/solve`）。
2. 上游系统选择「自定义接口」：地址填 `http://<IP>:8000/solve`，API Key 与服务端配置的一致。
3. 触发一次会下发验证码的任务；服务端日志出现 `[request_id] 开始识别 version=3/4` 即说明上游已调到本服务，随后查看识别成功日志和上游任务结果。
4. 上游业务不一定每次下发验证码，未触发时只能验证到前两步。

### 4. 九宫格求解器离线评测

`tests/grid_samples/` 内置 38 张真实 3×3 九宫格验证码样本（100 个正确格子），可在 Actions 手动触发 `eval-grid` 工作流，或本地有模型缓存时运行：

```bash
pip install -r requirements.txt
python eval_grid.py \
  --model clip-vit-base-patch32 --model-dir models/clip-vit-base-patch32
```

当前默认组合（`dot` + 温度 150 + `absolute` 0.003 + 最多 5 格）在这批 38 张样本上精确匹配 29/38、P 0.937、R 0.890、F1 0.913、平均点击 2.50（标注平均 2.63）；最佳替代组合（`dot` + 温度 200 + `absolute` 0.004）为 31/38、F1 0.933。脚本还会输出绝对/相对/gap 选格规则校准、逐格相对分数、阈值敏感度和模板对比（`--template-exp`）。样本量较小且包含失败捕获样本，建议有新样本后重新运行校准阈值。

### 5. GitHub Actions

| 工作流 | 触发 | 内容 |
| --- | --- | --- |
| `smoke-test` | push / PR | 构建 React WebUI，运行协议、管理后台、免鉴权、自助申请、v3 样本保存、v3 浏览器适配、九宫格几何、图标方向点选、v4 兼容与 phrase/word/icon 兜底及健康检查/失败阶段测试 |
| `eval-grid` | 手动触发 | 九宫格离线评测 |
| `docker` | push main / 手动触发 | 构建并推送 GHCR 镜像，启动容器检查 `/health` 和 Mock 识别 |

<a id="debug-capture"></a>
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

<a id="playwright"></a>
## Playwright 浏览器求解

v3 使用 Playwright 浏览器求解，镜像已内置 Playwright、Chromium、Xvfb 与 xdotool。默认启动即可使用：

```bash
docker run -d --name captcha-gateway -p 8000:8000 \
  ghcr.io/dremous/captcha-gateway:latest
```

- v3 请求直接加载极验页面并点击「开始验证」，在浏览器内按实际出现的组件处理：直通读取 validate、滑块模拟拖动、图标/文字点选与九宫格调用本地求解器计算坐标后在页面内点击并提交；图标方向题优先走方向箭头匹配，不适用时自动回退经典点选
- 九宫格从 `.geetest_item_wrap` 子元素 `img` 读取原始整图后交给九宫格求解器，并按 `grid_indices` 点击对应子格中心；连续选格使用轻量拟人点击并保留随机间隔；取图失败记录为 `error_stage=load`，题型保持 `nine`
- 不再在浏览器流程前调用 `get.php`/`ajax.php` 预检，避免提前消耗同一 challenge 导致滑块流程出现 `未出现滑块` 或 `old challenge`
- 点选模型仅作为浏览器页面点击坐标的本地求解器；v3 不再走 gtlv HTTP 协议流程
- 浏览器通过真实 HTTP 源加载极验官方 JS 生成 `w`（提交由页面自身完成）；滑块使用 canvas 缺口/拼图块轮廓掩码匹配定位目标并模拟拖动，普通点选按图片原始尺寸与元素宽度比例映射点击坐标，九宫格按 `grid_indices` 点击对应子格中心
- 默认在镜像内用 `Xvfb` 虚拟显示运行有头 Chromium，并通过 `xdotool` 发送系统级鼠标移动/按下/抬起事件（`PLAYWRIGHT_MOUSE_BACKEND=auto`）；主机缺少 `Xvfb`/`xdotool` 时自动回退新版无头 CDP 模式（`--headless=new`）
- 无头 CDP 模式按实际 Chromium 主版本生成普通 UA，避免旧无头 UA、自动化启动标记和过度指纹伪装触发异常流程
- 求解结果包含 `mouse_backend` 字段（`xdotool` 或 `cdp`），便于确认真实请求使用的鼠标后端
- 每个 v3 worker 首次触发时启动独立 Chromium 并常驻复用，每次只新建/关闭独立 context 与 page；浏览器断开或操作异常时只重启该 worker
- `V3_WORKERS` 控制 v3 worker 数量（`1–4`）；每个 worker 独占一个线程、一个 Xvfb 虚拟显示（`xdotool` 模式）和一个 Chromium 进程，同一 worker 一次只运行一个任务。顺序请求优先复用同一个 worker，并发请求才启用其他 worker
- 多 worker 模式下每个 worker 使用独立的 `DISPLAY` 和系统级鼠标，不复用宿主机已有 `DISPLAY`；单 worker 模式保持兼容，可复用已有可用显示
- `PLAYWRIGHT_TIMEOUT` 为单次浏览器求解整体预算；`SOLVE_TIMEOUT` 超时后对应 v3 配额会保留到底层浏览器任务结束，避免后续请求继续堆积
- 多个 v3 worker 同时运行时，极验对同一 IP/站点的并发风控压力也会增加，建议先用 `V3_WORKERS=2` 观察内存与通过率；每个 worker 会增加数百 MB Chromium 内存占用
- 内置滑块缺口检测详情（`detect`）与拖动位移自检（`slider_moved`），点选返回 `pic_type`/`coords`，便于区分识别错误和行为校验失败；同一 challenge 失败后不重试，交由调用方重新获取 challenge
- `PLAYWRIGHT_LOADER_JS`、`PLAYWRIGHT_CORE_JS`、`PLAYWRIGHT_API_SERVER` 可配置；极验 JS 地址和 `api_server` 与具体站点相关，接入前请用真实页面验证
- Playwright 失败时 `/solve` 返回 `50001`，`error_stage`、`captcha_type`（`slide`/`click`/`nine`）、`challenge_expired`、`solver=playwright` 会标明失败阶段，不再回退旧 gtlv 协议流程
- 遇到 `pic_type=space`（3D 空间点选）立即返回 `error_stage=unsupported`、`solver=none`，不消耗 challenge

<a id="limits"></a>
## 已知限制

- 真实识别成功率取决于极验风控、出口 IP 质量和验证码题型，不作保证。
- v4 的 `canvas` / `pencil` / `space` 当前不支持，请求会直接返回 `error_stage=unsupported`。
- v4 `nine` 需要自行提供可用模型：配置 `WULU_NINE_MODEL_PATH`，或提供有权限的 `HF_TOKEN`，否则会在 `load` 阶段返回 `50001`。
- v3 `nine` 九宫格真实触发依赖具体业务入口，且识别准确率仍受样本影响；失败时按 `50001` 处理并重新获取验证码。
- 单机内存有限时请调低 `V3_WORKERS` 和 `V4_MAX_CONCURRENCY`；每个 v3 worker 对应一个独立 Xvfb 与 Chromium 进程，并发越高内存占用越大。

---

如果这个项目对你有帮助，欢迎点个 Star 或在 Issue 中反馈问题。