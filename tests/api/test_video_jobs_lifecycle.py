# -*- coding: utf-8 -*-
"""视频任务生命周期修复：0s 耗时、历史自动回填、Proactor 断线日志过滤。"""
import json
import os
import time as _time
import types


def _make_project_with_shot(client, name="生命周期项目"):
    r = client.post("/api/v1/projects", json={"name": name})
    assert r.status_code == 201, r.text
    pid = r.json()["active"]
    r = client.patch(f"/api/v1/projects/{pid}/story", json={
        "base_revision": 1,
        "scenes": [{"id": "S01", "title": "第一场", "shots": [
            {"id": "SH01", "title": "镜一", "frames": 73, "prompt": "p"},
        ]}],
    })
    assert r.status_code == 200, r.text
    return pid, r.json()["revision"]


def _write_archive_video(cfg, jid, elapsed=100.0):
    from studio.services.archive import archive_dir
    d = archive_dir(cfg)
    with open(os.path.join(d, jid + ".mp4"), "wb") as fh:
        fh.write(b"fake-mp4")
    with open(os.path.join(d, jid + ".json"), "w", encoding="utf-8") as fh:
        json.dump({"elapsed": elapsed}, fh)


def test_video_stream_persists_terminal_elapsed(client, monkeypatch):
    from studio.services.jobs_store import jobs_load, jobs_upsert

    jid = "vidstream1234"
    jobs_upsert({"id": jid, "status": "in_progress", "progress": 5, "elapsed": 0.035,
                 "createdAt": int(_time.time()), "prompt": "p"})

    from studio.api.routers import jobs as jobs_router
    seq = iter([
        (200, {"id": jid, "status": "in_progress", "progress": 50}),
        (200, {"id": jid, "status": "completed", "progress": 100, "elapsed_s": 123.456}),
    ])
    monkeypatch.setattr(jobs_router, "_tela_video_get", lambda *_a, **_k: next(seq))
    monkeypatch.setattr(jobs_router, "time", types.SimpleNamespace(time=_time.time, sleep=lambda *_a, **_k: None))

    with client.stream("GET", f"/api/v1/video-jobs/{jid}/stream") as r:
        assert r.status_code == 200
        body = "".join(r.iter_text())
    assert "event: video.updated" in body

    got = next(j for j in jobs_load()["jobs"] if j["id"] == jid)
    assert got["status"] == "completed"
    assert got["progress"] == 100
    assert got["elapsed"] == 123.456


def test_reconcile_repairs_archived_elapsed_and_bound(api_env):
    from studio.services import jobs_store, video_jobs

    jid = "vidrepair1234"
    _write_archive_video(api_env, jid, elapsed=321.5)
    jobs_store.jobs_upsert({
        "id": jid, "status": "completed", "progress": 100, "elapsed": 0.035,
        "archived": False, "bound": False,
        "owner": {"type": "shot", "shot": "SH01", "project": "p_demo"},
    })
    video_jobs.JOBS_RECONCILE_STATE.update({"at": 0.0, "repaired": False})
    video_jobs.reconcile_video_jobs(api_env, "http://127.0.0.1:1", force=True)

    got = next(j for j in jobs_store.jobs_load()["jobs"] if j["id"] == jid)
    assert got["elapsed"] == 321.5
    assert got["archived"] is True
    assert got["bound"] is True


def test_patch_story_shot_media_marks_shot_jobs_handled(client):
    from studio.services.jobs_store import jobs_load, jobs_upsert

    pid, rev = _make_project_with_shot(client)
    vid = "vidhandled1234"
    r = client.patch(f"/api/v1/projects/{pid}/story", json={
        "base_revision": rev,
        "shot_media": {"SH01": {"videos": [vid], "picked": vid}},
    })
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]

    jobs_upsert({"id": vid, "status": "completed", "elapsed": 100, "owner": {
        "type": "shot", "shot": "SH01", "project": pid}})
    jobs_upsert({"id": "vidother1234", "status": "completed", "elapsed": 100, "owner": {
        "type": "shot", "shot": "SH01", "project": "p_other"}})

    r = client.patch(f"/api/v1/projects/{pid}/story", json={"base_revision": rev, "shot_media": {}})
    assert r.status_code == 200, r.text

    jobs = {j["id"]: j for j in jobs_load()["jobs"]}
    assert jobs[vid]["bound"] is True
    assert jobs["vidother1234"].get("bound") is not True


