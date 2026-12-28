# -*- coding: utf-8 -*-
"""P4 API v1 测试：项目 CRUD/CAS、任务、SSE 回放、草稿、统一错误包络、LAN 令牌闸、OpenAPI。"""
import json
import threading

import pytest
from fastapi.testclient import TestClient


def _lines_data(text: str):
    out = []
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                out.append(json.loads(line[5:].strip()))
            except ValueError:
                pass
    return out


def test_openapi_export_lists_v1_paths(client):
    r = client.get("/api/v1/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    paths = spec.get("paths") or {}
    for want in ("/api/v1/health", "/api/v1/projects", "/api/v1/projects/{pid}/story",
                 "/api/v1/jobs", "/api/v1/events", "/api/v1/draft", "/api/v1/projects/{pid}/compose"):
        assert want in paths, want
    assert spec.get("info", {}).get("title") == "XiaoGuang API"


def test_system_endpoints_and_error_envelope(client):
    r = client.get("/api/v1/styles")
    assert r.status_code == 200 and "styles" in r.json()
    r = client.get("/api/v1/settings")
    assert r.status_code == 200 and r.json()["config"]["active_mode"] == "video"
    r = client.put("/api/v1/ui-state", json={"last_mode": "video"})
    assert r.status_code == 200 and r.json()["state"]["last_mode"] == "video"
    r = client.get("/api/v1/jobs/nope")
    assert r.status_code == 404
    body = r.json()
    assert body["error"]["code"] == "job_not_found" and "message" in body["error"]
    r = client.get("/api/v1/not-a-route")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    r = client.get("/api/v1/projects/nope/story")
    assert r.status_code == 404 and r.json()["error"]["code"] == "project_not_found"


def test_projects_crud_rename_activate_delete(client):
    r = client.post("/api/v1/projects", json={"name": "P4测试", "theme": "主题A", "aspect": "16:9"})
    assert r.status_code == 201
    d = r.json()
    pid = d["active"]
    assert d["project"]["name"] == "P4测试" and d["project"]["aspect"] == "16:9"
    r = client.get("/api/v1/projects")
    assert r.status_code == 200 and r.json()["active"] == pid
    r = client.post("/api/v1/projects", json={"name": "第二个"})
    pid2 = r.json()["active"]
    assert pid2 != pid
    r = client.post(f"/api/v1/projects/{pid}/activate")
    assert r.status_code == 200 and r.json()["active"] == pid
    r = client.patch(f"/api/v1/projects/{pid}", json={"name": "改名后"})
    assert r.status_code == 200 and r.json()["summary"]["name"] == "改名后"
    r = client.get(f"/api/v1/projects/{pid}")
    assert r.status_code == 200 and r.json()["project"]["name"] == "改名后"
    r = client.delete(f"/api/v1/projects/{pid}")
    assert r.status_code == 200 and all(p["id"] != pid for p in r.json()["projects"])
    r = client.get(f"/api/v1/projects/{pid}/story")
    assert r.status_code == 404


def test_story_cas_patch_errors_and_export(client):
    r = client.post("/api/v1/projects", json={"name": "CAS项目", "theme": "T"})
    pid = r.json()["active"]
    r = client.get(f"/api/v1/projects/{pid}/story")
    assert r.status_code == 200 and r.json()["project"]["revision"] == 1
    r = client.patch(f"/api/v1/projects/{pid}/story", json={"name": "改名", "outline": "S01 开场", "base_revision": 1})
    assert r.status_code == 200 and r.json()["revision"] == 2
    # 旧 revision → 409 冲突
    r = client.patch(f"/api/v1/projects/{pid}/story", json={"name": "冲突", "base_revision": 1})
    assert r.status_code == 409 and r.json()["error"]["code"] == "revision_conflict"
    # If-Match 同样生效
    r = client.patch(f"/api/v1/projects/{pid}/story", json={"name": "IfMatch"},
                     headers={"If-Match": '"2"'})
    assert r.status_code == 200 and r.json()["revision"] == 3 and r.json()["project"]["name"] == "IfMatch"
    # 非整数 revision → 400
    r = client.patch(f"/api/v1/projects/{pid}/story", json={"name": "x", "base_revision": "abc"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_base_revision"
    # 非法 patch（结构不对）→ 400 包络，不崩
    r = client.patch(f"/api/v1/projects/{pid}/story", json={"scenes": "not-a-list"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_patch"
    # 导出资产库 markdown
    r = client.get(f"/api/v1/projects/{pid}/story/export?type=assets")
    assert r.status_code == 200 and "资产库 V3" in r.text


def test_draft_and_draft_files(client):
    r = client.get("/api/v1/draft")
    assert r.status_code == 200 and r.json()["draft"]["prompt"] == ""
    r = client.put("/api/v1/draft", json={"prompt": "草稿内容", "refs": [{"id": "img_ok123456", "kind": "image"}]})
    assert r.status_code == 200 and r.json()["draft"]["prompt"] == "草稿内容"
    assert len(r.json()["draft"]["refs"]) == 1
    r = client.put("/api/v1/draft/files/img_ok123456", content=b"\x89PNG\r\n\x1a\nabc",
                   headers={"Content-Type": "image/png"})
    assert r.status_code == 200 and r.json()["size"] == 11
    r = client.get("/api/v1/draft/files/img_ok123456")
    assert r.status_code == 200 and r.content.startswith(b"\x89PNG")
    r = client.put("/api/v1/draft/files/bad id!", content=b"x")
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_id"
    r = client.delete("/api/v1/draft/files/img_ok123456")
    assert r.status_code == 200
    assert client.get("/api/v1/draft/files/img_ok123456").status_code == 404


def test_draft_mode_snapshots_persist_separately(client):
    payload = {
        "mode": "image",
        "prompt": "图片提示词",
        "refs": [{"id": "img_img000001", "kind": "image", "asset": "c01"}],
        "modes": {
            "image": {
                "prompt": "图片提示词",
                "refs": [{"id": "img_img000001", "kind": "image", "asset": "c01"}],
                "first_frame_iid": "",
                "tail_selected": False,
            },
            "video": {
                "prompt": "六段式视频提示词",
                "refs": [{"id": "img_vid000001", "kind": "image", "asset": "C02"}],
                "first_frame_iid": "img_frame0001",
                "tail_selected": True,
            },
        },
    }
    r = client.put("/api/v1/draft", json=payload)
    assert r.status_code == 200
    draft = client.get("/api/v1/draft").json()["draft"]
    assert draft["mode"] == "image"
    assert draft["prompt"] == "图片提示词"
    assert draft["modes"]["image"]["prompt"] == "图片提示词"
    assert draft["modes"]["video"]["prompt"] == "六段式视频提示词"
    assert draft["modes"]["video"]["first_frame_iid"] == "img_frame0001"
    assert draft["modes"]["video"]["tail_selected"] is True
    assert draft["modes"]["video"]["refs"][0]["asset"] == "C02"
    assert draft["modes"]["video"]["refs"][0]["hasFile"] is False
    # 旧版只更新顶层字段时，模式快照保持不动
    r = client.patch("/api/v1/draft", json={"prompt": "只改顶层"})
    assert r.status_code == 200
    draft = client.get("/api/v1/draft").json()["draft"]
    assert draft["prompt"] == "只改顶层"
    assert draft["modes"]["video"]["prompt"] == "六段式视频提示词"


def test_jobs_list_get_cancel_merged(api_env, client):
    from studio.runtime.scheduler import SCHEDULER
    started = threading.Event()
    release = threading.Event()

    def worker(job, ctx):
        started.set()
        ctx.update(progress=40, stage="等待")
        release.wait(5)
        return {"ok": True}

    old_worker = SCHEDULER._workers.get("image.generate")
    SCHEDULER.register("image.generate", worker)
    SCHEDULER.start()
    try:
        job = SCHEDULER.submit("image.generate", payload={"prompt": "测试"}, resource="cpu")
        jid = job["id"]
        assert started.wait(3), "worker 未启动"
        r = client.get("/api/v1/jobs?kind=image.generate")
        assert r.status_code == 200
        jobs = r.json()["jobs"]
        assert any(j["id"] == jid and j["source"] == "scheduler" for j in jobs), jobs
        r = client.get(f"/api/v1/jobs/{jid}")
        assert r.status_code == 200 and r.json()["job"]["id"] == jid
        r = client.get(f"/api/v1/jobs/{jid}")  # 兼容旧 image job id 查 legacy_id
        assert r.status_code == 200
        r = client.post(f"/api/v1/jobs/{jid}/cancel")
        assert r.status_code == 200 and r.json()["job"]["status"] == "cancelled"
        r = client.post("/api/v1/jobs/job_nope/cancel")
        assert r.status_code == 404 and r.json()["error"]["code"] == "job_not_found"
    finally:
        release.set()
        SCHEDULER.stop()
        if old_worker is None:
            SCHEDULER._workers.pop("image.generate", None)
        else:
            SCHEDULER._workers["image.generate"] = old_worker


def test_events_sse_replay_and_header(client):
    from studio.runtime.events import HUB
    ev = HUB.publish("project.updated", {"project_id": "p_demo"})
    assert isinstance(ev, dict) and int(ev.get("id") or 0) > 0
    eid = int(ev["id"])
    r = client.get(f"/api/v1/events?last_id={max(0, eid - 1)}&timeout=0.35")
    assert r.status_code == 200
    assert "text/event-stream" in r.headers.get("content-type", "")
    events = _lines_data(r.text)
    assert any(e.get("id") == eid and e.get("type") == "project.updated" for e in events), events
    # 通过 Last-Event-ID 头回放
    r = client.get("/api/v1/events?timeout=0.35", headers={"Last-Event-ID": str(max(0, eid - 1))})
    assert r.status_code == 200
    events2 = _lines_data(r.text)
    assert any(e.get("id") == eid for e in events2), events2


def test_compose_snapshot_batch_archive_images_empty(client):
    r = client.post("/api/v1/projects", json={"name": "空项目"})
    pid = r.json()["active"]
    assert client.get("/api/v1/batches").status_code == 200
    r = client.get(f"/api/v1/projects/{pid}/compose?scope=all")
    assert r.status_code == 200 and r.json()["scope"] == "all"
    r = client.post(f"/api/v1/projects/{pid}/compose", json={"scope": "bad scope"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_scope"
    assert client.get("/api/v1/archive").status_code == 200
    assert client.get("/api/v1/images").status_code == 200
    assert client.get("/api/v1/media/nope").status_code == 404


def test_lan_guard_remote_token_host_origin_cookie(api_env):
    from studio.api.app import create_app
    cfg = dict(api_env)
    cfg["lan_token"] = "tok-123"
    app = create_app(config=cfg)
    remote = TestClient(app, client=("10.0.0.9", 50000), follow_redirects=False)
    # 非本机无令牌 → 401
    r = remote.get("/api/v1/health")
    assert r.status_code == 401 and r.json()["error"]["code"] == "token_required"
    # Bearer 令牌正确 → 200
    r = remote.get("/api/v1/health", headers={"Authorization": "Bearer tok-123"})
    assert r.status_code == 200
    # X-API-Key 也可
    r = remote.get("/api/v1/styles", headers={"X-API-Key": "tok-123"})
    assert r.status_code == 200
    # 错误令牌 → 401
    r = remote.get("/api/v1/health", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    # Host 不在允许列表 → 403
    r = remote.get("/api/v1/health", headers={"Authorization": "Bearer tok-123", "Host": "evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "host_not_allowed"
    # 跨源 Origin → 403
    r = remote.get("/api/v1/health", headers={"Authorization": "Bearer tok-123", "Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "origin_not_allowed"
    # 同源 Origin → 200
    r = remote.get("/api/v1/health", headers={"Authorization": "Bearer tok-123", "Origin": "http://testserver"})
    assert r.status_code == 200
    # 首页 ?token= 换 Cookie 并 302 到 /app/
    r = remote.get("/?token=tok-123")
    assert r.status_code == 302 and r.headers.get("location") == "/app/"
    assert "studio_token=tok-123" in r.headers.get("set-cookie", "")
    assert "httponly" in r.headers.get("set-cookie", "").lower()
    # 带着换到的 Cookie 免显式令牌
    r = remote.get("/api/v1/health")
    assert r.status_code == 200
    # 错误 ?token= → 401
    r = remote.get("/?token=bad")
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_token"
    # 本机回环请求免令牌
    local = TestClient(app, client=("127.0.0.1", 50000))
    assert local.get("/api/v1/health").status_code == 200


def test_ensure_lan_token_generates_and_saves(monkeypatch):
    from studio.api import auth
    saved = {}
    monkeypatch.setattr("studio.core.config.save_config", lambda cfg: saved.update(cfg))
    cfg = {"lan_token": ""}
    tok, generated = auth.ensure_lan_token(cfg)
    assert generated is True and len(tok) >= 20 and cfg["lan_token"] == tok
    assert saved.get("lan_token") == tok
    tok2, generated2 = auth.ensure_lan_token(cfg)
    assert generated2 is False and tok2 == tok