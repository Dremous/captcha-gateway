# 环境变量

> 返回 [README](../README.md)

环境变量分为两类：可在管理后台「运行配置」中修改的运行参数（优先级：WebUI 覆盖 > 环境变量 > 默认值），以及只能通过 Docker Compose `environment` 或 `docker run -e` 设置的启动/安全配置。点击分组展开查看说明。

## 可在 WebUI 调节的运行配置（30 项）

<details open>
<summary><b>并发与超时</b>（5 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `V3_WORKERS` | `1` | v3 浏览器 worker 数量（`1–4`）；每个 worker 独占线程、Xvfb 虚拟显示和 Chromium 进程，同时只处理 1 个 v3 请求。建议内存充足时先设为 `2`；**需重启生效** |
| `V4_MAX_CONCURRENCY` | `2` | v4 并发上限（`1–16`）；未设置时兼容读取旧变量 `MAX_CONCURRENCY`。总并发上限为 `V3_WORKERS + V4_MAX_CONCURRENCY`；**需重启生效** |
| `QUEUE_TIMEOUT` | `10` | 对应版本配额满时排队秒数（`0–120`），超时返回 `50302`；`0` 表示不排队，直接返回 `50301` |
| `SOLVE_TIMEOUT` | `100` | 单次识别总预算（秒），须大于 0 且小于客户端 120 秒超时 |
| `PLAYWRIGHT_TIMEOUT` | `30` | Playwright 单次浏览器求解总预算（秒，须大于 0 且小于 120），各步骤共享该预算，不是单步超时 |

</details>

<details>
<summary><b>调用限流</b>（6 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `RATE_LIMIT_RPM` | `0` | 每来源 IP 每分钟请求上限（`0–100000`），超出返回 `42901`；`0` 关闭 |
| `RETRY_AFTER` | `5` | `42901` / `50301` / `50302` 响应的 `Retry-After`（秒，`0–3600`） |
| `AUTH_FAIL_MAX` | `60` | 同一来源 IP 在时间窗内允许的无效 API Key 次数（`0–10000`），超出返回 `42901` 且不写日志；`0` 关闭 |
| `AUTH_FAIL_WINDOW` | `60` | 无效 API Key 限流统计窗口（秒，`1–86400`）；修改后清空对应限流计数 |
| `INVALID_PARAM_MAX` | `60` | 同一来源 IP 在时间窗内允许的已鉴权非法参数请求次数（`0–10000`），超出返回 `42901` 且不写日志；`0` 关闭 |
| `INVALID_PARAM_WINDOW` | `60` | 已鉴权非法参数请求限流统计窗口（秒，`1–86400`）；修改后清空对应限流计数 |

</details>

<details>
<summary><b>自助申请</b>（2 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SELF_SERVICE_ENABLED` | `0` | `1` 开启公开申请页 `/apply` 和 `POST /api/public/keys` |
| `SELF_SERVICE_IP_DAILY_LIMIT` | `1` | 每个来源 IP 每 24 小时最多自助申请的 Key 数量（`1–1000`） |

</details>

<details>
<summary><b>Playwright 浏览器</b>（6 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PLAYWRIGHT_MOUSE_BACKEND` | `auto` | 鼠标输入后端：`auto` 在镜像内自动启用 `Xvfb + xdotool` 系统级鼠标；`xdotool` 强制启用；`cdp` 使用 Playwright/CDP 合成鼠标（无 Xvfb 环境会自动回退 `cdp`） |
| `PLAYWRIGHT_HEADLESS` | `1` | `cdp` 模式下是否无头运行；系统级 `xdotool` 模式会忽略该值并在 Xvfb 中有头运行，需无头时请同时设置 `PLAYWRIGHT_MOUSE_BACKEND=cdp` |
| `PLAYWRIGHT_LOADER_JS` | `https://static.geetest.com/static/js/gt.0.4.9.js` | 浏览器求解加载的极验加载器 JS 地址 |
| `PLAYWRIGHT_CORE_JS` | `https://static.geetest.com/static/js/geetest.6.0.9.js` | 浏览器求解加载的极验核心 JS 地址 |
| `PLAYWRIGHT_API_SERVER` | `apiv6.geetest.com` | 浏览器初始化极验组件时使用的 `api_server`；不同站点/版本可能不同 |
| `PLAYWRIGHT_CHROMIUM_PATH` | 空 | 自定义 Chromium/Chrome 可执行文件路径；留空自动探测；**需重启生效** |

</details>

<details>
<summary><b>九宫格求解器</b>（7 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `NINE_SOLVER_ENABLED` | `1` | `0` 关闭九宫格求解器，v3 点选不使用本地九宫格识别，直接由经典点选求解器处理 |
| `NINE_SCORE_METHOD` | `direct` | 打分方式：`direct`（图像向量直接相似度，MobileCLIP-S0 推荐）、`dot`（标签分布点积）、`hist`（直方图交集） |
| `NINE_SCORE_TEMPERATURE` | `10` | softmax 温度；默认 10，须大于 0 且不超过 10000，按默认模型 MobileCLIP-S0 校准 |
| `NINE_SCORE_THRESHOLD_MODE` | `absolute` | 选格阈值模式：`absolute`（绝对分数，默认校准值）或 `relative_max`（最高分相对比例） |
| `NINE_SCORE_THRESHOLD` | `0.493094` | 阈值（`0–1`）；`absolute` 下为绝对分数，`relative_max` 下为最高分比例 |
| `NINE_MAX_MATCHES` | `5` | 单张九宫格最多点击格数（兼容最多 5 个正确答案）；阈值筛不出时至少点最高分 1 格 |
| `NINE_ORT_THREADS` | `2` | ONNX Runtime 推理线程数（`1–256`） |

