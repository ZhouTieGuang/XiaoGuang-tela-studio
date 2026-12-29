# -*- coding: utf-8 -*-
"""LLM（OpenAI 兼容协议）：预设列表、配置归一化、流式事件解析（SSE 转发给前端）。"""
from __future__ import annotations

import json
import urllib.error as _urlerr
import urllib.request as _urlreq


LLM_PRESETS = {
    "sensenova": {"label": "商汤 SenseNova", "base_url": "https://token.sensenova.cn/v1", "model": "sensenova-6.9-flash"},
    "custom": {"label": "自定义（OpenAI 兼容）", "base_url": "", "model": ""},
    "mock": {"label": "Mock 测试（不出网）", "base_url": "", "model": "mock"},
}
LLM_EFFORTS = ("none", "low", "high", "max")
def llm_cfg(cfg: dict) -> dict:
    c = cfg.get("llm")
    if not isinstance(c, dict):
        c = {}
    p = c.get("provider") if c.get("provider") in LLM_PRESETS else "sensenova"
    preset = LLM_PRESETS[p]
    out = {
        "provider": p,
        "base_url": str(c.get("base_url") or preset["base_url"]).strip().rstrip("/"),
        "model": str(c.get("model") or preset["model"]).strip(),
        "api_key": str(c.get("api_key") or ""),
        "temperature": c.get("temperature", 0.8),
        "reasoning_effort": c.get("reasoning_effort") if c.get("reasoning_effort") in LLM_EFFORTS else "low",
    }
    try:
        out["temperature"] = min(2.0, max(0.0, float(out["temperature"])))
    except (TypeError, ValueError):
        out["temperature"] = 0.8
    if p == "sensenova":
        # sensenova-6.9-flash 的 temperature 合法区间是 [0,1]
        out["temperature"] = min(1.0, out["temperature"])
    cfg["llm"] = out
    return out
def llm_stream_events(llm: dict, messages, temperature=None, max_tokens=2048, effort=None, json_mode=False, timeout=300):
    """逐段产出 {"delta": 文本} / {"reasoning": 思考文本} / {"note": ...} / {"error": 信息}，供 SSE 转发。"""
    temp = llm["temperature"] if temperature is None else temperature
    if llm["provider"] == "sensenova":
        temp = min(1.0, max(0.0, temp))
    eff = effort or llm.get("reasoning_effort")
    payload = {"model": llm["model"], "messages": messages, "stream": True,
               "temperature": temp, "max_tokens": max_tokens}
    if eff in LLM_EFFORTS:
        payload["reasoning_effort"] = eff
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    req = _urlreq.Request(
        llm["base_url"] + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream",
                 "Authorization": "Bearer " + llm["api_key"]},
        method="POST")
    try:
        resp = _urlreq.urlopen(req, timeout=timeout)
    except _urlerr.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:600]
        except Exception:
            pass
        yield {"error": "LLM HTTP %s：%s" % (e.code, body or "(无响应体)")}
        return
    except Exception as e:
        yield {"error": "LLM 连接失败：%s" % e}
        return
    try:
        finish = None
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            if isinstance(obj.get("error"), (dict, str)):
                yield {"error": json.dumps(obj["error"], ensure_ascii=False)[:600] if isinstance(obj["error"], dict) else str(obj["error"])}
                return
            try:
                ch0 = (obj.get("choices") or [{}])[0]
                d = ch0.get("delta") or ch0.get("message") or {}
                delta = d.get("content") or ""
                reasoning = d.get("reasoning") or d.get("reasoning_content") or ""
                fr = ch0.get("finish_reason")
                if fr:
                    finish = fr
            except Exception:
                delta, reasoning = "", ""
            if reasoning:
                # 思考阶段：模型在出正文前先推理，原文透传给前端实时展示（不再只发一条“思考中”提示）
                yield {"reasoning": str(reasoning)}
            if delta:
                yield {"delta": str(delta)}
        if finish == "length":
            # 输出在 max_tokens 处被硬截断：告知调用方（正文可能已不完整）
            yield {"note": "truncated"}
    finally:
        try:
            resp.close()
        except Exception:
            pass
