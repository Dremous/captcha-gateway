"""WebUI 运行配置：配置项定义、校验、SQLite 覆盖与环境变量回退。

优先级：WebUI 覆盖 > 环境变量 > 默认值。
保存到 SQLite settings 表（键名带 runtime: 前缀），随 /app/data 数据卷持久化。
"""
from __future__ import annotations

import logging
import math
import os
import sys
import threading
from typing import Any, Callable

import storage

log = logging.getLogger("captcha-server.runtime_settings")

PREFIX = "runtime:"
# 串行化管理后台并发保存/重置配置，保证 SQLite、环境变量与监听器生效顺序一致。
_UPDATE_LOCK = threading.RLock()

GROUPS = [
    {
        "id": "concurrency",
        "title": "并发与超时",
        "description": "浏览器 worker 数、v4 并发、排队等待与单次识别超时。",
    },
    {
        "id": "limits",
        "title": "调用限流",
        "description": "按来源 IP 的请求限流、失败认证限制与 Retry-After。",
    },
    {
        "id": "self_service",
        "title": "自助申请",
        "description": "公开申请页 /apply 与自助 Key 限额。",
    },
    {
        "id": "playwright",
        "title": "Playwright 浏览器",
        "description": "v3 浏览器鼠标后端、无头模式、脚本地址与浏览器路径。",
    },
    {
        "id": "nine",
        "title": "九宫格求解器",
        "description": "本地 MobileCLIP-S0 ONNX 九宫格求解的开关、打分参数与推理线程。",
    },
    {
        "id": "logging",
        "title": "日志与样本",
        "description": "打码记录清理策略与 v3/v4 调试样本目录。",
    },
]


def _field(
    key: str,
    group: str,
    label: str,
    type_: str,
    default: Any,
    description: str,
    *,
    env_keys: tuple[str, ...] | None = None,
    requires_restart: bool = False,
    min_value: float | None = None,
    max_value: float | None = None,
    strict_min: bool = False,
    strict_max: bool = False,
    options: list[str] | None = None,
    max_length: int | None = None,
    empty_override: bool = False,
    unit: str = "",
    step: str | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "group": group,
        "label": label,
        "type": type_,
        "default": default,
        "description": description,
        "env_keys": env_keys or (key,),
        "env_key": (env_keys or (key,))[0],
        "requires_restart": requires_restart,
        "min": min_value,
        "max": max_value,
        "strict_min": strict_min,
        "strict_max": strict_max,
        "options": options,
        "max_length": max_length,
        "empty_override": empty_override,
        "unit": unit,
        "step": step,
    }