> 升级提示：通过 WebUI 或环境变量显式保存的九宫格配置优先于默认值；从旧 CLIP 版本升级时，请重置旧的打分参数（如 `dot` / 温度 `150` / 阈值 `0.003`）以启用 MobileCLIP-S0 默认配置。

</details>

<details>
<summary><b>日志与样本</b>（4 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LOG_RETENTION_DAYS` | `30` | 打码记录保留天数（`0–36500`），`0` 表示不按时间清理 |
| `LOG_MAX_ROWS` | `20000` | 打码记录最大保留条数（`0–1000000`），`0` 表示不限制 |
| `CAPTURE_DIR` | 空 | v3 验证码样本保存目录；设置后所有进入识别流程的 v3 请求（成功与失败）都会保存样本、点选图和结果；留空关闭。目录需可写，Compose 已预留 `./captures:/app/captures` 挂载，设置 `CAPTURE_DIR=/app/captures` 即可启用 |
| `V4_CAPTURE_DIR` | 空 | v4 验证码样本保存目录；设置后所有进入识别流程的 v4 请求（成功与失败）都会保存加载到的题图/背景图、每次尝试结果和最终结果；留空关闭。目录需可写，Compose 已预留 `./v4_captures:/app/v4_captures` 挂载，设置 `V4_CAPTURE_DIR=/app/v4_captures` 即可启用 |

</details>

## 仅通过环境变量配置（19 项）

<details open>
<summary><b>基础运行</b>（5 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `API_KEY` | 空 | 固定调用 Key，设置后校验请求头 `X-API-Key`，不匹配返回 `40101`；与 WebUI Key 同时生效 |
| `TZ` | `Asia/Shanghai`（Compose） | 容器时区 |
| `DATA_DIR` | 项目目录下 `data`（镜像内 `/app/data`） | SQLite 数据目录 |
| `DB_PATH` | `<DATA_DIR>/captcha-gateway.db` | 数据库文件路径，设置后覆盖默认值 |
| `WEBUI_DIST` | 项目目录下 `webui_dist`（镜像内 `/app/webui_dist`） | 管理后台前端构建产物目录 |

</details>

<details>
<summary><b>管理后台</b>（6 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `ADMIN_USERNAME` | `admin` | 管理后台显示名称，仅用于界面展示，不参与登录校验；登录只校验 `ADMIN_PASSWORD` |
| `ADMIN_PASSWORD` | 空 | 管理后台登录密码；留空则管理后台禁用 |
| `ADMIN_SESSION_HOURS` | `24` | 管理后台会话有效期（小时，大于 0 且不超过 720） |
| `ADMIN_LOGIN_MAX_FAILURES` | `10` | 同一来源 IP 在时间窗内允许的管理登录失败次数（`0–10000`）；`0` 关闭登录限流 |
| `ADMIN_LOGIN_WINDOW` | `300` | 管理登录失败计数窗口（秒，`1–86400`） |
| `COOKIE_SECURE` | `0` | `1` 时会话 Cookie 仅通过 HTTPS 发送；纯 HTTP 部署保持 `0` |

</details>

<details>
<summary><b>模型与缓存</b>（4 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `NINE_MODEL_DIR` | `/app/models/mobileclip-s0` | 九宫格 ONNX 模型与文本向量缓存目录；默认使用镜像内置模型，无需挂载或设置。仅手动覆盖该变量时才需确保目录可用，入口脚本会按模型标识从镜像内置目录复制或更新初始模型 |
| `WULU_CACHE_DIR` | `/app/model-cache` | `wulu-geetest-bypass` 系列模型缓存目录（v3 图标方向，v4 `phrase`/`word`/`icon` 等共用）；镜像已预置公开模型到 `/app/model-cache`，运行时无需联网下载，也无需挂载缓存目录。手动覆盖时请填容器内绝对路径并确保目录可用 |
| `WULU_NINE_MODEL_PATH` | 空 | 第三方合法获取的 v4 `nine.onnx` 本地路径；设置后 `wulu-geetest-bypass-nine` 直接使用该文件，不再联网下载 |
| `HF_TOKEN` | 空 | 可选 HuggingFace 只读 Token；用于下载上游受权限保护的 v4 模型文件（如 `nine.onnx`） |

</details>

<details>
<summary><b>网络与调试</b>（4 项）</summary>

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `TLS_CA_CERT` | 未设时回退 `SSL_CERT_FILE` | 自定义 CA PEM 文件路径，用于代理拦截 HTTPS 等环境 |
| `SSL_CERT_FILE` | 空 | 标准 CA 证书环境变量，作为 `TLS_CA_CERT` 的回退 |
| `MOCK_MODE` | `0` | `1` = 不加载内核、返回模拟结果，仅用于协议自测和联调 |
| `MOCK_DELAY` | `0` | Mock 模式下每次识别延迟（秒） |

</details>