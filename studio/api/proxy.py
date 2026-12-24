# -*- coding: utf-8 -*-
"""上游 Tela 接口同源代理（/v1/*、/health 等）：流式回传，支持 SSE / 大视频。"""
from __future__ import annotations

import http.client
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response, StreamingResponse

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}


async def proxy_to_base(request, target_base: str, path: str | None = None, body: bytes | None = None) -> Response:
    """把当前请求转发到上游 Tela 服务，流式回传。"""
    if not target_base:
        return JSONResponse(status_code=503, content={"error": {
            "code": "upstream_unavailable", "message": "未配置上游 Tela 地址"}})
    if body is None:
        body = await request.body()
    parts = urlsplit(target_base)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or 80
    if path is None:
        path = request.url.path
        if request.url.query:
            path += "?" + request.url.query
    target = (parts.path.rstrip("/")) + path
    headers = {}
    for k, v in request.headers.items():
        low = k.lower()
        if low in HOP_BY_HOP or low in ("host", "content-length", "accept-encoding"):
            continue
        headers[k] = v
    headers["Host"] = parts.netloc

    def _open():
        conn = http.client.HTTPConnection(host, port, timeout=3600)
        try:
            conn.request(request.method, target, body=body if body else None, headers=headers)
            resp = conn.getresponse()
        except Exception:
            conn.close()
            raise
        return conn, resp

    try:
        conn, resp = await run_in_threadpool(_open)
    except Exception as exc:
        return JSONResponse(status_code=502, content={"error": {
            "code": "upstream_unavailable",
            "message": "上游 Tela（%s）不可用：%s" % (parts.netloc, exc.__class__.__name__),
        }})

    out_headers = {}
    for k, v in resp.getheaders():
        low = k.lower()
        if low in HOP_BY_HOP or low == "access-control-allow-origin":
            continue
        out_headers[k] = v

    if request.method == "HEAD":
        def _close():
            try:
                conn.close()
            except Exception:
                pass
        await run_in_threadpool(_close)
        return Response(status_code=resp.status, headers=out_headers)

    def _iter():
        try:
            read = getattr(resp, "read1", None) or resp.read
            while True:
                chunk = read(65536)
                if not chunk:
                    break
                yield chunk
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    return StreamingResponse(_iter(), status_code=resp.status, headers=out_headers)