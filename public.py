"""公开自助申请 API Key：无需管理员登录，按来源 IP 限频发放。"""

from __future__ import annotations

import asyncio
import logging
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from request_utils import RequestBodyTooLargeError, read_json_limited

import access
import storage

log = logging.getLogger("captcha-server")

SELF_SERVICE_ENABLED = os.getenv("SELF_SERVICE_ENABLED", "0").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)


def parse_self_service_ip_daily_limit(raw: str | None) -> int:
    """解析自助申请单 IP 限额；空值、非法值或越界值回退默认值 1。"""
    text = "" if raw is None else str(raw).strip()
    try:
        value = int(text)
    except (TypeError, ValueError, OverflowError):
        return 1
    return value if 1 <= value <= 1000 else 1


SELF_SERVICE_IP_DAILY_LIMIT = parse_self_service_ip_daily_limit(
    os.getenv("SELF_SERVICE_IP_DAILY_LIMIT")
)

router = APIRouter(prefix="/api/public")


def _error(message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status_code)


@router.get("/status")
async def public_status():
    settings = await asyncio.to_thread(access.get_settings)
    public_base_url = settings.get("public_base_url", "")
    return {
        "ok": True,
        "enabled": SELF_SERVICE_ENABLED,
        "ip_daily_limit": SELF_SERVICE_IP_DAILY_LIMIT,
        "public_base_url": public_base_url,
        "api_url": f"{public_base_url}/solve" if public_base_url else "/solve",
    }


@router.post("/keys")
async def apply_key(request: Request):
    if not SELF_SERVICE_ENABLED:
        return _error("自助申请暂未开放，请联系管理员获取 API Key", 403)

    try:
        body = await read_json_limited(request)
    except RequestBodyTooLargeError:
        raise
    except Exception:
        return _error("请求格式错误，请提交 JSON", 400)
    if not isinstance(body, dict):
        return _error("请求格式错误，请提交 JSON 对象", 400)

    name = str(body.get("name") or "").strip()
    purpose = str(body.get("purpose") or "").strip()
    if not name:
        return _error("请填写应用名称", 400)
    if len(name) > 64:
        return _error("应用名称不能超过 64 个字符", 400)
    if len(purpose) > 200:
        return _error("用途说明不能超过 200 个字符", 400)

    client_ip = request.client.host if request.client else "unknown"
    record, full_key = await asyncio.to_thread(
        storage.create_self_service_key,
        name,
        purpose,
        client_ip,
        daily_limit=SELF_SERVICE_IP_DAILY_LIMIT,
    )
    if record is None or full_key is None:
        return _error(
            f"同一 IP 每 24 小时最多申请 {SELF_SERVICE_IP_DAILY_LIMIT} 个 API Key，请稍后再试",
            429,
        )

    log.info("[自助申请] 已签发 API Key id=%s ip=%s", record["id"], client_ip)
    public_record = {
        "id": record["id"],
        "name": record["name"],
        "key_prefix": record["key_prefix"],
        "created_at": record["created_at"],
        "enabled": record["enabled"],
        "source": record["source"],
        "purpose": record["purpose"],
    }
    return {"ok": True, "key": full_key, "record": public_record}
