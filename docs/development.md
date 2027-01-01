# 开发与测试

> 返回 [README](../README.md)

## 协议与接口自测（Mock 模式，不触网）

```bash
pip install fastapi uvicorn httpx numpy pillow opencv-python-headless gtlv
python test_scripts/smoke_test.py
python test_scripts/test_admin.py
python test_scripts/test_auth_bypass.py
python test_scripts/test_self_service.py
python test_scripts/test_capture.py
python test_scripts/test_v3_direct_pass.py
python test_scripts/test_nine_layout.py
python test_scripts/test_icon_click.py
python test_scripts/test_health_stage.py
python test_scripts/test_runtime.py

# v4 内核参数兼容与 phrase/icon 兜底回归（升级 wulu-geetest-bypass 前必须运行）
pip install "wulu-geetest-bypass>=0.6.1,<0.7.0" "wulu-geetest-bypass-phrase>=0.1.1,<0.2.0" "wulu-geetest-bypass-word>=0.1.1,<0.2.0" "wulu-geetest-bypass-icon>=0.2.1,<0.3.0"
python test_scripts/test_v4_compat.py
python test_scripts/test_v4_solvers.py
```

也可以直接在 GitHub Actions 查看 `smoke-test` 工作流结果；提交代码前建议在 Actions 或本地跑一遍上述脚本。

## 九宫格求解器离线评测

`tests/samples/nine/` 内置 54 张真实 3×3 九宫格验证码样本（138 个正确格子），可在 Actions 手动触发 `eval-nine` 工作流，或本地有模型缓存时运行：

```bash
pip install -r requirements.txt
python test_scripts/eval_nine.py \
  --model clip-vit-base-patch32 --model-dir models/clip-vit-base-patch32
```

当前默认组合（`dot` + 温度 150 + `absolute` 0.003 + 最多 5 格）在原有 38 张样本上精确匹配 29/38、P 0.937、R 0.890、F1 0.913、平均点击 2.50（标注平均 2.63）；最佳替代组合（`dot` + 温度 200 + `absolute` 0.004）为 31/38、F1 0.933；新增 7 张后可在 Actions 重新运行评测获取新指标。脚本还会输出绝对/相对/gap 选格规则校准、逐格相对分数、阈值敏感度和模板对比（`--template-exp`）。样本量较小且包含失败捕获样本，建议有新样本后重新运行校准阈值。

## GitHub Actions

| 工作流 | 触发 | 内容 |
| --- | --- | --- |
| `smoke-test` | push / PR | 构建 React WebUI，运行协议、管理后台、免鉴权、自助申请、v3 样本保存、v3 浏览器适配、九宫格几何、图标方向点选、v4 兼容与 phrase/word/icon 兜底及健康检查/失败阶段测试 |
| `eval-nine` | 手动触发 | 九宫格离线评测 |
| `docker` | push main / PR / 手动触发 | push main 与 PR 仅构建本地镜像并校验，不推送 GHCR；仅在手动触发并勾选 `push_image` 时登录并推送 GHCR |