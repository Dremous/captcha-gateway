# captcha-gateway

实现「自定义打码接口规范」的开源验证码适配服务。同一地址同时支持极验三代（v3）与四代（v4），通过 `version` 参数分流，可直接接入兼容该规范的上游业务系统。

识别内核均为开源项目：

| 版本 | 内核 | 说明 |
| --- | --- | --- |
| v3 | [gtlv](https://pypi.org/project/gtlv/) + 自建九宫格求解器 + `gt_nine.py` 协议适配 | 经典点选/滑动走 gtlv；3×3 实景图片九宫格（`pic_type=nine`）由 CLIP 标签分布匹配求解，按 1 基 `col_row` 编码答案并携带 `pic` 校验，非九宫格自动回退 gtlv |
| v4 | [wulu-geetest-bypass](https://github.com/wulu007/geetest-bypass) | 纯 Python，slide / icon / word / phrase / match / winlinze / voice 等 10 类求解器 |

> 仅供学习交流。请遵守极验及相关服务条款，勿用于商业用途。

## 部署

### Docker（推荐）

```bash
cd captcha-gateway
ADMIN_PASSWORD=你的管理密码 API_KEY=你的密钥 docker compose up -d --build
```

也可以不本地构建，直接使用 GHCR 镜像版 `docker-compose.image.yml`（配置项与本地构建版一致，启动时自动拉取 `latest`）：

```bash
ADMIN_PASSWORD=你的管理密码 API_KEY=你的密钥 \
  docker compose -f docker-compose.image.yml up -d
```

需要固定版本时，把 `docker-compose.image.yml` 中的镜像改为 `ghcr.io/dremous/captcha-gateway:sha-<短提交>`。

使用本地构建版时，首次构建需下载识别依赖（onnxruntime、opencv 等）以及九宫格用的 CLIP 量化 ONNX 模型（约 154MB，固定 HuggingFace 提交与 sha256 校验，构建时同时预计算 1921 个物体标签的文本向量），镜像较大属正常现象。v4 内核模型在首次使用时自动下载（托管在 HuggingFace，国内可设置 `HF_ENDPOINT=https://hf-mirror.com`）；九宫格模型已打包进镜像，运行时无需联网。

也可以直接使用 GitHub Actions 推送到 GHCR 的镜像（`main` 更新自动构建，标签 `latest` / `main` / `sha-<短提交>`）：

```bash
docker volume create captcha-gateway-data
docker run -d --name captcha-gateway --restart unless-stopped \
  -p 8000:8000 \
  -e API_KEY=你的密钥 \
  -e ADMIN_PASSWORD=你的管理密码 \
  -v captcha-gateway-data:/app/data \
  ghcr.io/dremous/captcha-gateway:latest
```

根路径 `http://<服务器IP>:8000/` 是导航页，管理后台地址：`http://<服务器IP>:8000/admin`。

### 手动

前后端分离开发，前端为 React 18 + Vite：

```bash
# 1. 构建管理后台静态资源（产物在 webui/dist，FastAPI 从 webui_dist 读取）
cd webui && npm install && npm run build && cd ..

# 2. 启动后端（需 Python 3.11+）
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
rm -rf webui_dist && cp -r webui/dist webui_dist
# 可选但推荐：提前下载九宫格 CLIP 模型并预计算文本向量；不执行会回退 gtlv 经典点选
python grid_solver.py --prepare --model clip-vit-base-patch32 --model-dir models/clip-vit-base-patch32
ADMIN_PASSWORD=你的管理密码 GRID_MODEL_DIR=$PWD/models/clip-vit-base-patch32 \
  API_KEY=你的密钥 uvicorn main:app --host 0.0.0.0 --port 8000
```

前端热更新开发：后端保持运行在 `8000`，另开终端执行 `cd webui && npm run dev`，访问 `http://127.0.0.1:5173/admin/`（Vite 已把 `/api` 代理到 `http://127.0.0.1:8000`）。

## 接入配置

在上游业务系统中勾选「自定义接口」，接口地址填 `http://<服务器IP>:8000/solve`，API Key 与服务端 `API_KEY` 一致。等价 YAML：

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

## WebUI 管理后台

访问 `http://<服务器IP>:8000/admin`，使用环境变量 `ADMIN_PASSWORD` 登录（`ADMIN_USERNAME` 默认 `admin`；未设置 `ADMIN_PASSWORD` 时管理后台禁用）。前端使用 React 18 + Vite 构建，产物由 FastAPI 直接托管，无需额外容器。

包含以下页面：

- **仪表盘**：今日打码数、今日打码成功率、平均耗时、启用 Key 数；24 小时 / 7 天打码趋势；v3/v4 版本分布、结果码分布与最近打码记录。仪表盘统计只计入真正进入识别流程的记录，鉴权失败、缺少参数、限流与排队失败等未进入识别的调用记录在「错误日志」中查看。
- **API Key**：按名称下发新 Key（完整 Key 只在创建时显示一次，数据库只保存 SHA-256 哈希与前缀），支持启用、停用和撤销；列表展示累计调用次数、打码成功率、最后使用时间。
- **打码记录**：只显示已进入识别流程的记录，按版本、结果、API Key 筛选，分页查看 request_id、返回码、耗时、来源 IP 与错误信息。
- **错误日志**：单独显示未进入识别的调用，包含 `40101` 鉴权失败、`40001` 缺少参数、限流与排队失败等，可按版本、API Key 筛选。
- **系统设置**：配置本机免鉴权开关与 IP 子网白名单。

调用方把下发的 Key 放到请求头 `X-API-Key: cgw_...`。环境变量 `API_KEY` 继续兼容，可作为固定调用 Key；`API_KEY` 为空且没有任何 WebUI Key 时，服务保持开放模式不校验调用方 Key。

后台数据存储在 SQLite（默认 `/app/data/captcha-gateway.db`），Docker 部署请挂载 `/app/data` 持久化。打码记录默认保留 30 天、最多 20000 条，自动清理。

### 自助申请 API Key

设置 `SELF_SERVICE_ENABLED=1` 后开放公开申请页 `http://<服务器IP>:8000/apply`，无需管理员登录：

- 用户填写应用名称和用途说明（可选）后立即发放 `cgw_` 开头的 Key，完整 Key 只显示一次。
- 同一来源 IP 每 24 小时默认最多申请 1 个 Key，可用 `SELF_SERVICE_IP_DAILY_LIMIT` 调整。
- 只按实际来源 IP 限频，不信任 `X-Forwarded-For`；放在反向代理后时注意所有请求可能共享代理 IP。
- 「申请 API Key」页面展示当前接口地址，支持一键复制接口地址、API Key，或一次复制两者；接口地址优先使用后台「系统设置」配置的域名。
- 管理员可在「API Key」列表中看到来源标签「自助申请」、用途说明和申请 IP，并可随时停用或撤销。
- 该开关默认关闭；`/api/public/keys` 只负责创建 Key，不能查询列表、统计或其他用户数据。

```bash
docker run -d --name captcha-gateway --restart unless-stopped \
  -p 8000:8000 \
  -e API_KEY=你的密钥 -e ADMIN_PASSWORD=你的管理密码 \
  -e SELF_SERVICE_ENABLED=1 \
  -v captcha-gateway-data:/app/data \
  ghcr.io/dremous/captcha-gateway:latest
```

### 调用方免鉴权（WebUI 系统设置）

管理后台「系统设置」可配置**接口访问域名**（例如 `https://captcha.example.com`），用于 `/apply` 和导航页展示、复制接口地址；留空时使用当前访问页面的域名，裸域名会自动补全 `https://`，最终接口地址为 `<域名>/solve`。

打码接口默认校验 `X-API-Key`，但以下来源可在管理后台「系统设置」页面配置免鉴权，修改后立即生效并持久化到 SQLite：

- **本机免鉴权**：开关默认开启。开启后来源为 `127.0.0.0/8`、`::1` 或 IPv4 映射地址的请求免 Key。
- **IP 子网白名单**：多行输入 IPv4/IPv6 CIDR 或单个 IP，也支持逗号分隔，例如 `192.168.0.0/24`、`10.0.0.0/8`、`fd00::/8`；留空表示关闭子网免鉴权。单个 IP 保存后自动规范化为 `/32` 或 `/128`，非法 CIDR 会拒绝保存且不会部分更新。

管理接口：`GET /api/admin/settings` 读取设置，`PUT /api/admin/settings` 更新设置，均需要管理员登录。

说明：

- 免鉴权只作用于打码接口 `/solve`（含 `/solve/`）；`/` 导航页、`/admin` 和 `/api/admin` 始终不在免鉴权范围内。
- 只按实际 TCP 连接来源 IP 判断，不读取可伪造的 `X-Forwarded-For`；服务放在反向代理后时，看到的是代理地址，应把代理地址/子网加入白名单或让代理透传连接信息。
- 命中免鉴权的请求在记录中 Key 名称显示为「本机免鉴权」或「IP 白名单免鉴权」，不占用任何 API Key 计数。
- Docker 默认 `-p 8000:8000` 端口映射下，宿主机访问容器端口时来源 IP 通常是 Docker 网桥网关（如 `172.17.0.1`），不会被识别为回环地址。需要本机免鉴权时，可使用 `--network host` 运行容器，或在后台把对应 Docker 子网（如 `172.17.0.0/16`）加入白名单；注意只放行可信子网。
- 旧的 `AUTH_BYPASS_LOCALHOST`、`AUTH_BYPASS_CIDRS` 环境变量已移除，不再读取；已有部署升级后默认保持「本机免鉴权开启、白名单为空」。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `API_KEY` | 空 | 固定调用 Key，设置后校验请求头 `X-API-Key`，不匹配返回 `40101`；与 WebUI 下发的 Key 同时生效 |
| `SELF_SERVICE_ENABLED` | `0` | `1` 开启公开自助申请页 `/apply` 和 `POST /api/public/keys`；`0` 关闭 |
| `SELF_SERVICE_IP_DAILY_LIMIT` | `1` | 每个来源 IP 每 24 小时最多自助申请的 API Key 数量 |
| `ADMIN_USERNAME` | `admin` | 管理后台登录用户名 |
| `ADMIN_PASSWORD` | 空 | 管理后台登录密码；留空则管理后台禁用 |
| `ADMIN_SESSION_HOURS` | `24` | 管理后台会话有效期（小时） |
| `COOKIE_SECURE` | `0` | `1` 时会话 Cookie 仅通过 HTTPS 发送；纯 HTTP 部署保持 `0` |
| `DATA_DIR` | 项目目录下 `data`（镜像内 `/app/data`） | SQLite 数据目录 |
| `DB_PATH` | `<DATA_DIR>/captcha-gateway.db` | 数据库文件路径，设置后覆盖 `DATA_DIR` 默认值 |
| `WEBUI_DIST` | 项目目录下 `webui_dist`（镜像内 `/app/webui_dist`） | 管理后台前端构建产物目录 |
| `LOG_RETENTION_DAYS` | `30` | 打码记录保留天数，`0` 表示不按时间清理 |
| `LOG_MAX_ROWS` | `20000` | 打码记录最大保留条数，`0` 表示不限制 |
| `MAX_CONCURRENCY` | `2` | 同时识别的最大请求数 |
| `QUEUE_TIMEOUT` | `10` | 并发满时的排队秒数，超时返回 `50302`；`0` 表示不排队、直接返回 `50301` |
| `SOLVE_TIMEOUT` | `100` | 单次识别总预算（秒），须小于客户端 120 秒超时 |
| `RETRY_AFTER` | `5` | `42901/50301/50302` 响应的 `Retry-After` 头（秒） |
| `RATE_LIMIT_RPM` | `0` | 每来源 IP 每分钟请求上限，超出返回 `42901`；`0` 关闭 |
| `MOCK_MODE` | `0` | `1` = 不加载内核、返回模拟结果，仅用于协议自测 |
| `TLS_CA_CERT` | 未设时回退 `SSL_CERT_FILE` | 自定义 CA PEM 文件路径，用于 HTTPS 被代理拦截等 wreq 内置根证书不信任的环境 |
| `CAPTURE_DIR` | 空 | 临时调试用：设置后在容器内该目录保存 v3 请求的原始下载图、送入点选模型的图片和每次求解结果/错误；留空关闭 |
| `GRID_SOLVER_ENABLED` | `1` | `0` 关闭九宫格求解器，v3 全部走 gtlv 经典点选 |
| `GRID_MODEL_NAME` | `clip-vit-base-patch32` | 九宫格 CLIP 模型规格名（当前仅内置该规格） |
| `GRID_MODEL_DIR` | `/app/models/<模型名>` | 九宫格 ONNX 模型与文本向量缓存目录；模型缺失时自动回退 gtlv |
| `GRID_SCORE_METHOD` | `dot` | 打分方式：`dot`（标签分布点积，默认/推荐）、`hist`（直方图交集）、`direct`（图像向量直接相似度） |
| `GRID_SCORE_TEMPERATURE` | `100` | softmax 温度；`dot` 推荐 100（真实样本正例相对分 ≥0.3，干扰项 ≤0.1 量级） |
| `GRID_SCORE_THRESHOLD_MODE` | `relative_max` | 选格阈值模式：`relative_max`（按当前图最高分的相对比例，默认/推荐）或 `absolute` |
| `GRID_SCORE_THRESHOLD` | `0.25` | 阈值；`relative_max` 下为最高分比例（如 0.25 表示 ≥ 最高分×0.25），`absolute` 下为绝对分数 |
| `GRID_MAX_MATCHES` | `5` | 单张九宫格最多点击格数；阈值筛不出时至少点最高分 1 格 |

### 临时保存 v3 验证码样本

排查真实 v3 点选识别失败时，可挂载一个目录并设置 `CAPTURE_DIR`：

```bash
docker network create captcha-gateway-net 2>/dev/null || true
docker run -d --name captcha-gateway --restart unless-stopped \
  --network captcha-gateway-net -p 8000:8000 \
  -e API_KEY=你的密钥 -e CAPTURE_DIR=/captures \
  -v /root/captcha-samples:/captures \
  ghcr.io/dremous/captcha-gateway:latest
```

每个 v3 请求会生成一个子目录，包含 `meta.json`、`download_XX.*`（gtlv 下载原图）、`click_XX.*`（实际送入点选模型的图）、`click_XX.json`（检测/指派结果）、`outcome.json`（最终成功或失败原因）。调试完成后去掉 `CAPTURE_DIR` 即可关闭。

## 协议行为对照

- `GET {url}?version=3&gt=...&challenge=...` / `GET {url}?version=4&captcha_id=...&risk_type=...&user_info=...`；`version` 缺省按 `3` 处理
- `risk_type` 有值时（含 `icon|<ts>|<nonce>|<hmac>` 签名串）原样发送，不截断、不校验枚举；请求未带时不发送（兼容层覆盖了 wulu-geetest-bypass 默认填 `ai` 的行为）
- `user_info` 有值时在 `load` 中原样作为查询参数带上，请求未带时不发送（wulu-geetest-bypass 0.5.x 未实现该参数，由 `GeetestV4Compat` 兼容层补齐）
- 成功：`code=0` + `data`（v3 返回 `challenge/validate`，其中 challenge 为内核最终使用值；v4 返回 `captcha_id/lot_number/captcha_output/pass_token/gen_time`，`captcha_output` 不做 URL 编码）；必填字段为空视为识别失败
- 失败：非 `0` `code` + `message` + `request_id`，`data=null`，并返回对应 4xx/5xx；未匹配路由 / 非 GET 方法等框架错误也转为同一 JSON 信封
- 只有**尚未开始识别**就拒绝（限流 `42901`、繁忙 `50301`、排队超时 `50302`）才带 `Retry-After` 让客户端原参重试；识别失败 / 超时一律 `50001`，由客户端换新验证码后重新调用
- 内核内部重试各 3 次（v3 换图 / 换 challenge，v4 `resolve(retry=3)`）

| code | 含义 | HTTP |
| --- | --- | --- |
| `0` | 成功 | 200 |
| `40001` | 缺少必填参数 | 400 |
| `40002` | 不支持的 version | 400 |
| `40101` | API Key 无效 | 401 |
| `42901` | 频率超限（带 Retry-After） | 429 |
| `50301` / `50302` | 服务繁忙 / 排队超时（带 Retry-After） | 503 |
| `50001` | 识别失败或超时 | 500 / 504 |

## 实际测试

### 1. 协议自测（不触网、无需识别内核）

验证协议信封 / 鉴权 / 错误码 / 排队行为，以及管理后台登录、API Key 下发与启停、统计与日志、本机与 IP 子网免鉴权、自助申请 Key 流程：

```bash
pip install fastapi uvicorn httpx
python smoke_test.py
python test_admin.py
python test_auth_bypass.py
python test_self_service.py
```

v4 内核兼容层回归测试（验证 `risk_type` / `user_info` 查询参数与 `resolve()` 返回字段提取，不发网络请求）：

```bash
pip install wulu-geetest-bypass
python test_v4_compat.py
```

### 2. 本地起服务测真实 v4 识别

```bash
docker run -d --name captcha-test -p 8000:8000 -e API_KEY=test \
  ghcr.io/dremous/captcha-gateway:latest
```

用极验官方 v4 演示（<https://gt4.geetest.com/demov4/slide-float-en.html>）的 `captcha_id` 做一次真实滑动识别：

```bash
curl -H "X-API-Key: test" \
  "http://127.0.0.1:8000/solve?version=4&captcha_id=54088bb07d2df3c46b79f80300b0abbe&risk_type=slide"
```

期望返回 `"code":0` 且 `data` 内含 `lot_number / captcha_output / pass_token / gen_time` 等五字段（通常 1–5 秒）。演示 `captcha_id` 若失效，从演示页 F12 的 `/load` 请求里重新取。顺带可验证错误路径：去掉或改错 `X-API-Key` 应得 `40101`，把 `version` 改成 `9` 应得 `40002`。

> 只做联调时可加 `-e MOCK_MODE=1`：服务返回模拟成功结果，用来确认上游系统是否按规范调通并解析响应；模拟值不能通过真实校验，不能替代真实识别。

### 3. 接入上游业务系统做端到端测试

1. 把服务部署到上游系统能访问的地址（同机 Docker 直接用 `http://宿主机IP:8000/solve`）
2. 上游系统勾选「自定义接口」：地址填 `http://<IP>:8000/solve`，API Key 与服务端 `API_KEY` 一致
3. 触发一次会下发验证码的任务；服务端日志出现 `[request_id] 开始识别 version=3/4` 即说明上游系统已按规范调到本服务，随后看识别成功日志及上游任务结果
4. 上游业务不一定每次下发验证码；没触发时只能验证到前两步

### 4. 九宫格求解器离线评测

`tests/grid_samples/` 内置 9 张真实 3×3 九宫格验证码样本（23 个正确格子），可在 GitHub Actions 手动触发 `eval-grid` 工作流，或本地有模型缓存时运行：

```bash
pip install -r requirements.txt
python eval_grid.py --model clip-vit-base-patch32 --model-dir models/clip-vit-base-patch32
```

预期默认组合（`dot` + 温度 100 + `relative_max` 0.25）在这批样本上 9/9 精确匹配；脚本还会输出逐格相对分数、阈值敏感度和模板对比（`--template-exp`）。注意样本量较小，真实结果仍以端到端验证为准。

### 5. 看 GitHub Actions

仓库的 `smoke-test`、`eval-grid` 与 `docker` 工作流在每次推送时自动构建 React WebUI、运行协议/管理后台/免鉴权/自助申请测试、九宫格评测、镜像构建推送和容器启动检查，可在 Actions 页面直接查看结果。

## 已知限制

- 真实识别成功率取决于极验风控、出口 IP 质量与验证码类型，不作保证；v4 的 `pencil/space` 等类型内核暂不支持，会返回 `50001`
- v3 的 nine 九宫格已适配 `pic_type=nine` 的 1 基 `col_row` 答案格式与 `pic` 字段；icon/icon1/文字点选仍沿用 gtlv 的 `x_y` 编码。验证失败会如实返回非 0 码
- 单机内存有限时请调低 `MAX_CONCURRENCY`