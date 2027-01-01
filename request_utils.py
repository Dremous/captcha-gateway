"""HTTP 请求体读取工具：限制 JSON 请求体大小，避免未认证请求消耗过多内存。"""

from __future__ import annotations

import json
from typing import Any

from fastapi import Request

# 管理后台与公开自助申请的 JSON 请求体上限；正常请求远小于该值。
MAX_JSON_BODY_BYTES = 64 * 1024


class RequestBodyTooLargeError(RuntimeError):
    """请求体超过允许的最大字节数。"""


async def read_json_limited(
    request: Request,
    max_bytes: int = MAX_JSON_BODY_BYTES,
) -> Any:
    """在大小限制内读取并解析 JSON 请求体。"""
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared = int(content_length)
        except (TypeError, ValueError, OverflowError):
            declared = -1
        if declared > max_bytes:
            raise RequestBodyTooLargeError("request body too large")

    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > max_bytes:
            raise RequestBodyTooLargeError("request body too large")
        data.extend(chunk)
    if not data:
        return None
    return json.loads(bytes(data).decode("utf-8"))
