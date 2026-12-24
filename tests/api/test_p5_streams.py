# -*- coding: utf-8 -*-
"""P5：生成流直出 SSE（Mock LLM 不出网）、兼容层下线、旧 JSON 状态不再产生。"""
import json


def _sse_data(body: str):
    items = []
    for line in body.splitlines():
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if raw == "[DONE]":
            items.append("[DONE]")
        else:
            items.append(json.loads(raw))
    return items


def _stream_post(client, url, payload):
    with client.stream("POST", url, json=payload) as r:
        assert r.status_code == 200, r.read()
        assert "text/event-stream" in r.headers.get("content-type", "")
        assert r.headers.get("cache-control") == "no-store"
        body = "".join(r.iter_text())
    return _sse_data(body)


def test_outline_script_storyboard_streams_mock(api_env, client, monkeypatch):
    from studio.services import generation
    monkeypatch.setattr(generation.time, "sleep", lambda *_a, **_k: None)
    api_env["llm"] = {"provider": "mock", "model": "mock"}

    r = client.post("/api/v1/projects", json={"name": "P5流式项目"})
    assert r.status_code == 201
    pid = r.json()["active"]

    items = _stream_post(client, f"/api/v1/projects/{pid}/outline:stream", {"theme": "荆轲刺秦"})
    assert items[-1] == "[DONE]"
    deltas = "".join(x.get("delta", "") for x in items if isinstance(x, dict))
    final = [x for x in items if isinstance(x, dict) and "outline" in x][-1]
    assert deltas == final["outline"] and final.get("mock") is True
    assert final["scenes"] and final["revision"] >= 1 and final["updated_at"]

    story = client.get(f"/api/v1/projects/{pid}/story").json()
    assert story["revision"] == final["revision"]
    assert story["project"]["outline"] == final["outline"]
    sid = final["scenes"][0]["id"]

    items = _stream_post(client, f"/api/v1/projects/{pid}/scenes/{sid}/script:stream", {})
    assert items[-1] == "[DONE]"
    script_final = [x for x in items if isinstance(x, dict) and "script" in x][-1]
    assert script_final["script"].strip() and script_final["revision"] > final["revision"]

    items = _stream_post(client, f"/api/v1/projects/{pid}/scenes/{sid}/storyboard:stream", {})
    assert items[-1] == "[DONE]"
    sb_final = [x for x in items if isinstance(x, dict) and "shots" in x][-1]
    assert len(sb_final["shots"]) >= 1 and sb_final["validation"]
    assert sb_final["revision"] > script_final["revision"]

    # 最终事件带 revision/updated_at，可在保存后直接作为下一次 base_revision
    r = client.patch(f"/api/v1/projects/{pid}/story",
                     json={"base_revision": sb_final["revision"], "theme": "改主题"})
    assert r.status_code == 200 and r.json()["revision"] == sb_final["revision"] + 1


def test_llm_chat_stream_and_stream_errors(api_env, client, monkeypatch):
    from studio.services import generation
    monkeypatch.setattr(generation.time, "sleep", lambda *_a, **_k: None)
    api_env["llm"] = {"provider": "mock", "model": "mock"}
    items = _stream_post(client, "/api/v1/llm/chat",
                         {"messages": [{"role": "user", "content": "hi"}], "mock_text": "abcdefghijklmnop"})
    deltas = "".join(x.get("delta", "") for x in items if isinstance(x, dict))
    assert deltas == "abcdefghijklmnop" and items[-1] == "[DONE]"

    r = client.post("/api/v1/projects", json={"name": "错误分支"})
    pid = r.json()["active"]
    r = client.post(f"/api/v1/projects/{pid}/outline:stream", json={"theme": "  "})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request"
    r = client.post(f"/api/v1/projects/{pid}/scenes/NOPE/storyboard:stream", json={})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request"
    r = client.post("/api/v1/projects/p_missing/outline:stream", json={"theme": "x"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "project_not_found"


def test_legacy_compat_routes_gone_and_old_json_not_created(api_env, client):
    r = client.get("/__studio/config")
    assert r.status_code == 404
    r = client.get("/__studio/jobs")
    assert r.status_code == 404
    r = client.get("/api/v1/health")
    assert r.status_code == 200 and r.json().get("app") == "tela-studio"

    r = client.post("/api/v1/projects", json={"name": "旧JSON检查"})
    pid = r.json()["active"]
    client.patch(f"/api/v1/projects/{pid}/story", json={"theme": "主题"})
    client.put("/api/v1/draft", json={"prompt": "p"})

    from pathlib import Path
    from studio.core.runtime import RT
    ws = Path(api_env["paths"]["workspace"])
    for name in ("jobs.json", "gen_jobs.json", "batch.json"):
        assert not (ws / "state" / name).exists(), name
    assert not (ws / "story" / "project.json").exists()
    assert (ws / "studio.db").exists()
    assert RT.db_path == str(ws / "studio.db")