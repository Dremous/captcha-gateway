# 测试样本目录

本目录只存放离线测试与评测使用的验证码样本及标注；测试与评测脚本统一放在仓库根目录的 `test_scripts/`。

## 目录结构

```text
tests/
├── README.md
└── samples/
    ├── nine/                  # 54 张 3×3 九宫格样本 + labels.json
    ├── icon/                  # v3 图标点选样本
    ├── word/                  # 3 张 v3 文字点选样本
    ├── v4/                    # v4 真实捕获样本（22 个目录、47 张图片）+ manifest.json
    └── v3_manifest.json       # v3 样本清单（32 条）
```

## 各目录说明

### `samples/nine/`

- 54 张真实 3×3 九宫格验证码图片（含 2026-12-30 新增 7 张、2026-12-31 新增 4 张、2027-01-01 新增 5 张）。
- `labels.json` 记录每张样本的 `file`、`prompt` 与正确格子 `matches`。
- 由 `test_scripts/eval_nine.py` 读取，用于 GitHub Actions 的 `eval-nine` 手动评测。

### `samples/icon/`

共 16 张真实 v3 图标点选样本：

- 3 张单元测试夹具（`0a04c264_click_01.jpg`、`3e08de02_click_01.jpg`、`7ea7e5a0_click_01.jpg`），由 `test_scripts/test_icon_click.py` 固定引用。
- 13 张 2026-12-29 测试服务器捕获样本（10 张成功、3 张失败）。
- 2026-12-29 捕获的样本元信息见 `samples/v3_manifest.json`。

### `samples/word/`

- 3 张 2026-12-29 测试服务器捕获的真实 v3 文字点选成功样本。
- 元信息见 `samples/v3_manifest.json`。

### `samples/v4/`

- 2026-12-29 测试服务器捕获的 22 个 v4 样本目录，共 47 张唯一图片。
- 按识别题型分为 `slide/`（4 个）、`word/`（2 个）、`phrase/`（12 个）、`icon/`（2 个）、`nine/`（2 个）。
- 其中 `phrase/` 包含 2026-12-29 22:23 真实测试新增的 10 个多尝试样本（15 张图片）。
- 每个样本保留原始 `attempt_01/`（或多次尝试的 `attempt_02/`、`attempt_03/`）子目录及图片文件名。
- `manifest.json` 记录题型、请求标识、是否成功、失败原因与阶段、每次尝试的图片列表、SHA256、坐标答案及 phrase 调试信息。
- 未上传 `outcome.json` 中的临时校验凭据字段（如 `captcha_output`、`pass_token`）。

### `samples/v3_manifest.json`

共 32 条记录，`file` 为相对 `tests/samples/` 的路径，主要字段：

| 字段 | 说明 |
| --- | --- |
| `file` | 样本图片相对路径 |
| `pic_type` | 题型：`icon` / `word` / `nine` |
| `ok` | 捕获时识别是否成功 |
| `answer` | 成功时提交的坐标答案字符串 |
| `error` / `error_stage` | 失败原因与失败阶段 |
| `k` / `m` | 识别点击数量 / 实际候选数量 |
| `coords` / `confidences` / `margin` | 求解坐标、置信度与区分度 |
| `capture_time` | 捕获时间（Asia/Shanghai） |
| `sha256` | 图片 SHA256，用于去重校验 |

## 使用方式

```bash
# 图标方向点选单元测试（使用 icon/ 中 3 张固定夹具）
python test_scripts/test_icon_click.py

# 九宫格离线评测（使用 nine/ 中 54 张样本与 labels.json）
python test_scripts/eval_nine.py --model clip-vit-base-patch32
```