FIELDS: list[dict[str, Any]] = [
    # 并发与超时
    _field(
        "V3_WORKERS", "concurrency", "v3 浏览器 worker 数", "int", 1,
        "v3 浏览器并发数（1–4）；每个 worker 独占线程、Xvfb 与 Chromium。",
        requires_restart=True, min_value=1, max_value=4, unit="个",
    ),
    _field(
        "V4_MAX_CONCURRENCY", "concurrency", "v4 并发上限", "int", 2,
        "v4 识别并发数；未设置时兼容读取旧环境变量 MAX_CONCURRENCY。",
        env_keys=("V4_MAX_CONCURRENCY", "MAX_CONCURRENCY"),
        requires_restart=True, min_value=1, max_value=16, unit="个",
    ),
    _field(
        "QUEUE_TIMEOUT", "concurrency", "排队等待时间", "float", 10.0,
        "对应版本配额满时排队秒数（0–120）；0 表示不排队，直接返回 50301。",
        min_value=0.0, max_value=120.0, unit="秒", step="0.1",
    ),
    _field(
        "SOLVE_TIMEOUT", "concurrency", "单次识别总预算", "float", 100.0,
        "单次识别总超时秒数，须大于 0 且小于客户端 120 秒超时。",
        min_value=0.0, max_value=120.0, strict_min=True, strict_max=True, unit="秒", step="0.1",
    ),
    _field(
        "PLAYWRIGHT_TIMEOUT", "concurrency", "Playwright 求解预算", "float", 30.0,
        "Playwright 单次浏览器求解总预算秒数（大于 0 且小于 120），各步骤共享该预算。",
        min_value=0.0, max_value=120.0, strict_min=True, strict_max=True, unit="秒", step="0.1",
    ),
    # 调用限流
    _field(
        "RATE_LIMIT_RPM", "limits", "每 IP 每分钟请求上限", "int", 0,
        "按来源 IP 限制每分钟 /solve 请求次数（0–100000）；0 表示关闭。",
        min_value=0, max_value=100000, unit="次/分钟",
    ),
    _field(
        "RETRY_AFTER", "limits", "Retry-After", "int", 5,
        "42901 / 50301 / 50302 响应的 Retry-After 秒数（0–3600）。",
        min_value=0, max_value=3600, unit="秒",
    ),
    _field(
        "AUTH_FAIL_MAX", "limits", "无效 Key 次数上限", "int", 60,
        "同一来源 IP 在时间窗内允许的无效 API Key 次数（0–10000）；0 表示关闭。",
        min_value=0, max_value=10000, unit="次",
    ),
    _field(
        "AUTH_FAIL_WINDOW", "limits", "无效 Key 统计窗口", "int", 60,
        "无效 API Key 限流统计窗口秒数（1–86400），修改后清空对应限流计数。",
        min_value=1, max_value=86400, unit="秒",
    ),
    _field(
        "INVALID_PARAM_MAX", "limits", "非法参数次数上限", "int", 60,
        "同一来源 IP 在时间窗内允许的已鉴权非法参数次数（0–10000）；0 表示关闭。",
        min_value=0, max_value=10000, unit="次",
    ),
    _field(
        "INVALID_PARAM_WINDOW", "limits", "非法参数统计窗口", "int", 60,
        "已鉴权非法参数限流统计窗口秒数（1–86400），修改后清空对应限流计数。",
        min_value=1, max_value=86400, unit="秒",
    ),
    # 自助申请
    _field(
        "SELF_SERVICE_ENABLED", "self_service", "开放自助申请", "bool", False,
        "开启公开申请页 /apply 与 POST /api/public/keys。",
    ),
    _field(
        "SELF_SERVICE_IP_DAILY_LIMIT", "self_service", "单 IP 每日申请上限", "int", 1,
        "每个来源 IP 每 24 小时最多自助申请的 API Key 数量（1–1000）。",
        min_value=1, max_value=1000, unit="个",
    ),
    # Playwright
    _field(
        "PLAYWRIGHT_MOUSE_BACKEND", "playwright", "鼠标输入后端", "enum", "auto",
        "auto 在镜像内自动启用 Xvfb + xdotool；xdotool 强制系统级鼠标；cdp 使用 Playwright 合成鼠标。",
        options=["auto", "xdotool", "cdp"],
    ),
    _field(
        "PLAYWRIGHT_HEADLESS", "playwright", "无头模式", "bool", True,
        "cdp 模式下是否无头运行；系统级 xdotool 模式会在 Xvfb 中有头运行并忽略该值。",
    ),
    _field(
        "PLAYWRIGHT_LOADER_JS", "playwright", "加载器 JS 地址", "str",
        "https://static.geetest.com/static/js/gt.0.4.9.js",
        "浏览器求解加载的极验加载器 JS 地址；留空回退默认地址。",
        max_length=500,
    ),
    _field(
        "PLAYWRIGHT_CORE_JS", "playwright", "核心 JS 地址", "str",
        "https://static.geetest.com/static/js/geetest.6.0.9.js",
        "浏览器求解加载的极验核心 JS 地址；留空回退默认地址。",
        max_length=500,
    ),
    _field(
        "PLAYWRIGHT_API_SERVER", "playwright", "API Server", "str", "apiv6.geetest.com",
        "浏览器初始化极验组件时使用的 api_server；不同站点/版本可能不同。",
        max_length=255,
    ),
    _field(
        "PLAYWRIGHT_CHROMIUM_PATH", "playwright", "Chromium 可执行文件路径", "str", "",
        "自定义 Chromium/Chrome 可执行文件路径；留空自动探测。",
        requires_restart=True, max_length=500, empty_override=True,
    ),
    # 九宫格
    _field(
        "NINE_SOLVER_ENABLED", "nine", "启用九宫格求解器", "bool", True,
        "关闭后 v3 点选不使用本地九宫格识别，直接交给经典点选求解器。",
    ),
    _field(
        "NINE_SCORE_METHOD", "nine", "打分方式", "enum", "direct",
        "direct 为图像向量直接相似度（MobileCLIP-S0 推荐），dot 为标签分布点积，hist 为直方图交集。",
        options=["direct", "dot", "hist"],
    ),
    _field(
        "NINE_SCORE_TEMPERATURE", "nine", "softmax 温度", "float", 10.0,
        "标签分布 softmax 温度；direct 打分不依赖该值，默认 10，最大 10000。",
        min_value=0.0, max_value=10000.0, strict_min=True, step="0.1",
    ),
    _field(
        "NINE_SCORE_THRESHOLD_MODE", "nine", "阈值模式", "enum", "absolute",
        "absolute 为绝对分数，relative_max 为最高分相对比例。",
        options=["absolute", "relative_max"],
    ),
    _field(
        "NINE_SCORE_THRESHOLD", "nine", "选格阈值", "float", 0.493094,
        "absolute 下为绝对分数，relative_max 下为最高分比例（0–1）；MobileCLIP-S0 direct 默认 0.493094。",
        min_value=0.0, max_value=1.0, step="0.000001",
    ),
    _field(
        "NINE_MAX_MATCHES", "nine", "最多点击格数", "int", 5,
        "单张九宫格最多点击格数，兼容最多 5 个正确答案。",
        min_value=1, max_value=9, unit="个",
    ),
    _field(
        "NINE_ORT_THREADS", "nine", "ONNX 推理线程数", "int", 2,
        "ONNX Runtime 推理线程数。",
        min_value=1, max_value=256, unit="线程",
    ),
    # 日志与样本
    _field(
        "LOG_RETENTION_DAYS", "logging", "打码记录保留天数", "int", 30,
        "打码记录保留天数（0–36500）；0 表示不按时间清理。",
        min_value=0, max_value=36500, unit="天",
    ),
    _field(
        "LOG_MAX_ROWS", "logging", "打码记录最大条数", "int", 20000,
        "打码记录最大保留条数（0–1000000）；0 表示不限制。",
        min_value=0, max_value=1000000, unit="条",
    ),
    _field(
        "CAPTURE_DIR", "logging", "v3 样本保存目录", "str", "",
        "设置后 v3 请求保存样本；留空关闭。目录需可写并已挂载到容器内。",
        max_length=500, empty_override=True,
    ),
    _field(
        "V4_CAPTURE_DIR", "logging", "v4 样本保存目录", "str", "",
        "设置后所有进入识别流程的 v4 请求（成功与失败）都会保存题图、每次尝试与结果；留空关闭。目录需可写并已挂载到容器内。",
        max_length=500, empty_override=True,
    ),
]

