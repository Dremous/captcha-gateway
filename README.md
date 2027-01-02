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

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [接口接入](docs/api.md) | 接入地址、接口参数、响应与错误码、真实 v4 与端到端测试 |
| [部署与运行](docs/deployment.md) | Docker Compose、Docker 直接运行、部署约束、手动运行与开发、健康检查、验证码样本调试 |
| [WebUI 管理后台](docs/webui.md) | 管理页面、API Key 与鉴权、自助申请、运行配置、系统设置 |
| [环境变量配置](docs/configuration.md) | 可在 WebUI 调节的运行配置与仅环境变量配置 |
| [架构与求解内核](docs/architecture.md) | 架构流程、识别内核、Playwright 浏览器求解 |
| [开发与测试](docs/development.md) | 协议自测、九宫格离线评测、GitHub Actions |

<a id="features"></a>
## 功能与入口

- **统一接口**：`GET /solve` 兼容 v3/v4，支持 `X-API-Key`、本机免鉴权（默认关闭）、IP 子网白名单和无效 Key 限流。
- **多内核求解**：v3 由 Playwright 在浏览器内直接判型并求解直通/滑块/图标点选/文字点选/九宫格（点选复用自建 MobileCLIP-S0 九宫格/图标方向/经典求解器）；v4 使用 `wulu-geetest-bypass` 0.6.1+，兼容层仅保留缺省 `risk_type` 不发送的规范差异处理，`phrase`/`word`/`icon` 公开模型已随镜像内置。
- **管理后台**：React 18 + Vite，提供仪表盘、API Key 管理、打码记录、错误日志和系统设置。
- **自助申请**：可选开放 `/apply`，访客可自助领取 `cgw_` API Key。
- **可观测性**：`/health` 健康检查、失败阶段字段、SQLite 持久化与自动日志清理。
- **开箱即用**：GitHub Actions 自动测试并构建校验镜像，仅在手动确认后推送 GHCR；内置 Docker Compose 与健康检查。

### 入口速览

| 入口 | 地址 | 说明 |
| --- | --- | --- |
| 导航页 | `http://<服务器IP>:8000/` | 展示管理后台、自助申请和接口地址 |
| 管理后台 | `http://<服务器IP>:8000/admin` | 仪表盘、API Key、打码记录、错误日志与系统设置 |
| 健康检查 | `http://<服务器IP>:8000/health` | 返回服务状态、数据库连通性与各求解能力（不加载模型） |
| 自助申请 | `http://<服务器IP>:8000/apply` | 公开申请 API Key（需开启自助申请） |
| 打码接口 | `http://<服务器IP>:8000/solve` | 唯一打码接口地址，兼容 `/solve/` |

## 验证码类型对照表

