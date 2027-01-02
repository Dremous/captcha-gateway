# 架构与求解内核

> 返回 [README](../README.md)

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
    PW --> Solvers["本地点选求解器<br/>MobileCLIP-S0 九宫格 / 图标方向 / gtlv 经典点选"]
    V4 --> Wulu["wulu-geetest-bypass"]
    Gateway --> SQLite[("SQLite<br/>Key / 记录 / 设置")]
    Gateway --> Health["/health"]
    Gateway --> Pages["/ · /admin · /apply"]
```

- **v3 调用链**：`/solve` 直接进入 Playwright 页面加载流程，在浏览器内完成题型判别与求解（直通/滑块/图标点选/文字点选/九宫格），不做 `get.php`/`ajax.php` 预检；`pic_type=icon` 为方向箭头匹配题时，由 `icon_click_solver.py` 抽取提示条方向并调用方向检测模型，结果与提示方向不匹配时自动回退经典点选；九宫格交给本地 MobileCLIP-S0 求解器（保留 CLIP ViT-B/32 模型规格用于离线评测对照）。
- **v4 调用链**：由 `wulu-geetest-bypass` 统一求解；镜像构建阶段已将公开的 `phrase`/`word`/`icon` 模型预下载到 `/app/model-cache`，运行时无需访问 HuggingFace（`nine` 仍需自行提供模型）；`v4_solvers.py` 为 `phrase` 增加定位低阈值兜底、缺字 OCR 重试、CTC 候选字与离线四字词表辅助语序，为 `word` 增加候选不足时的置信度/图像变体重试，为 `icon` 未知方向资源增加 `similarity` 相似度回退；`pencil` / `space` 在入口直接返回 `error_stage=unsupported`，不消耗上游验证码；`canvas` 由上游 0.6.1+ 求解。
- **数据面**：API Key、打码记录、错误日志和系统设置保存在 SQLite；管理后台通过 `/api/admin/*` 访问，自助申请走 `/api/public/*`。

## 识别内核

| 版本 | 内核 | 说明 |
| --- | --- | --- |
| v3 | Playwright 浏览器统一求解 + 自建九宫格/图标方向点选求解器 + [gtlv](https://pypi.org/project/gtlv/) 经典点选回退 + `gt_nine.py` 结果适配 | 直接加载页面并在浏览器内点击开始验证，由页面实际出现的组件区分直通、滑块、图标点选、文字点选和 3×3 九宫格（`pic_type=nine` 由 MobileCLIP-S0 标签分布匹配求解，按 1 基 `col_row` 编码答案；`pic_type=icon` 优先用 `wulu-geetest-bypass-icon` 方向检测 + 提示条箭头抽取匹配，失败自动回退经典点选）；不提前请求 `get.php`/`ajax.php`，避免破坏同一 challenge；遇到 `pic_type=space` 快速报不支持 |
| v4 | [wulu-geetest-bypass 0.6.1+](https://github.com/wulu007/geetest-bypass) | 纯 Python；已支持并实测可用：`slide` / `match` / `word` / `phrase` / `winlinze` / `ai` / `svg_seed` / `icon` / `svg_icon` / `voice`；`canvas` 已接入上游求解；`phrase` 增强 OCR 与离线词表语序校正，`word` 增强候选字重试，`icon` 未知方向资源回退 `similarity`；`nine` 依赖本地/授权模型；`pencil` / `space` 不支持 |

> v3 文字点选（`pic_type=word`）按底部提示字顺序点击；v4 `phrase`（语序点选）不提供目标字提示，由字典/语序模型推断点击顺序。

## Playwright 浏览器求解

v3 使用 Playwright 浏览器求解，镜像已内置 Playwright、Chromium、Xvfb 与 xdotool。默认启动即可使用：

```bash
docker run -d --name captcha-gateway -p 8000:8000 \
  ghcr.io/dremous/captcha-gateway:latest
```

- v3 请求直接加载极验页面并点击「开始验证」，在浏览器内按实际出现的组件处理：直通读取 validate、滑块模拟拖动、图标/文字点选与九宫格调用本地求解器计算坐标后在页面内点击并提交；图标方向题优先走方向箭头匹配，不适用时自动回退经典点选
- 九宫格从 `.geetest_item_wrap` 子元素 `img` 读取原始整图后交给九宫格求解器，并按 `nine_indices` 点击对应子格中心；连续选格使用轻量拟人点击并保留随机间隔；取图失败记录为 `error_stage=load`，题型保持 `nine`
- 不再在浏览器流程前调用 `get.php`/`ajax.php` 预检，避免提前消耗同一 challenge 导致滑块流程出现 `未出现滑块` 或 `old challenge`
- 点选模型仅作为浏览器页面点击坐标的本地求解器；v3 不再走 gtlv HTTP 协议流程
- 浏览器通过真实 HTTP 源加载极验官方 JS 生成 `w`（提交由页面自身完成）；滑块使用 canvas 缺口/拼图块轮廓掩码匹配定位目标并模拟拖动，普通点选按图片原始尺寸与元素宽度比例映射点击坐标，九宫格按 `nine_indices` 点击对应子格中心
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