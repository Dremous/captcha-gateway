"""管理后台 API：管理员登录、API Key 下发、仪表盘与打码记录。"""

from __future__ import annotations

from collections import deque
import math
import os
import secrets
import threading
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import access
import storage

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
ADMIN_SESSION_HOURS = float(os.getenv("ADMIN_SESSION_HOURS", "24"))
COOKIE_NAME = "cgw_admin"
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
LOGIN_MAX_FAILURES = max(0, int(os.getenv("ADMIN_LOGIN_MAX_FAILURES", "10")))
LOGIN_WINDOW_SECONDS = max(1, int(os.getenv("ADMIN_LOGIN_WINDOW", "300")))

router = APIRouter(prefix="/api/admin")

_sessions: dict[str, float] = {}
_session_lock = threading.Lock()
_login_failures: dict[str, deque[float]] = {}
_login_lock = threading.Lock()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _login_retry_after(client_ip: str) -> int | None:
    if LOGIN_MAX_FAILURES <= 0:
        return None
    now = time.monotonic()
    with _login_lock:
        failures = _login_failures.get(client_ip)
        if not failures:
            return None
        while failures and now - failures[0] >= LOGIN_WINDOW_SECONDS:
            failures.popleft()
        if not failures:
            _login_failures.pop(client_ip, None)
            return None
        if len(failures) >= LOGIN_MAX_FAILURES:
            return max(1, math.ceil(LOGIN_WINDOW_SECONDS - (now - failures[0])))
    return None


def _record_login_failure(client_ip: str) -> None:
    if LOGIN_MAX_FAILURES <= 0:
        return
    now = time.monotonic()
    with _login_lock:
        failures = _login_failures.setdefault(client_ip, deque())
        while failures and now - failures[0] >= LOGIN_WINDOW_SECONDS:
            failures.popleft()
        failures.append(now)
        if len(_login_failures) > 2048:
            for key in list(_login_failures):
                dq = _login_failures[key]
                while dq and now - dq[0] >= LOGIN_WINDOW_SECONDS:
                    dq.popleft()
                if not dq:
                    _login_failures.pop(key, None)


def _clear_login_failures(client_ip: str) -> None:
    with _login_lock:
        _login_failures.pop(client_ip, None)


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


async def _json_body(request: Request) -> dict[str, Any] | None:
    try:
        data = await request.json()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


@router.post("/login")
async def login(request: Request):
    if not _admin_configured():
        return _error("服务端未配置 ADMIN_PASSWORD，管理后台已禁用", 503)
    client_ip = _client_ip(request)
    retry_after = _login_retry_after(client_ip)
    if retry_after is not None:
        response = _error("登录尝试过于频繁，请稍后重试", 429)
        response.headers["Retry-After"] = str(retry_after)
        return response
    body = await _json_body(request)
    password = str((body or {}).get("password") or "")
    if len(password) > 512 or not secrets.compare_digest(password, ADMIN_PASSWORD):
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
    auth_enabled = bool(os.getenv("API_KEY", "").strip() or storage.has_any_keys())
    return {"ok": True, "username": ADMIN_USERNAME, "auth_enabled": auth_enabled}


@router.get("/settings")
async def settings_get(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    return {"ok": True, "settings": access.get_settings()}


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
        settings = access.update_settings(**kwargs)
    except ValueError as exc:
        return _error(str(exc), 400)
    return {"ok": True, "settings": settings}


@router.get("/keys")
async def keys_list(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    return {"ok": True, "keys": storage.list_api_keys()}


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
    record, full_key = storage.create_api_key(name)
    return {"ok": True, "key": full_key, "record": record}


@router.post("/keys/{key_id}/toggle")
async def keys_toggle(key_id: int, request: Request):
    if not _is_admin(request):
        return _unauthorized()
    body = await _json_body(request)
    enabled = bool((body or {}).get("enabled", True))
    record = storage.set_api_key_enabled(key_id, enabled)
    if record is None:
        return _error("API Key 不存在", 404)
    return {"ok": True, "record": record}


@router.delete("/keys/{key_id}")
async def keys_delete(key_id: int, request: Request):
    if not _is_admin(request):
        return _unauthorized()
    if not storage.delete_api_key(key_id):
        return _error("API Key 不存在", 404)
    return {"ok": True}


@router.get("/stats/overview")
async def stats_overview(request: Request):
    if not _is_admin(request):
        return _unauthorized()
    data = storage.overview()
    data["auth_enabled"] = bool(os.getenv("API_KEY", "").strip() or storage.has_any_keys())
    return {"ok": True, **data}


@router.get("/stats/timeseries")
async def stats_timeseries(request: Request, range: str = "24h"):
    if not _is_admin(request):
        return _unauthorized()
    if range not in ("24h", "7d"):
        range = "24h"
    return {"ok": True, **storage.timeseries(range)}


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
    data = storage.list_requests(
        limit=limit,
        offset=offset,
        version=version or None,
        status=status or None,
        key_id=key_id,
        scope=scope or None,
    )
    return {"ok": True, **data}