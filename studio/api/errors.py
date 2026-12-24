# -*- coding: utf-8 -*-
"""API 统一错误包络：``{"error": {"code", "message", "details"}}`` + 恰当 HTTP 状态。"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code or "error")
        self.message = str(message or "")
        self.details = details


def error_payload(code: str, message: str, details=None) -> dict:
    body = {"error": {"code": str(code or "error"), "message": str(message or "")}}
    if details is not None:
        body["error"]["details"] = details
    return body


def error_response(status_code: int, code: str, message: str, details=None) -> JSONResponse:
    return JSONResponse(status_code=int(status_code), content=error_payload(code, message, details))


def _details_from_errors(errors) -> list:
    out = []
    for e in errors or []:
        try:
            out.append({
                "loc": [str(x) for x in (e.get("loc") or [])],
                "type": str(e.get("type") or ""),
                "msg": str(e.get("msg") or ""),
            })
        except Exception:
            out.append({"msg": str(e)})
    return out[:20]


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(HTTPException)
    async def _http_error(_request: Request, exc: HTTPException):
        code = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                405: "method_not_allowed", 409: "conflict", 422: "validation_error"}.get(exc.status_code, "http_error")
        detail = exc.detail
        if isinstance(detail, dict):
            code = str(detail.get("code") or code)
            msg = str(detail.get("message") or detail.get("error") or code)
            details = detail.get("details")
        else:
            msg = str(detail or code)
            details = None
        return error_response(exc.status_code, code, msg, details)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError):
        return error_response(422, "validation_error", "请求参数结构不合法",
                              {"errors": _details_from_errors(exc.errors())})