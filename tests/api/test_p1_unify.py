# -*- coding: utf-8 -*-
"""阶段 1：统一 Job / 唯一准入 的契约测试。

- 交互式视频提交走调度器（video.generate）：任务 id 为调度 id、参考图不进 payload、取消会清理内存参考图；
- 视频 worker：GPU 租约下提交 Tela → 轮询 → 归档（用统一 id + tela_id）→ 自动回填；取消时等上游终态再退出；
- 生图任务单记录：只存在调度器一种记录、legacy IMAGE_JOBS 不写入、同资产幂等复用、不再有“已有图片正在生成”409；
- 切换模型 / 重启 tela 必须拿到 GPU 独占租约，否则 409 gpu_busy 且不改配置。
"""
import json
import threading
import time
import types

import pytest


class _Ctx:
    def __init__(self):
        self.cancel_event = threading.Event()
        self.updates = []

    def update(self, progress=None, stage=None):
        self.updates.append((progress, stage))
        return True

    def check_cancelled(self):
        from studio.runtime.scheduler import JobCancelled
        if self.cancel_event.is_set():
            raise JobCancelled("任务已取消")


def _video_job(job_id: str, ref_key: str, pid: str = "p1", shot: str = "SH01") -> dict:
    return {
        "id": job_id, "kind": "video.generate", "status": "running",
        "payload": {
            "prompt": "镜头推近", "frames": 73, "size": "1024x576", "seed": None, "model": "",
            "options": [], "preview": True, "ref_count": 1, "has_first_frame": False,
            "ref_key": ref_key, "tela_url": "http://127.0.0.1:9", "cfg": {},
            "owner": {"type": "shot", "shot": shot, "project": pid},
        },
    }


def test_video_submit_uses_scheduler_and_hides_refs(api_env, client, monkeypatch):
    from studio.runtime.scheduler import SCHEDULER
    from studio.services import video_gen

    monkeypatch.setattr(video_gen, "served_mode_error", lambda *a, **k: "")
    img = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nG0AAAAASUVORK5CYII="
    r = client.post("/api/v1/video-jobs", json={
        "prompt": "镜头推近", "refs": [{"data": img, "size": "match"}], "frames": 73, "size": "1024x576",
        "owner": {"type": "shot", "shot": "sh01", "project": "p1"},
    })
    assert r.status_code == 202, r.text
    d = r.json()
    jid = d["job_id"]
    assert jid.startswith("job_")
    job = d["job"]
    assert job["id"] == jid and job["status"] == "queued" and job["frames"] == 73
    assert job["owner"] == {"type": "shot", "shot": "SH01", "project": "p1"}
    assert job["first_frame"] is False

    # 调度任务 payload：不含 base64 参考图，只带 ref_key；参考图在进程内内存里
    sched = next(j for j in SCHEDULER.list_jobs(kind="video.generate", limit=100) if j.get("id") == jid)
    assert "refs" not in sched["payload"] and "first_frame" not in sched["payload"]
    assert "data:image" not in json.dumps(sched["payload"], ensure_ascii=False)
    ref_key = sched["payload"]["ref_key"]
    assert video_gen.VIDEO_REFS[ref_key]["refs"][0]["data"].startswith("data:image/")
    # 配置快照走白名单
    assert "api_key" not in sched["payload"]["cfg"] and "lan_token" not in sched["payload"]["cfg"]

    # GET /video-jobs / GET /jobs 都能看到同一条任务，且对外视图不带 payload / 参考图
    r = client.get("/api/v1/video-jobs")
    listed = next(j for j in r.json()["jobs"] if j["id"] == jid)
    assert listed["prompt"] == "镜头推近" and listed["status"] == "queued"
    r = client.get("/api/v1/jobs")
    gj = next(j for j in r.json()["jobs"] if j["id"] == jid)
    assert gj["kind"] == "video.generate" and "payload" not in gj
    assert "data:image" not in r.text

    # 取消：调度器取消队列里的任务，on_cancel 钩子清理内存参考图；SSE 投影出 cancelled 终态
    r = client.post(f"/api/v1/jobs/{jid}/cancel", json={})
    assert r.status_code == 200 and r.json()["job"]["status"] == "cancelled"
    assert ref_key not in video_gen.VIDEO_REFS
    with client.stream("GET", f"/api/v1/video-jobs/{jid}/stream") as sr:
        body = "".join(sr.iter_text())
    assert "event: video.updated" in body
    datas = [json.loads(line[5:].strip()) for line in body.splitlines() if line.startswith("data:")]
    assert datas and datas[0]["id"] == jid and datas[0]["status"] == "cancelled"


