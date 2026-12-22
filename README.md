# miyoqian-captcha-server

按 [MiyoQian《自定义打码接口规范》](https://github.com/Marchen-orz/MiyoQian/blob/master/miyouqian/webui/custom-captcha-api.md) 实现的开源打码适配服务。同一地址同时支持极验三代（v3）与四代（v4），可直接填入米游签 Web 控制台「验证码识别 → 自定义接口」。

识别内核均为开源项目：

| 版本 | 内核 | 说明 |
| --- | --- | --- |
| v3 | [gtlv](https://pypi.org/project/gtlv/) | 点选 + 滑动本地求解，模型内嵌，无需训练；`solve()` 内置换图重试 |
| v4 | [wulu-geetest-bypass](https://github.com/wulu007/geetest-bypass) | 纯 Python，slide / icon / word / phrase / match / winlinze / voice 等 10 类求解器 |

> 仅供学习交流。请遵守米哈游 / 米游社相关用户协议及极验服务条款，勿用于商业用途。

## 部署

### Docker（推荐）

```bash
cd miyoqian-captcha-server
API_KEY=你的密钥 docker compose up -d --build
```

首次构建需下载识别依赖（onnxruntime、opencv 等），镜像较大属正常现象。识别模型在首次使用时自动下载（v4 内核模型托管在 HuggingFace，国内可设置 `HF_ENDPOINT=https://hf-mirror.com`）。

也可以直接使用 GitHub Actions 推送到 GHCR 的镜像（`main` 更新自动构建，标签 `latest` / `main` / `sha-<短提交>`）：

```bash
docker run -d --name miyoqian-captcha-server --restart unless-stopped \
  -p 8000:8000 -e API_KEY=你的密钥 \
  ghcr.io/dremous/miyoqian-captcha-server:latest
```

### 手动

```bash
python3 -m venv .venv && source .venv/bin/activate   # 需 Python 3.11+
pip install -r requirements.txt
API_KEY=你的密钥 uvicorn main:app --host 0.0.0.0 --port 8000
```

## 米游签配置

Web 控制台勾选「自定义接口」，接口地址填 `http://<服务器IP>:8000/`（路径不限，任意子路径也受理），API Key 与服务端 `API_KEY` 一致。等价 YAML：

```yaml
captcha:
  max_retries: 3
  channels:
    - provider: custom
      enable: true
      url: "http://<服务器IP>:8000/"
      api_key: "你的密钥"
      timeout: 120
```

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `API_KEY` | 空 | 设置后校验请求头 `X-API-Key`，不匹配返回 `40101`；留空不校验 |
| `MAX_CONCURRENCY` | `2` | 同时识别的最大请求数 |
| `QUEUE_TIMEOUT` | `10` | 并发满时的排队秒数，超时返回 `50302`；`0` 表示不排队、直接返回 `50301` |
| `SOLVE_TIMEOUT` | `100` | 单次识别总预算（秒），须小于客户端 120 秒超时 |
| `RETRY_AFTER` | `5` | `42901/50301/50302` 响应的 `Retry-After` 头（秒） |
| `RATE_LIMIT_RPM` | `0` | 每来源 IP 每分钟请求上限，超出返回 `42901`；`0` 关闭 |
| `MOCK_MODE` | `0` | `1` = 不加载内核、返回模拟结果，仅用于协议自测 |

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

## 自测

不依赖识别内核、不发起外部请求，验证协议信封 / 鉴权 / 错误码 / 排队行为：

```bash
pip install fastapi uvicorn httpx
python smoke_test.py
```

v4 内核兼容层回归测试（验证 `risk_type` / `user_info` 的 `load` / `verify` 查询参数，不发网络请求）：

```bash
pip install wulu-geetest-bypass
python test_v4_compat.py
```

## 已知限制

- 真实识别成功率取决于极验风控、出口 IP 质量与验证码类型，不作保证；v4 的 `pencil/space` 等类型内核暂不支持，会返回 `50001`
- v3 内核 gtlv 面向标准 gt 站点流程；米游社若下发特殊变体可能失败，失败会如实返回非 0 码
- 单机内存有限时请调低 `MAX_CONCURRENCY`
