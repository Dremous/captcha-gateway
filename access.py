"""调用方免鉴权访问控制：本机开关与 IP 子网白名单，配置保存在 SQLite settings 表。"""

from __future__ import annotations

import ipaddress
import json
import re
import threading
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import storage

LOCALHOST_KEY = "localhost_bypass"
CIDRS_KEY = "ip_bypass_cidrs"
PUBLIC_BASE_URL_KEY = "public_base_url"
MAX_CIDRS = 100

_settings_lock = threading.RLock()
_settings_cache: dict[str, Any] | None = None
_networks_cache: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
_settings_cache_db_path: str | None = None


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


def normalize_public_base_url(value: Any) -> str:
    """规范化对外访问域名：允许留空、完整 http(s) 地址或裸域名，不允许路径/参数。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("public_base_url 必须是字符串")
    text = value.strip()
    if not text:
        return ""
    if len(text) > 300:
        raise ValueError("接口访问域名过长")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("接口访问域名不能包含空白或控制字符")
    if any(ch in "\"'<>\\`{}|^" for ch in text):
        raise ValueError("接口访问域名包含非法字符")
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise ValueError("接口访问域名格式无效") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("接口访问域名只支持 http 或 https")
    if parts.username or parts.password:
        raise ValueError("接口访问域名不能包含用户名或密码")
    if parts.path not in ("", "/"):
        raise ValueError("接口访问域名不能包含路径，请只填写协议、域名和可选端口")
    if parts.query or parts.fragment:
        raise ValueError("接口访问域名不能包含查询参数或锚点")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("接口访问域名端口无效") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("接口访问域名端口无效")
    raw_host = parts.hostname
    if not raw_host:
        raise ValueError("接口访问域名格式无效")
    if "%" in raw_host:
        raise ValueError("接口访问域名格式无效")
    host_for_url = _normalize_public_host(raw_host)
    netloc = host_for_url + (f":{port}" if port is not None else "")
    return urlunsplit((scheme, netloc, "", "", ""))


_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def _normalize_public_host(host: str) -> str:
    """校验并规范化主机名为 IP 字面量或 ASCII/IDNA 域名。"""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return f"[{ip.compressed}]" if ip.version == 6 else ip.compressed
    domain = host.rstrip(".")
    if not domain or len(domain) > 253:
        raise ValueError("接口访问域名格式无效")
    try:
        ascii_domain = domain.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("接口访问域名格式无效") from exc
    labels = ascii_domain.split(".")
    if len(ascii_domain) > 253 or any(not _HOST_LABEL_RE.match(label) for label in labels):
        raise ValueError("接口访问域名格式无效")
    return ascii_domain.lower()


def _parse_networks(cidrs: list[str]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks = []
    for text in cidrs:
        try:
            networks.append(ipaddress.ip_network(text, strict=False))
        except ValueError:
            continue
    return networks


def _invalidate_cache_locked() -> None:
    global _settings_cache, _networks_cache, _settings_cache_db_path
    _settings_cache = None
    _networks_cache = []
    _settings_cache_db_path = None


def invalidate_settings_cache() -> None:
    """清空进程内设置缓存；主要供测试或外部直接改库后手动刷新。"""
    with _settings_lock:
        _invalidate_cache_locked()


def _load_settings_locked() -> tuple[dict[str, Any], list[ipaddress.IPv4Network | ipaddress.IPv6Network]]:
    global _settings_cache, _networks_cache, _settings_cache_db_path
    raw = storage.get_settings((LOCALHOST_KEY, CIDRS_KEY, PUBLIC_BASE_URL_KEY))
    localhost_raw = str(raw.get(LOCALHOST_KEY, "false")).strip().lower()
    localhost_bypass = localhost_raw in ("1", "true", "yes", "on")
    try:
        cidrs = normalize_cidrs(json.loads(raw.get(CIDRS_KEY, "[]")))
    except Exception:
        cidrs = []
    try:
        public_base_url = normalize_public_base_url(raw.get(PUBLIC_BASE_URL_KEY, ""))
    except ValueError:
        public_base_url = ""
    settings = {
        "localhost_bypass": localhost_bypass,
        "ip_bypass_cidrs": cidrs,
        "public_base_url": public_base_url,
    }
    networks = _parse_networks(cidrs)
    _settings_cache = settings
    _networks_cache = networks
    _settings_cache_db_path = str(storage.DB_PATH)
    return settings, networks


def _cached_settings() -> tuple[dict[str, Any], list[ipaddress.IPv4Network | ipaddress.IPv6Network]]:
    with _settings_lock:
        if (
            _settings_cache is not None
            and _settings_cache_db_path == str(storage.DB_PATH)
        ):
            return _settings_cache, _networks_cache
        return _load_settings_locked()


def get_settings() -> dict[str, Any]:
    settings, _ = _cached_settings()
    return {**settings, "ip_bypass_cidrs": list(settings["ip_bypass_cidrs"])}


def update_settings(
    *,
    localhost_bypass: bool | None = None,
    ip_bypass_cidrs: Any = None,
    public_base_url: Any = None,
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
    if public_base_url is not None:
        updates[PUBLIC_BASE_URL_KEY] = normalize_public_base_url(public_base_url)
    if updates:
        with _settings_lock:
            storage.set_settings(updates)
            _invalidate_cache_locked()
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
    settings, networks = _cached_settings()
    if settings["localhost_bypass"] and ip.is_loopback:
        return "本机免鉴权"
    for network in networks:
        if ip.version == network.version and ip in network:
            return "IP 白名单免鉴权"
    return None