FIELD_MAP: dict[str, dict[str, Any]] = {item["key"]: item for item in FIELDS}
# 启动时记录环境变量原始值，清除 WebUI 覆盖或重启时用于回退。
_BASE_ENV: dict[str, str | None] = {}
for _spec in FIELDS:
    for _env_key in _spec["env_keys"]:
        if _env_key not in _BASE_ENV:
            _BASE_ENV[_env_key] = os.environ.get(_env_key)

_CACHE_LOCK = threading.Lock()
_OVERRIDE_CACHE: dict[str, str] | None = None
_LISTENERS: list[Callable[[set[str]], None]] = []
_LISTENERS_LOCK = threading.Lock()


def _keys_for_storage() -> list[str]:
    return [PREFIX + item["key"] for item in FIELDS]


def _load_overrides() -> dict[str, str]:
    """从 SQLite 读取 WebUI 覆盖值（带进程内缓存）。"""
    global _OVERRIDE_CACHE
    cached = _OVERRIDE_CACHE
    if cached is not None:
        return cached
    with _CACHE_LOCK:
        if _OVERRIDE_CACHE is not None:
            return _OVERRIDE_CACHE
        raw = storage.get_settings(_keys_for_storage())
        overrides: dict[str, str] = {}
        for key, value in raw.items():
            if key.startswith(PREFIX):
                short = key[len(PREFIX):]
                if short in FIELD_MAP:
                    overrides[short] = value
        _OVERRIDE_CACHE = overrides
        return overrides


def invalidate_cache() -> None:
    global _OVERRIDE_CACHE
    with _CACHE_LOCK:
        _OVERRIDE_CACHE = None