def test_auto_bind_requires_project_and_unbound_job(api_env, client):
    from studio.services.archive import auto_bind_archived_shot
    from studio.services.jobs_store import jobs_load, jobs_upsert
    from studio.services.story import load_story_project

    pid, _rev = _make_project_with_shot(client, "自动回填项目")
    d = os.path.join(api_env["paths"]["workspace"], "media", "videos")
    os.makedirs(d, exist_ok=True)

    # 已处理过的任务不再回填
    v_bound = "vidbound1234"
    _write_archive_video(api_env, v_bound)
    jobs_upsert({"id": v_bound, "status": "completed", "archived": True, "bound": True,
                 "owner": {"type": "shot", "shot": "SH01", "project": pid}})
    auto_bind_archived_shot(api_env, v_bound)
    assert not (load_story_project(pid).get("shot_media") or {}).get("SH01")

    # 缺 project 的旧任务不回填到当前项目
    v_legacy = "vidlegacy1234"
    _write_archive_video(api_env, v_legacy)
    jobs_upsert({"id": v_legacy, "status": "completed", "bound": False,
                 "owner": {"type": "shot", "shot": "SH01"}})
    auto_bind_archived_shot(api_env, v_legacy)
    assert not (load_story_project(pid).get("shot_media") or {}).get("SH01")

    # 正常的新任务仍自动回填，并写回 bound
    v_new = "vidnew1234"
    _write_archive_video(api_env, v_new)
    jobs_upsert({"id": v_new, "status": "completed", "archived": True, "bound": False,
                 "owner": {"type": "shot", "shot": "SH01", "project": pid}})
    auto_bind_archived_shot(api_env, v_new)
    media = (load_story_project(pid).get("shot_media") or {}).get("SH01") or {}
    assert media.get("picked") == v_new
    got = next(j for j in jobs_load()["jobs"] if j["id"] == v_new)
    assert got["bound"] is True


def test_legacy_auto_bind_cannot_override_cleared_shot_but_manual_pick_can(api_env, client):
    from studio.services.archive import archive_dir
    from studio.services.jobs_store import jobs_upsert

    pid, rev = _make_project_with_shot(client, "旧客户端保护")
    vid = "vidguard1234"
    _write_archive_video(api_env, vid)
    jobs_upsert({"id": vid, "status": "completed", "elapsed": 100, "archived": True, "bound": True,
                 "owner": {"type": "shot", "shot": "SH01", "project": pid}})

    # 模拟旧页面自动回填（无 manual）到已清空的分镜：忽略，不写回
    r = client.post(f"/api/v1/projects/{pid}/shots/SH01/bind", json={"vid": vid, "make_picked": True})
    assert r.status_code == 200, r.text
    assert r.json().get("ignored") is True
    r = client.get(f"/api/v1/projects/{pid}/story")
    assert not (r.json()["project"].get("shot_media") or {}).get("SH01")

    # 用户手动从归档换片带 manual=True：允许绑定
    r = client.post(f"/api/v1/projects/{pid}/shots/SH01/bind",
                    json={"vid": vid, "make_picked": True, "manual": True})
    assert r.status_code == 200, r.text
    assert r.json()["media"]["picked"] == vid


def test_proactor_reset_filter_ignores_only_connection_lost():
    from studio.api.app import install_proactor_reset_filter

    class Loop:
        def __init__(self):
            self.handler = None
            self.calls = []

        def get_exception_handler(self):
            return lambda lp, ctx: self.calls.append(("prev", ctx))

        def set_exception_handler(self, handler):
            self.handler = handler

        def default_exception_handler(self, ctx):
            self.calls.append(("default", ctx))

    class Handle:
        def __repr__(self):
            return "<Handle _ProactorBasePipeTransport._call_connection_lost()>"

    loop = Loop()
    install_proactor_reset_filter(loop)
    loop.handler(loop, {"exception": ConnectionResetError(10054, "reset"), "handle": Handle()})
    assert loop.calls == []

    loop.handler(loop, {"exception": RuntimeError("boom"), "handle": Handle()})
    assert len(loop.calls) == 1 and loop.calls[0][0] == "prev"