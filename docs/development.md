# 开发与测试

> 返回 [README](../README.md)

## 协议与接口自测（Mock 模式，不触网）

```bash
pip install -r requirements-test.txt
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
python test_scripts/test_v4_compat.py
python test_scripts/test_v4_solvers.py
```

也可以直接在 GitHub Actions 查看 `smoke-test` 工作流结果；提交代码前建议在 Actions 或本地跑一遍上述脚本。

## 九宫格求解器离线评测

`tests/samples/nine/` 内置 54 张真实 3×3 九宫格验证码样本（138 个正确格子），可在 Actions 手动触发 `eval-nine` 工作流，或本地有模型缓存时运行：

```bash
pip install -r requirements.txt
python test_scripts/eval_nine.py \
  --model mobileclip-s0 --model-dir models/mobileclip-s0
```

当前默认组合（MobileCLIP-S0，`direct` + 温度 10 + `absolute` 0.493094 + 最多 5 格）按独立评测仓库 [geetest-v3-grid](https://github.com/Dremous/geetest-v3-grid) 的 49 张真实样本校准：精确匹配 45/49、F1 0.964、TopK 全中 47/49；在 740 张统一数据集上为 620/740、F1 0.935，高于 CLIP ViT-B/32 共识配置的约 539/740、F1 0.868。`clip-vit-base-patch32` 仍保留为评测对照模型。脚本还会输出绝对/相对/gap 选格规则校准、逐格相对分数、阈值敏感度和模板对比（`--template-exp`）；仓库样本更新后可在 Actions 重新运行 `eval-nine` 获取新指标并校准阈值。

## GitHub Actions

| 工作流 | 触发 | 内容 |
| --- | --- | --- |
| `smoke-test` | push / PR | 构建 React WebUI，运行协议、管理后台、免鉴权、自助申请、v3 样本保存、v3 浏览器适配、九宫格几何、图标方向点选、v4 兼容与 phrase/word/icon 兜底及健康检查/失败阶段测试 |
| `eval-nine` | 手动触发 | 九宫格离线评测 |
| `docker` | push main / PR / 手动触发 | push main 与 PR 仅构建本地镜像并校验，不推送 GHCR；仅在手动触发并勾选 `push_image` 时登录并推送 GHCR |