def _parse_value(spec: dict[str, Any], raw: Any, *, from_env: bool = False) -> Any:
    """按字段定义校验并转换值；非法时抛出 ValueError。"""
    key = spec["key"]
    type_ = spec["type"]
    if type_ == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            lowered = raw.strip().lower()
            if lowered in ("1", "true", "yes", "on"):
                return True
            if lowered in ("0", "false", "no", "off"):
                return False
        raise ValueError(f"{key} 必须是布尔值")
    if type_ == "int":
        if isinstance(raw, bool):
            raise ValueError(f"{key} 必须是整数")
        try:
            value = raw if isinstance(raw, int) else int(str(raw).strip())
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{key} 必须是整数") from None
        if spec.get("min") is not None:
            if spec.get("strict_min") and value <= spec["min"]:
                raise ValueError(f"{key} 必须 > {spec['min']:g}")
            if not spec.get("strict_min") and value < spec["min"]:
                raise ValueError(f"{key} 必须 >= {spec['min']:g}")
        if spec.get("max") is not None:
            if spec.get("strict_max") and value >= spec["max"]:
                raise ValueError(f"{key} 必须 < {spec['max']:g}")
            if not spec.get("strict_max") and value > spec["max"]:
                raise ValueError(f"{key} 必须 <= {spec['max']:g}")
        return value
    if type_ == "float":
        if isinstance(raw, bool):
            raise ValueError(f"{key} 必须是数字")
        try:
            value = float(raw if isinstance(raw, (int, float)) else str(raw).strip())
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{key} 必须是数字") from None
        if not math.isfinite(value):
            raise ValueError(f"{key} 必须是有限数字")
        if spec.get("min") is not None:
            if spec.get("strict_min") and value <= spec["min"]:
                raise ValueError(f"{key} 必须 > {spec['min']:g}")
            if not spec.get("strict_min") and value < spec["min"]:
                raise ValueError(f"{key} 必须 >= {spec['min']:g}")
        if spec.get("max") is not None:
            if spec.get("strict_max") and value >= spec["max"]:
                raise ValueError(f"{key} 必须 < {spec['max']:g}")
            if not spec.get("strict_max") and value > spec["max"]:
                raise ValueError(f"{key} 必须 <= {spec['max']:g}")
        return value
    if isinstance(raw, (dict, list)) or raw is None:
        raise ValueError(f"{key} 必须是字符串")
    value = str(raw).strip()
    if type_ == "enum":
        options = spec.get("options") or []
        if value not in options:
            raise ValueError(f"{key} 必须是以下之一: {', '.join(options)}")
        return value
    # str
    if len(value) > int(spec.get("max_length") or 500):
        raise ValueError(f"{key} 不能超过 {spec.get('max_length') or 500} 个字符")
    if not value and not spec.get("empty_override"):
        if from_env:
            return spec["default"]
        return None  # 空值表示清除覆盖
    return value


def _serialize(spec: dict[str, Any], value: Any) -> str:
    if spec["type"] == "bool":
        return "1" if value else "0"
    if spec["type"] == "float":
        return str(float(value))
    if spec["type"] == "int":
        return str(int(value))
    return str(value)


def _env_raw(spec: dict[str, Any]) -> tuple[str | None, str | None]:
    for env_key in spec["env_keys"]:
        raw = os.environ.get(env_key)
        if raw is not None and raw.strip() != "":
            return env_key, raw
    return None, None


def _effective(spec: dict[str, Any], overrides: dict[str, str] | None = None) -> tuple[Any, str]:
    """返回 (当前生效值, 来源 webui|env|default)。"""
    overrides = _load_overrides() if overrides is None else overrides
    key = spec["key"]
    if key in overrides:
        try:
            return _parse_value(spec, overrides[key]), "webui"
        except ValueError:
            log.warning("忽略非法 WebUI 运行配置 %s=%r", key, overrides[key])
    _, raw = _env_raw(spec)
    if raw is not None:
        try:
            return _parse_value(spec, raw, from_env=True), "env"
        except ValueError:
            log.warning("忽略非法环境变量配置 %s=%r，使用默认值", spec["env_key"], raw)
    return spec["default"], "default"


def get_value(key: str) -> Any:
    spec = FIELD_MAP.get(key)
    if spec is None:
        raise KeyError(key)
    return _effective(spec)[0]


def get_int(key: str) -> int:
    return int(get_value(key))


def get_float(key: str) -> float:
    return float(get_value(key))


def get_bool(key: str) -> bool:
    return bool(get_value(key))


def get_str(key: str) -> str:
    return str(get_value(key))


def _public_item(spec: dict[str, Any], overrides: dict[str, str]) -> dict[str, Any]:
    value, source = _effective(spec, overrides)
    return {
        "key": spec["key"],
        "group": spec["group"],
        "label": spec["label"],
        "type": spec["type"],
        "value": value,
        "default": spec["default"],
        "source": source,
        "has_override": source == "webui",
        "env_key": spec["env_key"],
        "requires_restart": bool(spec["requires_restart"]),
        "min": spec["min"],
        "max": spec["max"],
        "strict_min": bool(spec["strict_min"]),
        "strict_max": bool(spec["strict_max"]),
        "options": spec["options"],
        "max_length": spec["max_length"],
        "unit": spec["unit"],
        "step": spec["step"],
        "description": spec["description"],
    }


