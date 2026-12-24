# -*- coding: utf-8 -*-
"""P4 前端迁移配套端点测试：视频任务流、生图任务事件、归档/合成响应形状。"""
import json


def test_story_get_has_revision_and_updated_at(client):
    r = client.post("/api/v1/projects", json={"name": "Rev项目"})
    pid = r.json()["active"]
    r = client.get(f"/api/v1/projects/{pid}/story")
    assert r.status_code == 200
    d = r.json()
    assert d.get("revision") == 1 and d.get("updated_at") is not None
    assert d["project"]["revision"] == 1


def test_settings_and_llm_post_aliases(client):
    r = client.post("/api/v1/settings", json={"active_mode": "image"})
    assert r.status_code == 200 and r.json()["config"]["active_mode"] == "image"
    r = client.post("/api/v1/llm", json={"temperature": 0.5})
    assert r.status_code == 200 and "provider" in r.json()


def test_video_jobs_sync_and_sse_stream(api_env, client, monkeypatch):
    from studio.services.jobs_store import jobs_upsert
    jobs_upsert({"id": "vid123456", "prompt": "p", "status": "completed", "createdAt": 1})
    # PUT /video-jobs（前端整表回写）已随统一 Job 移除：任务记录只由服务端调度器维护
    r = client.put("/api/v1/video-jobs", json={"jobs": []})
    assert r.status_code in (404, 405)
    r = client.get("/api/v1/video-jobs")
    assert r.status_code == 200 and any(j["id"] == "vid123456" for j in r.json()["jobs"])

    from studio.api.routers import jobs as jobs_router
    seq = iter([
        (200, {"id": "vid123456", "status": "in_progress", "progress": 50, "preview_available": False}),
        (200, {"id": "vid123456", "status": "completed", "progress": 100, "elapsed_s": 1.2}),
    ])
    calls = {"n": 0}

    def fake_get(tela_url, cfg, jid):
        calls["n"] += 1
        try:
            return next(seq)
        except StopIteration:
            return 200, {"id": jid, "status": "completed", "progress": 100}

    monkeypatch.setattr(jobs_router, "_tela_video_get", fake_get)
    import time as _time
    import types
    monkeypatch.setattr(jobs_router, "time", types.SimpleNamespace(time=_time.time, sleep=lambda *_a, **_k: None))
    with client.stream("GET", "/api/v1/video-jobs/vid123456/stream") as r:
        assert r.status_code == 200
        body = "".join(r.iter_text())
    assert "event: video.updated" in body
    datas = [json.loads(line[5:].strip()) for line in body.splitlines() if line.startswith("data:")]
    assert datas[0]["status"] == "in_progress" and datas[-1]["status"] == "completed"
    assert calls["n"] == 2

    # 404 走 video.error 终态
    monkeypatch.setattr(jobs_router, "_tela_video_get", lambda *_a, **_k: (404, {}))
    with client.stream("GET", "/api/v1/video-jobs/gonejob/stream") as r:
        body = "".join(r.iter_text())
    assert "event: video.error" in body and "404" in body


def test_image_jobs_route_and_event(api_env, client, monkeypatch):
    from studio.services import image_gen as ig
    job = {"id": "gi_test1234", "kind": "image", "status": "running", "progress": 2, "stage": "已提交",
           "createdAt": 1, "updatedAt": 1, "owner": {"type": "gen"}, "prompt": "p", "size": "1024x1024"}

    def fake_submit(cfg, tela_url, body):
        if not body.get("prompt"):
            return 400, {"ok": False, "error": "prompt 不能为空"}
        return 200, {"ok": True, "job": job, "provider": "tela"}

    monkeypatch.setattr(ig, "gen_image_submit", fake_submit)
    r = client.post("/api/v1/image-jobs", json={"prompt": "p"})
    assert r.status_code == 202 and r.json()["job_id"] == "gi_test1234"
    r = client.get("/api/v1/image-jobs")
    assert r.status_code == 200
    r = client.post("/api/v1/image-jobs", json={})
    assert r.status_code == 400 and r.json()["error"]["code"] == "image_job_rejected"

    # 统一 Job 后不再有 legacy 生图记录：image.updated 事件由 job.updated(image.generate) 附带的投影生成
    from studio.api.routers.jobs import image_event_for_job_update
    from studio.runtime.scheduler import SCHEDULER
    fake = {"id": "job_x123456", "kind": "image.generate", "status": "running", "progress": 30, "stage": "出图中",
            "payload": {"legacy_id": "gi_test1234", "owner": {"type": "gen"}, "prompt": "p", "size": "1024x1024",
                        "provider": "tela", "model": "m"}}
    monkeypatch.setattr(SCHEDULER, "get_job", lambda jid: fake if jid == "job_x123456" else None)
    extra = image_event_for_job_update({"type": "job.updated", "at": 1.0,
                                         "data": {"job": {"id": "job_x123456", "kind": "image.generate"}}})
    assert extra and extra["type"] == "image.updated"
    assert extra["data"]["job"]["id"] == "gi_test1234" and extra["data"]["job"]["progress"] == 30
    assert extra["data"]["job"]["status"] == "running"
    assert image_event_for_job_update({"type": "job.updated", "data": {"job": {"id": "j", "kind": "video.generate"}}}) is None


def test_image_file_variant_jpg_returns_image_not_sidecar(api_env, client):
    from studio.services.image_store import image_save
    raw_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nG0AAAAASUVORK5CYII="
    image_save(api_env, {"id": "img_test1234", "data": "data:image/png;base64," + raw_b64, "prompt": "p"})
    r = client.get("/api/v1/images/img_test1234/file?variant=jpg&t=123")
    assert r.status_code == 200
    assert r.content.startswith(b"\x89PNG\r\n\x1a\n")
    r2 = client.get("/api/v1/images/img_test1234/file?variant=jpg")
    assert r2.content == r.content


def test_compose_and_archive_response_shape(client):
    r = client.post("/api/v1/projects", json={"name": "合成项目"})
    pid = r.json()["active"]
    r = client.get(f"/api/v1/projects/{pid}/compose")
    assert r.status_code == 200
    d = r.json()
    assert d["project_id"] == pid and d["scope"] == "all"
    assert "shots" in d and "state" in d and d["state"]["status"] in ("idle", "")
    r = client.delete(f"/api/v1/projects/{pid}/compose")
    assert r.status_code == 200 and "state" in r.json()
    r = client.get("/api/v1/archive")
    assert r.status_code == 200
    d = r.json()
    assert isinstance(d.get("archive"), list) and d.get("data") == d.get("archive")