def test_video_submit_rejects_wrong_mode(api_env, client, monkeypatch):
    from studio.services import video_gen
    monkeypatch.setattr(video_gen, "served_mode_error",
                        lambda cfg, url, want: "当前加载的是图片模型，请先切换到视频模型")
    r = client.post("/api/v1/video-jobs", json={"prompt": "x"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "model_mismatch"
    r = client.post("/api/v1/video-jobs", json={"prompt": "  "})
    assert r.status_code == 400


def test_served_mode_error(monkeypatch):
    from studio.services import tela_process
    monkeypatch.setattr(tela_process, "served_info", lambda cfg, url: None)
    assert "未就绪" in tela_process.served_mode_error({}, "http://x", "video")
    monkeypatch.setattr(tela_process, "served_info",
                        lambda cfg, url: {"mode": "image", "checkpoint": "ideogram4.6.safetensors"})
    assert "图片模型" in tela_process.served_mode_error({}, "http://x", "video")
    assert "视频模型" in tela_process.served_mode_error({}, "http://x", "video")
    assert tela_process.served_mode_error({}, "http://x", "image") == ""


def test_video_worker_archives_under_job_id_and_releases_lease(api_env, monkeypatch):
    from studio.runtime.gpu import GPU_ARBITER
    from studio.runtime.scheduler import SCHEDULER
    from studio.services import video_gen

    monkeypatch.setattr(video_gen, "served_mode_error", lambda *a, **k: "")
    calls = {"post": None, "get": 0, "archive": [], "meta": [], "bind": []}

    def fake_http(url, method, path, body=None, headers=None, timeout=600):
        if method == "POST" and path == "/v1/videos":
            calls["post"] = body
            return 202, json.dumps({"id": "tela_v1", "status": "queued", "model": "h3.safetensors",
                                    "size": "1024x576", "frames": 73, "seed": 7, "created_at": 100}).encode()
        if method == "GET" and path == "/v1/videos/tela_v1":
            calls["get"] += 1
            return 200, json.dumps({"id": "tela_v1", "status": "completed", "progress": 100,
                                    "elapsed_s": 4.5, "size": "1024x576", "frames": 73, "seed": 7,
                                    "model": "h3.safetensors"}).encode()
        raise AssertionError("unexpected %s %s" % (method, path))

    def fake_archive(cfg, jid, tela_url, tela_id=""):
        calls["archive"].append((jid, tela_id))
        return {"ok": True, "size": 123}

    monkeypatch.setattr(video_gen, "_tela_http_json", fake_http)
    monkeypatch.setattr(video_gen, "archive_fetch", fake_archive)
    monkeypatch.setattr(video_gen, "archive_save_meta", lambda cfg, jid, meta: calls["meta"].append((jid, meta)))
    monkeypatch.setattr(video_gen, "auto_bind_archived_shot",
                        lambda cfg, jid, owner=None: calls["bind"].append((jid, owner)) or True)
    monkeypatch.setattr(video_gen, "time", types.SimpleNamespace(time=time.time, sleep=lambda *_: None))
    monkeypatch.setattr(video_gen, "tela_id_for_job", lambda jid: "tela_v1")

    ref_key = "ref_test_v1"
    video_gen.VIDEO_REFS[ref_key] = {"refs": [{"data": "data:image/png;base64,AA==", "size": "match"}],
                                     "first_frame": ""}
    job = _video_job("job_vidtest1", ref_key)
    ctx = _Ctx()
    try:
        res = video_gen.run_video_job(job, ctx)
    finally:
        video_gen.VIDEO_REFS.pop(ref_key, None)
    assert res["video_id"] == "job_vidtest1" and res["tela_id"] == "tela_v1"
    assert res["archived"] is True and res["bound"] is True and res["elapsed"] == 4.5
    # 提交 Tela 时带上参考图（取自内存），但上游 id 不回写为任务 id
    assert calls["post"]["refs"][0]["data"].startswith("data:image/")
    assert calls["get"] == 1
    # 归档用统一任务 id 落盘，用 tela_id 去上游拉内容
    assert calls["archive"] == [("job_vidtest1", "tela_v1")]
    assert calls["meta"][0][0] == "job_vidtest1" and calls["meta"][0][1]["tela_id"] == "tela_v1"
    assert calls["meta"][0][1]["upstream"]["id"] == "tela_v1"
    # 自动回填带 owner（不依赖 legacy jobs_store）
    assert calls["bind"] == [("job_vidtest1", {"type": "shot", "shot": "SH01", "project": "p1"})]
    # 租约已释放、内存映射与参考图清理干净
    assert GPU_ARBITER.status()["busy"] is False
    assert ref_key not in video_gen.VIDEO_REFS
    assert "job_vidtest1" not in video_gen.VIDEO_TELA_IDS
    # 投影：完成态视频任务字段齐全
    pub = video_gen.video_job_public(dict(job, status="succeeded", progress=100, result=res))
    assert pub["status"] == "completed" and pub["archived"] is True and pub["bound"] is True
    assert pub["elapsed"] == 4.5 and pub["size"] == "1024x576" and pub["frames"] == 73
    # 归档看门狗跳过由统一任务接管的 Tela id
    monkeypatch.setattr(SCHEDULER, "list_jobs", lambda **kw: [dict(job, status="succeeded", result=res)])
    assert video_gen.tela_id_managed("tela_v1") is True
    assert video_gen.tela_id_managed("tela_other") is False


def test_video_worker_cancel_waits_upstream_terminal_with_lease(api_env, monkeypatch):
    from studio.runtime.gpu import GPU_ARBITER
    from studio.runtime.scheduler import JobCancelled
    from studio.services import video_gen

    monkeypatch.setattr(video_gen, "served_mode_error", lambda *a, **k: "")
    archived = []

    def fake_http(url, method, path, body=None, headers=None, timeout=600):
        if method == "POST":
            return 202, json.dumps({"id": "tela_c1", "status": "queued"}).encode()
        if method == "DELETE":
            return 405, b'{"error":{"message":"cancel not supported"}}'
        if calls["get"] == 1:
            ctx.cancel_event.set()  # 轮询期间用户点了取消
            return 200, json.dumps({"id": "tela_c1", "status": "in_progress", "progress": 30}).encode()
        return 200, json.dumps({"id": "tela_c1", "status": "completed", "elapsed_s": 2.0}).encode()

    calls = {"get": 0, "delete": 0}

    def fake_http_counted(url, method, path, body=None, headers=None, timeout=600):
        if method == "GET":
            calls["get"] += 1
        if method == "DELETE":
            calls["delete"] += 1
        return fake_http(url, method, path, body, headers, timeout)

    def fake_archive(cfg, jid, tela_url, tela_id=""):
        archived.append((jid, tela_id, GPU_ARBITER.status()["busy"]))
        return {"ok": True, "size": 1}

    monkeypatch.setattr(video_gen, "_tela_http_json", fake_http_counted)
    monkeypatch.setattr(video_gen, "archive_fetch", fake_archive)
    monkeypatch.setattr(video_gen, "archive_save_meta", lambda *a, **k: None)
    monkeypatch.setattr(video_gen, "auto_bind_archived_shot", lambda *a, **k: False)
    monkeypatch.setattr(video_gen, "_publish_media_created", lambda *a, **k: None)
    monkeypatch.setattr(video_gen, "time", types.SimpleNamespace(time=time.time, sleep=lambda *_: None))

    ref_key = "ref_test_c1"
    ctx = _Ctx()
    try:
        with pytest.raises(JobCancelled):
            video_gen.run_video_job(_video_job("job_vidcancel", ref_key), ctx)
    finally:
        video_gen.VIDEO_REFS.pop(ref_key, None)
    assert calls["delete"] == 1 and calls["get"] == 2
    # 取消后仍等上游跑到终态并完成归档（期间一直持租约，避免另一个任务并发进 GPU）
    assert archived == [("job_vidcancel", "tela_c1", True)]
    assert GPU_ARBITER.status()["busy"] is False


def test_image_job_single_record_dedupe_and_no_global_409(api_env, client):
    from studio.adapters.repos.job_repo import IMAGE_JOBS
    from studio.runtime.gpu import GPU_ARBITER
    from studio.runtime.scheduler import SCHEDULER

    api_env["image_provider"] = "comfyui"
    r = client.post("/api/v1/projects", json={"name": "P1生图项目"})
    pid = r.json()["active"]
    body = {"prompt": "红色披风", "owner": {"type": "asset", "code": "C01", "project": pid}}
    r1 = client.post("/api/v1/image-jobs", json=body)
    assert r1.status_code == 202, r1.text
    j1 = r1.json()
    job_id = j1["job_id"]
    assert job_id and not j1.get("reused")
    # 同资产重复提交：调度器幂等命中，返回同一条任务
    r2 = client.post("/api/v1/image-jobs", json=body)
    assert r2.status_code == 202 and r2.json()["reused"] is True and r2.json()["job_id"] == job_id
    # 其它任务提交不再被“已有图片正在生成”409 拦住（统一排队）
    r3 = client.post("/api/v1/image-jobs", json={"prompt": "山间小屋", "owner": {"type": "gen"}})
    assert r3.status_code == 202 and r3.json()["job_id"] != job_id

    # 唯一记录在调度器：legacy IMAGE_JOBS 表没有写入任何新记录
    rows = IMAGE_JOBS.list()
    assert all(x.get("id") != job_id for x in rows)
    sched = [j for j in SCHEDULER.list_jobs(kind="image.generate", limit=100)
             if str((j.get("payload") or {}).get("legacy_id") or "") in (job_id, r3.json()["job_id"])]
    assert len(sched) >= 2
    # 列表接口从调度器投影
    listed = client.get("/api/v1/image-jobs").json()["jobs"]
    mine = next(j for j in listed if j["id"] == job_id)
    assert mine["status"] == "running" and mine["owner"]["code"] == "C01" and mine["provider"] == "comfyui"

    # 取消排队任务
    rc = client.post(f"/api/v1/image-jobs/{job_id}/cancel", json={})
    assert rc.status_code == 200 and rc.json()["job"]["status"] == "cancelled"
    mine = next(j for j in client.get("/api/v1/image-jobs").json()["jobs"] if j["id"] == job_id)
    assert mine["status"] == "failed" and mine["error"] == "任务已取消"


def test_validate_endpoint_wires_structural_validator(api_env, client):
    from studio.services.story import mutate_project
    r = client.post("/api/v1/projects", json={"name": "P1校验项目"})
    pid = r.json()["active"]
    r = client.get(f"/api/v1/projects/{pid}/validate")
    assert r.status_code == 200
    v = r.json()["validation"]
    assert v["ok"] is True and v["errors"] == [] and isinstance(v.get("warnings"), list)

    def _bad(proj):
        proj["scenes"] = [{"id": "S01", "shots": [
            {"id": "SH01", "frames": 100, "refs": [{"slot": 1, "asset": "C99"}], "prompt": "p"},
        ]}]
        return proj
    mutate_project(pid, _bad)
    v = client.get(f"/api/v1/projects/{pid}/validate").json()["validation"]
    assert v["ok"] is False
    assert any("C99" in e for e in v["errors"]), v["errors"]
    assert any(("frames" in e or "帧" in e or "网格" in e) for e in v["errors"]), v["errors"]
    assert client.get("/api/v1/projects/no_such_pid/validate").status_code == 404


def test_switch_model_and_restart_require_gpu_lease(api_env, client):
    from studio.runtime.gpu import GPU_ARBITER, GpuBusy

    before = api_env.get("active_mode")
    with GPU_ARBITER.try_lease("gpu:tela:video", holder="test-holder"):
        with pytest.raises(GpuBusy) as ei:
            with GPU_ARBITER.try_lease("gpu:switch", holder="other"):
                pass
    assert ei.value.kind == "gpu:tela:video"

    with GPU_ARBITER.try_lease("gpu:tela:video", holder="test-holder2"):
        r = client.post("/api/v1/runtime/switch-model", json={"mode": "image"})
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "gpu_busy"
        r = client.post("/api/v1/runtime/restart", json={})
        assert r.status_code == 409 and r.json()["error"]["code"] == "gpu_busy"
        # 被拒的切换不得改配置
        assert client.get("/api/v1/settings").json()["config"].get("active_mode") == before
    assert GPU_ARBITER.status()["busy"] is False