def get_public_payload() -> dict[str, Any]:
    overrides = _load_overrides()
    return {
        "groups": GROUPS,
        "items": [_public_item(spec, overrides) for spec in FIELDS],
    }


def register_listener(callback: Callable[[set[str]], None]) -> None:
    with _LISTENERS_LOCK:
        if callback not in _LISTENERS:
            _LISTENERS.append(callback)


def _notify(changed: set[str]) -> None:
    with _LISTENERS_LOCK:
        listeners = list(_LISTENERS)
    for callback in listeners:
        try:
            callback(set(changed))
        except Exception:
            log.exception("运行配置变更回调失败")


def _restore_env_for(key: str) -> None:
    spec = FIELD_MAP[key]
    primary = spec["env_key"]
    base = _BASE_ENV.get(primary)
    if base is None:
        os.environ.pop(primary, None)
    else:
        os.environ[primary] = base


def _apply_env_for_override(key: str, value: Any) -> None:
    spec = FIELD_MAP[key]
    os.environ[spec["env_key"]] = _serialize(spec, value)


def apply_startup_overrides() -> None:
    """进程启动时把 SQLite 中的 WebUI 覆盖值同步到环境变量。

    必须在 config/blocking/public 等模块导入前调用，重启后启动期配置才能生效。
    """
    overrides = _load_overrides()
    for key, raw in overrides.items():
        spec = FIELD_MAP.get(key)
        if spec is None:
            continue
        try:
            value = _parse_value(spec, raw)
        except (ValueError, OverflowError, TypeError):
            log.warning("忽略非法 WebUI 启动配置 %s=%r", key, raw)
            continue
        if value is None:
            continue
        os.environ[spec["env_key"]] = _serialize(spec, value)


def update_settings(values: dict[str, Any]) -> dict[str, Any]:
    """校验并原子保存一组配置；返回更新后的公开载荷与变更信息。"""
    with _UPDATE_LOCK:
        if not isinstance(values, dict) or not values:
            raise ValueError("没有可更新的配置")
        unknown = [key for key in values if key not in FIELD_MAP]
        if unknown:
            raise ValueError(f"不支持的配置项: {', '.join(sorted(unknown))}")
        overrides = dict(_load_overrides())
        upserts: dict[str, str] = {}
        deletes: list[str] = []
        changed: set[str] = set()
        restart_required: list[str] = []
        for key, raw in values.items():
            spec = FIELD_MAP[key]
            if raw is None:
                overrides.pop(key, None)
                deletes.append(PREFIX + key)
                changed.add(key)
                if spec["requires_restart"]:
                    restart_required.append(key)
                continue
            try:
                parsed = _parse_value(spec, raw)
            except ValueError as exc:
                raise ValueError(f"{key}: {exc}") from None
            if parsed is None:
                overrides.pop(key, None)
                deletes.append(PREFIX + key)
            else:
                serialized = _serialize(spec, parsed)
                if overrides.get(key) != serialized:
                    upserts[PREFIX + key] = serialized
                overrides[key] = serialized
            changed.add(key)
            if spec["requires_restart"]:
                restart_required.append(key)
        if upserts or deletes:
            storage.replace_settings(upserts, deletes)
            invalidate_cache()
            # 立即应用热配置环境值；重启项只在重启后由 apply_startup_overrides 应用
            for key in changed:
                spec = FIELD_MAP[key]
                if spec["requires_restart"]:
                    continue
                if key in overrides:
                    _apply_env_for_override(key, _parse_value(spec, overrides[key]))
                else:
                    _restore_env_for(key)
            _notify(changed)
        payload = get_public_payload()
        payload.update(
            {
                "changed": sorted(changed),
                "restart_required": sorted(set(restart_required)),
            }
        )
        return payload


def reset_setting(key: str) -> dict[str, Any]:
    if key not in FIELD_MAP:
        raise ValueError(f"不支持的配置项: {key}")
    return update_settings({key: None})


def restart_environment() -> dict[str, str]:
    """返回用于 exec 重启的干净环境：恢复容器原始环境变量，新进程再读取 SQLite 覆盖。"""
    env = dict(os.environ)
    for spec in FIELDS:
        for env_key in spec["env_keys"]:
            base = _BASE_ENV.get(env_key)
            if base is None:
                env.pop(env_key, None)
            else:
                env[env_key] = base
    return env
