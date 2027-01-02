# 接口接入

> 返回 [README](../README.md)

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
| `risk_type` | v4 | 有值时原样发送，不做截断；基础题型为 `pencil` / `space`（含签名串）时在入口直接返回 `error_stage=unsupported`，`canvas` 已交由上游处理，其余不做枚举校验；未传时不发送（签名串格式见下方说明） |
| `user_info` | v4 | 有值时在 v4 `load` 请求中原样作为查询参数带上；未传时不发送（`wulu-geetest-bypass` 0.6.1+ 原生支持） |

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
  | `captcha_type` | 实际识别题型：V3 如 `success`、`slide`、`click`、`nine`、`space`；V4 失败响应保持通用 `v4`，打码记录在识别到实际题型或请求传入 `risk_type` 时保存上游实际题型（如 `canvas`、`svg_icon` 等），未探测到时保持 `v4`；超时响应返回已探测的上游题型（未探测到时为 `v4`），与记录一致 |
  | `challenge_expired` | 本次失败是否可能已消耗 challenge，`true` 时客户端必须重新获取验证码 |
  | `solver` | 本次使用的求解器：`playwright`（v3）、`wulu`（v4）、`none`（不支持的题型）或 `mock`（模拟模式） |

  这些字段同时写入打码记录；其中 V4 失败时响应保持通用 `v4` 以兼容既有客户端，打码记录在识别到实际题型或请求传入 `risk_type` 时保存上游实际题型，未探测到题型时保持 `v4`；V4 超时响应返回已探测到的题型（未探测到时为 `v4`），与打码记录一致。可在管理后台「打码记录」中查看。
- 同一来源 IP 在时间窗内连续提交无效 API Key 超过阈值后，接口返回 `429 / 42901` 和 `Retry-After`；被前置限流的请求不再写入错误日志
- 管理后台登录接口连续输错密码超过阈值后返回 `429` 和 `Retry-After`，按 IP 独立计数，登录成功后清空失败计数
- 管理后台与 `/api/public/keys` 等 JSON 接口请求体上限为 64 KB，超限返回 HTTP 413 `{"ok": false, "error": "请求体过大"}`；`/solve` 使用 GET 查询参数，不读取请求体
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

## 本地测真实 v4 识别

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

## 接入上游系统做端到端测试

1. 把服务部署到上游系统能访问的地址（同机 Docker 使用 `http://宿主机IP:8000/solve`）。
2. 上游系统选择「自定义接口」：地址填 `http://<IP>:8000/solve`，API Key 与服务端配置的一致。
3. 触发一次会下发验证码的任务；服务端日志出现 `[request_id] 开始识别 version=3/4` 即说明上游已调到本服务，随后查看识别成功日志和上游任务结果。
4. 上游业务不一定每次下发验证码，未触发时只能验证到前两步。