| 类型名 | 识别结果 / 请求参数 | 版本 | 实现方式 | 准确率 |
| --- | --- | --- | --- | --- |
| 直通 | `captcha_type=success` | V3 | Playwright 检测无验证组件时直接返回校验结果 | - |
| 滑块 | `captcha_type=slide` | V3 | Playwright 浏览器方案 | 高 |
| 文字点选 | `captcha_type=click` / `pic_type=word` | V3 | Playwright + gtlv（YOLO + 特征匹配） | 高 |
| 图标点选 | `captcha_type=click` / `pic_type=icon` | V3 | Playwright + `wulu-geetest-bypass-icon` 方向模型与提示条箭头；失败回退 gtlv 经典点选 | 较高（失败回退 gtlv） |
| 九宫格 | `captcha_type=nine` / `pic_type=nine` | V3 | Playwright 判型 + 自建 MobileCLIP-S0 ONNX 特征匹配 | 较高（受样本影响） |
| 自动判型 | 无需传题型（V3 用 `version=3`；V4 `risk_type` 可省略） | V3 / V4 | V3 由 Playwright 在浏览器内判型；V4 按上游返回的 `captcha_type` 分发到对应求解器 | - |
| 空间点选 | `captcha_type=space` / `pic_type=space` | V3 | 不支持，返回 `error_stage=unsupported` | 不支持 |
| 滑块 | `risk_type=slide` | V4 | `wulu-geetest-bypass`（OpenCV 目标匹配 + 轨迹模拟） | 较高 |
| 连线 | `risk_type=match` | V4 | `wulu-geetest-bypass` 3×3 连线求解 | 较高 |
| 五子棋 | `risk_type=winlinze` | V4 | `wulu-geetest-bypass` | 较高 |
| 文字点选 | `risk_type=word` | V4 | `wulu-geetest-bypass` + 自建候选字不足重试 | 较高（候选字重试） |
| 语序点选 | `risk_type=phrase` | V4 | `wulu-geetest-bypass` + 自建 OCR / 离线词表 / 语序校正 | 较高（OCR / 词表增强） |
| 图标点选 | `risk_type=icon` | V4 | `wulu-geetest-bypass` 方向与相似度回退，公开模型镜像内置 | 较高（方向 / 相似度回退） |
| SVG 九宫格点选 | `risk_type=svg_seed` | V4 | `wulu-geetest-bypass`（`resvg-py`） | 较高 |
| SVG 图标点选 | `risk_type=svg_icon` | V4 | `wulu-geetest-bypass`（`resvg-py`） | 较高 |
| 语音验证 | `risk_type=voice` | V4 | `wulu-geetest-bypass` 离线语音识别 | 较高 |
| 静默验证 | `risk_type=ai` | V4 | `wulu-geetest-bypass` 自动通过，无需点击 | - |
| 画布交互 | `risk_type=canvas` | V4 | `wulu-geetest-bypass` 0.6.1+ 上游求解 | 较高 |
| 九宫格 | `risk_type=nine` | V4 | `wulu-geetest-bypass`，需提供 `WULU_NINE_MODEL_PATH` 或 `HF_TOKEN` | 依赖模型 |
| 涂鸦 | `risk_type=pencil` | V4 | 不支持，返回 `error_stage=unsupported` | 不支持 |
| 空间推理 | `risk_type=space`（V3 为 `pic_type=space`） | V4 | 不支持，返回 `error_stage=unsupported` | 不支持 |

- V3 的 `captcha_type` / `pic_type` 是网关内部识别结果字段，不是 `/solve` 请求参数；V4 的 `risk_type` 才是可选请求参数（可省略，省略时由上游自动判型）。
- V4 `risk_type` 可带签名串（如 `icon|ts|nonce|hmac`），网关会原样透传。
- 准确率为相对参考，实际表现受样本、模型与风控影响。
- `pencil` / `space` 在入口直接返回 `unsupported`。

## 快速开始

```bash
cd captcha-gateway
ADMIN_PASSWORD=你的管理密码 API_KEY=你的密钥 \
  docker compose -f docker-compose.image.yml up -d
```

完整部署方式、Docker 直接运行、手动运行与开发、健康检查和验证码样本调试见 [部署与运行](docs/deployment.md)。

<a id="limits"></a>
## 已知限制

- 真实识别成功率取决于极验风控、出口 IP 质量和验证码题型，不作保证。
- v4 的 `pencil` / `space` 当前不支持，请求会直接返回 `error_stage=unsupported`；`canvas` 已交由上游 `wulu-geetest-bypass` 0.6.1+ 处理。
- v4 `nine` 需要自行提供可用模型：配置 `WULU_NINE_MODEL_PATH`，或提供有权限的 `HF_TOKEN`，否则会在 `load` 阶段返回 `50001`。
- v3 `nine` 九宫格真实触发依赖具体业务入口，且识别准确率仍受样本影响；失败时按 `50001` 处理并重新获取验证码。
- 单机内存有限时请调低 `V3_WORKERS` 和 `V4_MAX_CONCURRENCY`；每个 v3 worker 对应一个独立 Xvfb 与 Chromium 进程，并发越高内存占用越大。

---

如果这个项目对你有帮助，欢迎点个 Star 或在 Issue 中反馈问题。
