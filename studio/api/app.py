# -*- coding: utf-8 -*-
"""FastAPI 应用工厂：/api/v1 资源面 + /app 静态前端 + 上游 Tela 反向代理。"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import context
from .auth import LanGuardMiddleware
from .errors import ApiError, error_response, install_exception_handlers
from .proxy import proxy_to_base
from .routers import jobs, llm_tasks, media, projects, system, translate

API_PREFIX = "/api/v1"


def install_proactor_reset_filter(loop) -> None:
    """忽略 Windows asyncio 在 SSE/HTTP 连接被浏览器断开时收尾阶段刷屏的 ConnectionResetError。

    只吞 _ProactorBasePipeTransport._call_connection_lost 抛出的 ConnectionResetError，
    其它事件循环异常仍交给默认处理器。
    """
    if getattr(loop, "_studio_proactor_filter_installed", False):
        return
    prev = loop.get_exception_handler()

    def _handler(lp, context):
        exc = context.get("exception")
        handle = context.get("handle")
        cb = getattr(handle, "_callback", None)
        qual = getattr(cb, "__qualname__", "") or ""
        if isinstance(exc, ConnectionResetError) and (
                "_call_connection_lost" in qual or "_call_connection_lost" in repr(handle)):
            return
        if prev is not None:
            prev(lp, context)
        else:
            lp.default_exception_handler(context)

    loop.set_exception_handler(_handler)
    setattr(loop, "_studio_proactor_filter_installed", True)


def _app_dir() -> str:
    """前端构建产物固定在代码目录 web/app（不随 STUDIO_ROOT 数据隔离而改变）。"""
    from ..core import paths as _paths
    return str(_paths.CODE_ROOT / "web" / "app")


def _should_proxy(path: str) -> bool:
    """只把 Tela 原生接口（/v1/*、/health 等）同源反代给上游 tela serve。"""
    for pre in ("/v1/", "/v1", "/health", "/free", "/metrics", "/events"):
        if path == pre or path.startswith((pre if pre.endswith("/") else pre + "/")):
            return True
    return False


def create_app(*, config: dict | None = None, extra_hosts=None) -> FastAPI:
    @asynccontextmanager
    async def _lifespan(_app):
        import asyncio
        install_proactor_reset_filter(asyncio.get_running_loop())
        yield

    app = FastAPI(title="XiaoGuang API", version="1.0.0", openapi_url=API_PREFIX + "/openapi.json",
                  docs_url=API_PREFIX + "/docs", redoc_url=None, lifespan=_lifespan)
    if isinstance(config, dict):
        context.set_config(config)
    install_exception_handlers(app)

    # 中间件：LAN 令牌闸 + Host/Origin 校验（config 传 dict 时动态读取其 lan_token，便于测试/热改）
    def _cfg_getter():
        if isinstance(config, dict):
            return config
        return context.cfg()

    app.add_middleware(LanGuardMiddleware, cfg_getter=_cfg_getter, extra_hosts=extra_hosts)

    for r in (system.router, projects.router, llm_tasks.router, jobs.router, media.router, translate.router):
        app.include_router(r, prefix=API_PREFIX)

    web_dir = _app_dir()
    if os.path.isdir(web_dir):
        app.mount("/app", StaticFiles(directory=web_dir, html=True), name="webapp")

    @app.get("/", include_in_schema=False)
    def index():
        idx = os.path.join(_app_dir(), "index.html")
        if os.path.isfile(idx):
            return FileResponse(idx, media_type="text/html; charset=utf-8",
                                headers={"Cache-Control": "no-cache"})
        return error_response(503, "web_not_built", "前端尚未构建：web/app/index.html 不存在")

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
                   include_in_schema=False)
    async def fallback(full_path: str, request: Request):
        path = "/" + (full_path or "")
        if path == "/api" or path.startswith("/api/"):
            raise ApiError(404, "not_found", "接口不存在：%s %s" % (request.method, path))
        if _should_proxy(path):
            return await proxy_to_base(request, context.tela_url())
        if path in ("/app", "/app/"):
            idx = os.path.join(_app_dir(), "index.html")
            if not os.path.isfile(idx):
                raise ApiError(404, "web_not_built", "前端尚未构建：web/app/index.html 不存在")
            if path == "/app":
                return RedirectResponse("/app/", status_code=307)
            return FileResponse(idx, media_type="text/html; charset=utf-8",
                                headers={"Cache-Control": "no-cache"})
        raise ApiError(404, "not_found", "资源不存在：%s" % path)

    return app