# -*- coding: utf-8 -*-
"""LAN 令牌闸 + Host/Origin 校验（P4，ADR：非本机监听必须有令牌）。

- 本机回环请求（127.0.0.1 / ::1 / localhost / TestClient 的 testclient）免令牌；
- 非本机请求必须带令牌：``Authorization: Bearer <token>``、``X-API-Key: <token>``、
  Cookie ``studio_token``，或首次在首页 ``/?token=<token>`` 换取 HttpOnly Cookie；
- Host 头必须在允许列表（loopback + 配置的 extra_listen / 显式监听地址）内；
- 带 Origin 的请求必须同源（Origin 主机必须是允许的 Host 之一），防 DNS rebinding / 跨站请求。
"""
from __future__ import annotations

import hmac
import json
import secrets
from urllib.parse import parse_qs

from starlette.responses import RedirectResponse, Response

COOKIE_NAME = "studio_token"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "testserver"}
LOOPBACK_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def ensure_lan_token(cfg: dict) -> tuple[str, bool]:
    """确保配置里有 LAN 令牌；缺失时生成并写回 config/studio.json。返回 (token, generated)。"""
    tok = str(cfg.get("lan_token") or "").strip()
    if tok:
        return tok, False
    tok = secrets.token_urlsafe(24)
    cfg["lan_token"] = tok
    try:
        from ..core.config import save_config
        save_config(cfg)
    except Exception:
        pass
    return tok, True


def normalize_host(value: str) -> str:
    h = str(value or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):  # [::1]:8770
        end = h.find("]")
        return h[: end + 1] if end > 0 else h
    return h.rsplit(":", 1)[0] if ":" in h else h


def allowed_hosts_from(cfg: dict, extra=None) -> set:
    hosts = set(LOOPBACK_HOSTS)
    if extra:
        for x in extra:
            n = normalize_host(str(x))
            if n:
                hosts.add(n)
    raw = str((cfg or {}).get("extra_listen") or "").strip()
    if raw:
        for a in [x.strip() for x in raw.replace(";", ",").split(",") if x.strip()]:
            n = normalize_host(a)
            if n and n not in ("0.0.0.0", "::"):
                hosts.add(n)
    return hosts


def _header(scope, name: str) -> str:
    want = name.lower().encode()
    for k, v in scope.get("headers") or []:
        if k.lower() == want:
            return v.decode("latin1")
    return ""


def _cookies(scope) -> dict:
    raw = _header(scope, "cookie")
    out = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


async def _json_raw(send, status: int, payload: dict):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": int(status),
        "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"),
        ],
    })
    await send({"type": "http.response.body", "body": body})


class LanGuardMiddleware:
    """纯 ASGI 中间件：令牌校验 + Host/Origin 校验 + 首次 ?token= 换 Cookie。"""

    def __init__(self, app, *, cfg_getter=None, extra_hosts=None):
        self.app = app
        self.cfg_getter = cfg_getter
        self.extra_hosts = list(extra_hosts or [])

    def _cfg(self):
        if callable(self.cfg_getter):
            try:
                return self.cfg_getter() or {}
            except Exception:
                return {}
        return {}

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        cfg = self._cfg()
        path = scope.get("path") or ""
        method = str(scope.get("method") or "GET").upper()
        client = scope.get("client") or ("", 0)
        client_host = str(client[0] or "")
        is_local = client_host in LOOPBACK_CLIENTS
        qs = parse_qs(scope.get("query_string", b"").decode("latin1"), keep_blank_values=True)
        token_param = (qs.get("token") or [""])[0]
        expected = str(cfg.get("lan_token") or "").strip()

        # 首次 /?token=xxx 换 HttpOnly Cookie 后跳转到去掉 token 的页面
        if token_param and path in ("/", "/index.html", "/app", "/app/", "/app/index.html"):
            if expected and hmac.compare_digest(str(token_param), expected):
                target = "/app/"
                q2 = {k: v for k, v in qs.items() if k != "token"}
                if q2:
                    from urllib.parse import urlencode
                    target += "?" + urlencode([(k, v[0]) for k, v in q2.items() if v])
                resp = RedirectResponse(target, status_code=302)
                resp.set_cookie(COOKIE_NAME, expected, httponly=True, samesite="lax", path="/")
                return await resp(scope, receive, send)
            return await _json_raw(send, 401, {"error": {"code": "invalid_token", "message": "访问令牌无效"}})

        host_header = _header(scope, "host")
        host_name = normalize_host(host_header)
        allowed = allowed_hosts_from(cfg, self.extra_hosts)
        if host_header and host_name not in allowed:
            return await _json_raw(send, 403, {"error": {"code": "host_not_allowed",
                                                         "message": "Host 不在允许列表：%s" % host_header}})

        origin = _header(scope, "origin")
        if origin and origin != "null":
            from urllib.parse import urlsplit
            o_host = normalize_host(urlsplit(origin).netloc)
            if o_host not in allowed or (host_name and o_host != host_name):
                return await _json_raw(send, 403, {"error": {"code": "origin_not_allowed",
                                                             "message": "跨源请求被拒绝：%s" % origin}})

        if not is_local:
            auth = _header(scope, "authorization")
            bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            api_key = _header(scope, "x-api-key").strip()
            cookie_tok = _cookies(scope).get(COOKIE_NAME, "")
            provided = bearer or api_key or cookie_tok or token_param
            if not expected or not provided or not hmac.compare_digest(str(provided), expected):
                return await _json_raw(send, 401, {"error": {
                    "code": "token_required",
                    "message": "远程访问需要 LAN 令牌：页面首次用 /?token=... 换 Cookie，脚本用 Authorization: Bearer",
                }})

        # 简单 CORS 预检响应（仅允许已通过 Origin 校验的同源/白名单来源）
        if method == "OPTIONS":
            headers = [(b"access-control-allow-methods", b"GET, POST, PUT, PATCH, DELETE, OPTIONS"),
                       (b"access-control-allow-headers", b"Authorization, Content-Type, X-API-Key, If-Match, Last-Event-ID"),
                       (b"access-control-max-age", b"86400")]
            if origin:
                headers.append((b"access-control-allow-origin", origin.encode("latin1")))
                headers.append((b"vary", b"Origin"))
            await send({"type": "http.response.start", "status": 204, "headers": headers})
            await send({"type": "http.response.body", "body": b""})
            return

        return await self.app(scope, receive, send)


def lan_urls(hosts, port: int, token: str) -> list[str]:
    out = []
    for h in hosts or []:
        out.append("http://%s:%d/?token=%s" % (h, int(port), token))
    return out