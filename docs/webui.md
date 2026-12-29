# WebUI 管理后台

> 返回 [README](../README.md)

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

## API Key 与调用鉴权

- 调用方把 Key 放到请求头 `X-API-Key: cgw_...`，不要放进 URL 查询参数（避免被访问日志记录下来）。
- 环境变量 `API_KEY` 作为固定 Key 继续兼容。
- `API_KEY` 为空且数据库里没有任何 WebUI Key 时，服务进入开放模式，不校验调用方 Key；如果需要严格控制访问，请保留至少一个可用 Key 或设置 `API_KEY`。
- 每个来源 IP 默认在 60 秒内最多产生 60 次无效 Key 尝试，超过后临时返回 `42901`；可用 `AUTH_FAIL_MAX`、`AUTH_FAIL_WINDOW` 调整或关闭。

## 自助申请 API Key

设置环境变量 `SELF_SERVICE_ENABLED=1`（Compose 中修改后重启容器）即可开放 `http://<服务器IP>:8000/apply`，无需管理员登录：

- 填写应用名称和用途说明（可选）后立即发放 `cgw_` 开头的 Key，完整 Key 只显示一次。
- 同一来源 IP 每 24 小时默认最多申请 1 个 Key，可用 `SELF_SERVICE_IP_DAILY_LIMIT` 调整。
- 只按实际来源 IP 限频，不信任 `X-Forwarded-For`；放在反向代理后时注意所有请求可能共享代理 IP。
- 页面展示当前接口地址，支持复制接口地址、复制 API Key，或一键复制接口地址和 API Key。
- 管理员可在「API Key」列表看到来源标签「自助申请」、用途说明和申请 IP，并可随时停用或撤销。
- 自助申请默认关闭；`/api/public/keys` 只负责创建 Key，不能查询列表、统计或其他用户数据。

## 运行配置

管理后台「运行配置」提供独立的可视化运行参数配置页，无需再为了改并发、限流或 Playwright 参数频繁编辑 Docker Compose：

- 配置持久化到 SQLite `settings` 表，随 `/app/data` 数据卷保留。
- 优先级：**WebUI 覆盖 > 环境变量 > 默认值**；每项显示当前生效值来源（WebUI / 环境变量 / 默认值）。
- 支持分组配置：并发与超时、调用限流、自助申请、Playwright 浏览器、九宫格求解器、日志与样本。
- 「恢复默认」清除 WebUI 覆盖，回退到环境变量或默认值。
- 「保存配置」立即应用无需重启的项，并提示哪些修改需要重启。
- 「保存并重启服务」会先保存全部修改，再在容器内原地重启服务进程，使 `V3_WORKERS`、`V4_MAX_CONCURRENCY`、`PLAYWRIGHT_CHROMIUM_PATH` 等启动期配置生效；不依赖 Docker restart 策略。
- 重启会中断当前正在处理的识别请求，并清空内存中的管理员会话，重启完成后需要重新登录管理后台；页面会自动等待 `/health` 恢复后刷新。
- 修改 `CAPTURE_DIR`、`V4_CAPTURE_DIR` 前需确保对应目录已挂载进容器并可写。
- 只能通过环境变量配置的项见 [环境变量配置](configuration.md) 中的「仅通过环境变量配置」章节。

管理接口：`GET /api/admin/runtime-settings`、`PUT /api/admin/runtime-settings`、`DELETE /api/admin/runtime-settings/{key}`、`POST /api/admin/restart`（均需要管理员登录）。

## 系统设置

管理后台「系统设置」包含以下项目，修改后立即生效并持久化到 SQLite：

### 接口访问域名

例如填写 `https://captcha.example.com`：

- 用于 `/apply` 和导航页展示、复制接口地址，最终地址为 `<域名>/solve`。
- 支持完整 `http(s)` 地址或裸域名；裸域名自动补全 `https://`，末尾斜杠自动去除。
- 不允许包含路径、查询参数或锚点。
- 留空时回退到当前访问页面的域名；该配置只影响页面展示，不改变服务监听地址。

### 本机免鉴权与 IP 子网白名单

- **本机免鉴权**：默认开启。来源为 `127.0.0.0/8`、`::1` 或 IPv4 映射回环地址的请求免 Key。
- **IP 子网白名单**：支持多行 IPv4/IPv6 CIDR 或单个 IP，也支持逗号分隔，例如 `192.168.0.0/24`、`10.0.0.0/8`、`fd00::/8`；留空表示关闭。单个 IP 自动规范化为 `/32` 或 `/128`，非法 CIDR 会拒绝保存且不会部分更新。

> [!IMPORTANT]
> - 免鉴权只作用于 `/solve`（含 `/solve/`）；`/`、`/admin` 和 `/api/admin` 始终不受免鉴权影响。
> - 只按实际 TCP 连接来源 IP 判断，不读取可伪造的 `X-Forwarded-For`。放在反向代理后时看到的是代理地址，应把代理地址/子网加入白名单或让代理透传连接信息。
> - 命中免鉴权的请求在记录中 Key 名称显示为「本机免鉴权」或「IP 白名单免鉴权」，不占用 API Key 计数。
> - Docker 默认 `-p 8000:8000` 映射下，宿主机访问容器端口通常显示为 Docker 网桥网关 IP（如 `172.17.0.1`），不会被识别为回环地址。需要本机免鉴权时可用 `--network host`，或把 Docker 子网加入白名单；只应放行可信子网。
> - 旧的 `AUTH_BYPASS_LOCALHOST`、`AUTH_BYPASS_CIDRS` 环境变量已移除，不再读取。

管理接口：`GET /api/admin/settings`、`PUT /api/admin/settings`（需要管理员登录），以及公开的 `GET /api/public/status`（返回自助申请状态、`public_base_url`、`api_url`）。