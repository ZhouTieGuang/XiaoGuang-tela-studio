# -*- coding: utf-8 -*-
"""路由层共享依赖：项目存在性校验、JSON body 解析、服务层事件 → SSE 文本流。

单独成模块，避免各 router 互相 import 私有符号（分层门禁禁止 router → router 依赖）。
"""
from __future__ import annotations

import json

from fastapi import Request
from fastapi.responses import StreamingResponse

from .errors import ApiError


def require_project(pid: str) -> str:
    from ..services import story as story_service
    pid = str(pid or "").strip()
    if not story_service._valid_project_id(pid) or story_service._read_project_raw(pid) is None:
        raise ApiError(404, "project_not_found", "项目不存在：%s" % pid)
    return pid


async def read_json_object(request: Request) -> dict:
    body = await request.body()
    try:
        payload = json.loads(body.decode("utf-8", "replace") or "{}") if body else {}
    except ValueError:
        payload = {}
    return payload if isinstance(payload, dict) else {}


def sse_events_response(events) -> StreamingResponse:
    """把服务层事件字典包装成 SSE 文本流（data: {...}\\n\\n ... data: [DONE]）。"""
    def gen():
        for ev in events:
            yield "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
        yield "data: [DONE]\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream; charset=utf-8",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})