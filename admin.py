"""管理后台 API：管理员登录、API Key 下发、仪表盘与打码记录。"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from rate_limit import SlidingWindowLimiter
from request_utils import RequestBodyTooLargeError, read_json_limited
import access
import runtime_settings
import storage

log = logging.getLogger("captcha-server.admin")

def _env_float(
    name: str,
    default: float,
    *,
    min_value: float,
    max_value: float,
    strict_min: bool = False,
) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw.strip())
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError(f"{name} 必须是数字，当前值: {raw!r}") from None
    if not math.isfinite(value):
        raise RuntimeError(f"{name} 必须是有限数字，当前值: {raw!r}")
    too_small = value <= min_value if strict_min else value < min_value
    if too_small:
        op = ">" if strict_min else ">="
        raise RuntimeError(f"{name} 必须 {op} {min_value}，当前值: {value}")
    if value > max_value:
        raise RuntimeError(f"{name} 必须 <= {max_value}，当前值: {value}")
    return value


def _env_int(
    name: str,
    default: int,
    *,
    min_value: int,
    max_value: int,
) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError(f"{name} 必须是整数，当前值: {raw!r}") from None
    if value < min_value:
        raise RuntimeError(f"{name} 必须 >= {min_value}，当前值: {value}")
    if value > max_value:
        raise RuntimeError(f"{name} 必须 <= {max_value}，当前值: {value}")
    return value


ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
ADMIN_SESSION_HOURS = _env_float(
    "ADMIN_SESSION_HOURS", 24.0, min_value=0.0, max_value=720.0, strict_min=True
)
COOKIE_NAME = "cgw_admin"
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
LOGIN_MAX_FAILURES = _env_int(
    "ADMIN_LOGIN_MAX_FAILURES", 10, min_value=0, max_value=10000
)
LOGIN_WINDOW_SECONDS = _env_int(
    "ADMIN_LOGIN_WINDOW", 300, min_value=1, max_value=86400
)

router = APIRouter(prefix="/api/admin")

_sessions: dict[str, float] = {}
_session_lock = threading.Lock()
_login_limiter = SlidingWindowLimiter(LOGIN_WINDOW_SECONDS, max_keys=2048)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _login_retry_after(client_ip: str) -> int | None:
    if LOGIN_MAX_FAILURES <= 0:
        return None
    return _login_limiter.retry_after(client_ip, LOGIN_MAX_FAILURES)


def _record_login_failure(client_ip: str) -> None:
    if LOGIN_MAX_FAILURES <= 0:
        return
    _login_limiter.record(client_ip)


def _clear_login_failures(client_ip: str) -> None:
    _login_limiter.clear(client_ip)


def _admin_configured() -> bool:
    return bool(ADMIN_PASSWORD)


def _prune_sessions(now: float) -> None:
    expired = [token for token, expires in _sessions.items() if expires <= now]
    for token in expired:
        _sessions.pop(token, None)


def _create_session() -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _session_lock:
        _prune_sessions(now)
        _sessions[token] = now + ADMIN_SESSION_HOURS * 3600
    return token


def _is_admin(request: Request) -> bool:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return False
    now = time.time()
    with _session_lock:
        expires = _sessions.get(token)
        if expires is None:
            return False
        if expires <= now:
            _sessions.pop(token, None)
            return False
    return True


def _unauthorized() -> JSONResponse:
    return JSONResponse({"ok": False, "error": "未登录或会话已过期"}, status_code=401)


def _error(message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status_code)


async def _auth_enabled() -> bool:
    if os.getenv("API_KEY", "").strip():
        return True
    return bool(await asyncio.to_thread(storage.has_any_keys))


async def _json_body(request: Request) -> dict[str, Any] | None:
    try:
        data = await read_json_limited(request)
    except RequestBodyTooLargeError:
        raise
    except Exception:
        return None
    return data if isinstance(data, dict) else None


@router.post("/login")
async def login(request: Request):
    if not _admin_configured():
        return _error("服务端未配置 ADMIN_PASSWORD，管理后台已禁用", 503)
    client_ip = _client_ip(request)
    # 已被限流的客户端直接拒绝，不再读取请求体；读取后再检查一次，保证与失败记录之间无 await。
    retry_after = _login_retry_after(client_ip)
    if retry_after is not None:
        response = _error("登录尝试过于频繁，请稍后重试", 429)
        response.headers["Retry-After"] = str(retry_after)
        return response
    body = await _json_body(request)
    retry_after = _login_retry_after(client_ip)
    if retry_after is not None:
        response = _error("登录尝试过于频繁，请稍后重试", 429)
        response.headers["Retry-After"] = str(retry_after)
        return response
    password = str((body or {}).get("password") or "")
    if (
        len(password) > 512
        or not secrets.compare_digest(
            password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8")
        )
    ):
        _record_login_failure(client_ip)
        return _error("密码错误", 401)
    _clear_login_failures(client_ip)
    token = _create_session()
    response = JSONResponse({"ok": True, "username": ADMIN_USERNAME})
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=int(ADMIN_SESSION_HOURS * 3600),
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        path="/",
    )
    return response


@router.post("/logout")
async def logout(request: Request):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        with _session_lock:
            _sessions.pop(token, None)
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE_NAME, path="/")
    return response


@router.get("/me")
async def me(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    auth_enabled = await _auth_enabled()
    return {"ok": True, "username": ADMIN_USERNAME, "auth_enabled": auth_enabled}


@router.get("/settings")
async def settings_get(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    settings = await asyncio.to_thread(access.get_settings)
    return {"ok": True, "settings": settings}


@router.put("/settings")
async def settings_update(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    body = await _json_body(request)
    if body is None:
        return _error("请求格式错误，请提交 JSON 对象")
    if not ({"localhost_bypass", "ip_bypass_cidrs", "public_base_url"} & set(body)):
        return _error("没有可更新的设置")
    try:
        kwargs: dict[str, Any] = {}
        if "localhost_bypass" in body:
            value = body["localhost_bypass"]
            if not isinstance(value, bool):
                raise ValueError("localhost_bypass 必须是布尔值")
            kwargs["localhost_bypass"] = value
        if "ip_bypass_cidrs" in body:
            cidrs_value = body["ip_bypass_cidrs"]
            if not isinstance(cidrs_value, (str, list)):
                raise ValueError("ip_bypass_cidrs 必须是 CIDR 字符串或字符串数组")
            kwargs["ip_bypass_cidrs"] = cidrs_value
        if "public_base_url" in body:
            base_value = body["public_base_url"]
            if not isinstance(base_value, str):
                raise ValueError("public_base_url 必须是字符串")
            kwargs["public_base_url"] = base_value
        settings = await asyncio.to_thread(access.update_settings, **kwargs)
    except ValueError as exc:
        return _error(str(exc), 400)
    return {"ok": True, "settings": settings}


@router.get("/runtime-settings")
async def runtime_settings_get(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    payload = await asyncio.to_thread(runtime_settings.get_public_payload)
    return {"ok": True, **payload}


@router.put("/runtime-settings")
async def runtime_settings_update(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    body = await _json_body(request)
    if body is None:
        return _error("请求格式错误，请提交 JSON 对象")
    try:
        payload = await asyncio.to_thread(runtime_settings.update_settings, body)
    except ValueError as exc:
        return _error(str(exc), 400)
    return {"ok": True, **payload}


@router.delete("/runtime-settings/{key}")
async def runtime_settings_reset(key: str, request: Request):
    if not _is_admin(request):
        return _unauthorized()
    try:
        payload = await asyncio.to_thread(runtime_settings.reset_setting, key)
    except ValueError as exc:
        return _error(str(exc), 400)
    return {"ok": True, **payload}


# ---------------- 服务原地重启 ----------------

_restart_lock = threading.Lock()
_restart_scheduled = False


def _restart_command() -> list[str]:
    """构造重新执行当前 Python/uvicorn 进程的命令行。"""
    cmdline = Path("/proc/self/cmdline")
    if cmdline.is_file():
        try:
            parts = [p.decode("utf-8", "replace") for p in cmdline.read_bytes().split(b"\0") if p]
            if parts and Path(parts[0]).name.startswith("python"):
                return [sys.executable, *parts[1:]]
            if parts:
                return [sys.executable, *parts]
        except OSError:
            pass
    return [sys.executable, *sys.argv]


def _perform_restart() -> None:
    """关闭浏览器 worker 后原地 execv 重启当前服务进程。"""
    global _restart_scheduled
    try:
        slide_browser = sys.modules.get("slide_browser")
        if slide_browser is not None and hasattr(slide_browser, "shutdown_browser_worker"):
            slide_browser.shutdown_browser_worker(wait=True, timeout=3.0)
    except Exception:
        log.exception("重启前关闭浏览器 worker 失败，继续重启服务")
    command = _restart_command()
    log.info("服务即将重启: %s", " ".join(command))
    try:
        storage.flush_pending(timeout=3.0)
    except Exception:
        log.exception("重启前刷新请求日志失败，继续重启服务")
    try:
        os.execve(sys.executable, command, runtime_settings.restart_environment())
    except Exception:
        log.exception("服务原地重启失败")
        with _restart_lock:
            _restart_scheduled = False


def _schedule_restart(delay: float = 0.8) -> bool:
    """安排一次进程重启；已有重启计划时返回 False。"""
    global _restart_scheduled
    with _restart_lock:
        if _restart_scheduled:
            return False
        _restart_scheduled = True
        timer = threading.Timer(max(0.05, float(delay)), _perform_restart)
        timer.daemon = True
        timer.start()
        return True


@router.post("/restart")
async def restart_service(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    if not _schedule_restart():
        return _error("服务正在重启，请稍候", 409)
    return {"ok": True, "restarting": True}


@router.get("/keys")
async def keys_list(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    keys = await asyncio.to_thread(storage.list_api_keys)
    return {"ok": True, "keys": keys}


@router.post("/keys")
async def keys_create(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    body = await _json_body(request)
    name = str((body or {}).get("name") or "").strip()
    if not name:
        return _error("请填写 Key 名称")
    if len(name) > 64:
        return _error("Key 名称不能超过 64 个字符")
    record, full_key = await asyncio.to_thread(storage.create_api_key, name)
    return {"ok": True, "key": full_key, "record": record}


@router.post("/keys/{key_id}/toggle")
async def keys_toggle(key_id: int, request: Request):
    if not _is_admin(request):
        return _unauthorized()
    body = await _json_body(request)
    enabled = bool((body or {}).get("enabled", True))
    record = await asyncio.to_thread(storage.set_api_key_enabled, key_id, enabled)
    if record is None:
        return _error("API Key 不存在", 404)
    return {"ok": True, "record": record}


@router.delete("/keys/{key_id}")
async def keys_delete(key_id: int, request: Request):
    if not _is_admin(request):
        return _unauthorized()
    deleted = await asyncio.to_thread(storage.delete_api_key, key_id)
    if not deleted:
        return _error("API Key 不存在", 404)
    return {"ok": True}


@router.get("/stats/overview")
async def stats_overview(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    data = await asyncio.to_thread(storage.overview)
    data["auth_enabled"] = await _auth_enabled()
    return {"ok": True, **data}


@router.get("/stats/timeseries")
async def stats_timeseries(request: Request, range: str = "24h"):
    if not _is_admin(request):
        return _unauthorized()
    if range not in ("24h", "7d"):
        range = "24h"
    data = await asyncio.to_thread(storage.timeseries, range)
    return {"ok": True, **data}


@router.get("/requests")
async def requests_list(
    request: Request,
    limit: int = 20,
    offset: int = 0,
    version: str | None = None,
    status: str | None = None,
    key_id: int | None = None,
    scope: str | None = None,
):
    if not _is_admin(request):
        return _unauthorized()
    if scope and scope not in ("attempted", "invalid", "all"):
        return _error("scope 参数只能是 attempted、invalid 或 all")
    data = await asyncio.to_thread(
        storage.list_requests,
        limit=limit,
        offset=offset,
        version=version or None,
        status=status or None,
        key_id=key_id,
        scope=scope or None,
    )
    return {"ok": True, **data}