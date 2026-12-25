# miyoqian-captcha-server

按 [MiyoQian《自定义打码接口规范》](https://github.com/Marchen-orz/MiyoQian/blob/master/miyouqian/webui/custom-captcha-api.md) 实现的开源打码适配服务。同一地址同时支持极验三代（v3）与四代（v4），可直接填入米游签 Web 控制台「验证码识别 → 自定义接口」。

识别内核均为开源项目：

| 版本 | 内核 | 说明 |
| --- | --- | --- |
| v3 | [gtlv](https://pypi.org/project/gtlv/) + 自建九宫格求解器 + `gt_nine.py` 协议适配 | 经典点选/滑动走 gtlv；米游社 3×3 实景图片九宫格（`pic_type=nine`）由 CLIP 标签分布匹配求解，按 1 基 `col_row` 编码答案并携带 `pic` 校验，非九宫格自动回退 gtlv |
| v4 | [wulu-geetest-bypass](https://github.com/wulu007/geetest-bypass) | 纯 Python，slide / icon / word / phrase / match / winlinze / voice 等 10 类求解器 |

> 仅供学习交流。请遵守米哈游 / 米游社相关用户协议及极验服务条款，勿用于商业用途。

## 部署

### Docker（推荐）

```bash
cd miyoqian-captcha-server
API_KEY=你的密钥 docker compose up -d --build
```

首次构建需下载识别依赖（onnxruntime、opencv 等）以及九宫格用的 CLIP 量化 ONNX 模型（约 154MB，固定 HuggingFace 提交与 sha256 校验，构建时同时预计算 1921 个物体标签的文本向量），镜像较大属正常现象。v4 内核模型在首次使用时自动下载（托管在 HuggingFace，国内可设置 `HF_ENDPOINT=https://hf-mirror.com`）；九宫格模型已打包进镜像，运行时无需联网。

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
# 可选但推荐：提前下载九宫格 CLIP 模型并预计算文本向量；不执行会回退 gtlv 经典点选
python grid_solver.py --prepare --model clip-vit-base-patch32 --model-dir models/clip-vit-base-patch32
GRID_MODEL_DIR=$PWD/models/clip-vit-base-patch32 API_KEY=你的密钥 uvicorn main:app --host 0.0.0.0 --port 8000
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
| `TLS_CA_CERT` | 未设时回退 `SSL_CERT_FILE` | 自定义 CA PEM 文件路径，用于 HTTPS 被代理拦截等 wreq 内置根证书不信任的环境 |
| `CAPTURE_DIR` | 空 | 临时调试用：设置后在容器内该目录保存 v3 请求的原始下载图、送入点选模型的图片和每次求解结果/错误；留空关闭 |
| `GRID_SOLVER_ENABLED` | `1` | `0` 关闭九宫格求解器，v3 全部走 gtlv 经典点选 |
| `GRID_MODEL_NAME` | `clip-vit-base-patch32` | 九宫格 CLIP 模型规格名（当前仅内置该规格） |
| `GRID_MODEL_DIR` | `/app/models/<模型名>` | 九宫格 ONNX 模型与文本向量缓存目录；模型缺失时自动回退 gtlv |
| `GRID_SCORE_METHOD` | `dot` | 打分方式：`dot`（标签分布点积，默认/推荐）、`hist`（直方图交集）、`direct`（图像向量直接相似度） |
| `GRID_SCORE_TEMPERATURE` | `100` | softmax 温度；`dot` 推荐 100（9 张真实样本正例相对分 ≥0.3，干扰项 ≤0.1 量级） |
| `GRID_SCORE_THRESHOLD_MODE` | `relative_max` | 选格阈值模式：`relative_max`（按当前图最高分的相对比例，默认/推荐）或 `absolute` |
| `GRID_SCORE_THRESHOLD` | `0.25` | 阈值；`relative_max` 下为最高分比例（如 0.25 表示 ≥ 最高分×0.25），`absolute` 下为绝对分数 |
| `GRID_MAX_MATCHES` | `5` | 单张九宫格最多点击格数；阈值筛不出时至少点最高分 1 格 |

### 临时保存 v3 验证码样本

排查真实 v3 点选识别失败时，可挂载一个目录并设置 `CAPTURE_DIR`：

```bash
docker run -d --name miyoqian-captcha-server --restart unless-stopped \
  --network miyoqian-net -p 8000:8000 \
  -e API_KEY=你的密钥 -e CAPTURE_DIR=/captures \
  -v /root/captcha-samples:/captures \
  ghcr.io/dremous/miyoqian-captcha-server:latest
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

验证协议信封 / 鉴权 / 错误码 / 排队行为：

```bash
pip install fastapi uvicorn httpx
python smoke_test.py
```

v4 内核兼容层回归测试（验证 `risk_type` / `user_info` 查询参数与 `resolve()` 返回字段提取，不发网络请求）：

```bash
pip install wulu-geetest-bypass
python test_v4_compat.py
```

### 2. 本地起服务测真实 v4 识别

```bash
docker run -d --name captcha-test -p 8000:8000 -e API_KEY=test \
  ghcr.io/dremous/miyoqian-captcha-server:latest
```

用极验官方 v4 演示（<https://gt4.geetest.com/demov4/slide-float-en.html>）的 `captcha_id` 做一次真实滑动识别：

```bash
curl -H "X-API-Key: test" \
  "http://127.0.0.1:8000/?version=4&captcha_id=54088bb07d2df3c46b79f80300b0abbe&risk_type=slide"
```

期望返回 `"code":0` 且 `data` 内含 `lot_number / captcha_output / pass_token / gen_time` 等五字段（通常 1–5 秒）。演示 `captcha_id` 若失效，从演示页 F12 的 `/load` 请求里重新取。顺带可验证错误路径：去掉或改错 `X-API-Key` 应得 `40101`，把 `version` 改成 `9` 应得 `40002`。

> 只做联调时可加 `-e MOCK_MODE=1`：服务返回模拟成功结果，用来确认米游签是否按规范调通并解析响应；模拟值过不了米游社的真实验证，不能替代真实识别。

### 3. 接入米游签做端到端测试

1. 把服务部署到米游签能访问的地址（同机 Docker 直接用 `http://宿主机IP:8000/`）
2. 米游签 Web 控制台勾选「自定义接口」：地址填 `http://<IP>:8000/`，API Key 与服务端 `API_KEY` 一致
3. 触发一次会出验证码的任务（游戏签到、米游币任务等返回 `1034` 时）；服务端日志出现 `[request_id] 开始识别 version=3/4` 即说明米游签已按规范调到本服务，随后看识别成功日志及米游签任务结果
4. 米游社不一定每次下发验证码；没触发时只能验证到前两步

### 4. 九宫格求解器离线评测

`tests/grid_samples/` 内置 9 张真实米游社 v3 九宫格样本（23 个正确格子），可在 GitHub Actions 手动触发 `eval-grid` 工作流，或本地有模型缓存时运行：

```bash
pip install -r requirements.txt
python eval_grid.py --model clip-vit-base-patch32 --model-dir models/clip-vit-base-patch32
```

预期默认组合（`dot` + 温度 100 + `relative_max` 0.25）在这批样本上 9/9 精确匹配；脚本还会输出逐格相对分数、阈值敏感度和模板对比（`--template-exp`）。注意样本量较小，真实结果仍以米游社端到端验证为准。

### 5. 看 GitHub Actions

仓库的 `smoke-test`、`eval-grid` 与 `docker` 工作流在每次推送时自动跑协议测试、九宫格评测、镜像构建推送和容器启动检查，可在 Actions 页面直接查看结果。

## 已知限制

- 真实识别成功率取决于极验风控、出口 IP 质量与验证码类型，不作保证；v4 的 `pencil/space` 等类型内核暂不支持，会返回 `50001`
- v3 的 nine 九宫格已适配 `pic_type=nine` 的 1 基 `col_row` 答案格式与 `pic` 字段；icon/icon1/文字点选仍沿用 gtlv 的 `x_y` 编码。验证失败会如实返回非 0 码
- 单机内存有限时请调低 `MAX_CONCURRENCY`
