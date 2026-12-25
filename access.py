"""调用方免鉴权访问控制：本机开关与 IP 子网白名单，配置保存在 SQLite settings 表。"""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any

import storage

LOCALHOST_KEY = "localhost_bypass"
CIDRS_KEY = "ip_bypass_cidrs"
MAX_CIDRS = 100


def normalize_cidrs(value: Any) -> list[str]:
    """把字符串或字符串数组规范化为去重后的 CIDR 列表；非法项抛出 ValueError。"""
    if value is None:
        tokens: list[str] = []
    elif isinstance(value, str):
        tokens = [item for item in re.split(r"[,\s]+", value.strip()) if item]
    elif isinstance(value, (list, tuple)):
        tokens = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("ip_bypass_cidrs 只能包含字符串")
            tokens.extend(part for part in re.split(r"[,\s]+", item.strip()) if part)
    else:
        raise ValueError("ip_bypass_cidrs 必须是 CIDR 字符串或字符串数组")

    networks: list[str] = []
    seen: set[str] = set()
    invalid: list[str] = []
    for token in tokens:
        try:
            network = ipaddress.ip_network(token, strict=False)
        except ValueError:
            invalid.append(token)
            continue
        text = str(network)
        if text not in seen:
            seen.add(text)
            networks.append(text)
    if invalid:
        raise ValueError("无效的 CIDR 或 IP：" + ", ".join(invalid[:5]))
    if len(networks) > MAX_CIDRS:
        raise ValueError(f"白名单最多允许 {MAX_CIDRS} 条")
    return networks


def _parse_networks(cidrs: list[str]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks = []
    for text in cidrs:
        try:
            networks.append(ipaddress.ip_network(text, strict=False))
        except ValueError:
            continue
    return networks


def get_settings() -> dict[str, Any]:
    raw = storage.get_settings((LOCALHOST_KEY, CIDRS_KEY))
    localhost_raw = str(raw.get(LOCALHOST_KEY, "true")).strip().lower()
    localhost_bypass = localhost_raw in ("1", "true", "yes", "on")
    try:
        cidrs = normalize_cidrs(json.loads(raw.get(CIDRS_KEY, "[]")))
    except Exception:
        cidrs = []
    return {"localhost_bypass": localhost_bypass, "ip_bypass_cidrs": cidrs}


def update_settings(
    *,
    localhost_bypass: bool | None = None,
    ip_bypass_cidrs: Any = None,
) -> dict[str, Any]:
    """校验并一次性写入设置；校验失败时不写入任何字段。"""
    updates: dict[str, str] = {}
    if localhost_bypass is not None:
        if not isinstance(localhost_bypass, bool):
            raise ValueError("localhost_bypass 必须是布尔值")
        updates[LOCALHOST_KEY] = "true" if localhost_bypass else "false"
    if ip_bypass_cidrs is not None:
        cidrs = normalize_cidrs(ip_bypass_cidrs)
        updates[CIDRS_KEY] = json.dumps(cidrs, ensure_ascii=False)
    if updates:
        storage.set_settings(updates)
    return get_settings()


def parse_client_ip(raw: str | None):
    """解析来源 IP；IPv4 映射的 IPv6 归一化为 IPv4，非法值返回 None。"""
    if not raw:
        return None
    value = raw.strip().split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def bypass_reason(client_ip: str | None) -> str | None:
    """命中本机或 IP 子网白名单时返回日志展示的免鉴权来源名称。"""
    ip = parse_client_ip(client_ip)
    if ip is None:
        return None
    settings = get_settings()
    if settings["localhost_bypass"] and ip.is_loopback:
        return "本机免鉴权"
    for network in _parse_networks(settings["ip_bypass_cidrs"]):
        if ip.version == network.version and ip in network:
            return "IP 白名单免鉴权"
    return None
