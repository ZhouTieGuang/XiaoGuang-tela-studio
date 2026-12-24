# -*- coding: utf-8 -*-
"""阶段 0 回归：任务 payload 去密钥、生成流不覆盖并发编辑、归档删除查引用。"""
import json


def _sse_data(body: str):
    items = []
    for line in body.splitlines():
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        items.append("[DONE]" if raw == "[DONE]" else json.loads(raw))
    return items


def _stream_post(client, url, payload):
    with client.stream("POST", url, json=payload) as r:
        assert r.status_code == 200, r.read()
        body = "".join(r.iter_text())
    return _sse_data(body)


def _asset(code, name, picked=""):
    return {"code": code, "name": name, "status": "主要", "appears": "",
            "image_prompt": "少年剑客，白袍", "negative": "", "notes": "",
            "images": [], "picked": picked}


def test_job_cfg_snapshot_excludes_secrets(api_env):
    from studio.core.config import job_cfg_snapshot

    cfg = dict(api_env)
    cfg["api_key"] = "upstream-key"
    cfg["lan_token"] = "secret-token"
    cfg["llm"] = {"provider": "sensenova", "model": "m", "api_key": "llm-key"}
    snap = job_cfg_snapshot(cfg)
    assert "api_key" not in snap and "lan_token" not in snap and "llm" not in snap
    for k in ("paths", "image_provider", "archive_dir", "models"):
        assert k in snap
    # 深拷贝：后续改 cfg 不影响快照
    snap["paths"]["workspace"] = "X"
    assert cfg["paths"]["workspace"] != "X"


def test_image_submit_job_payload_and_api_have_no_secrets(api_env, client, monkeypatch):
    from studio.adapters.repos import state_repo
    from studio.runtime.scheduler import SCHEDULER

    cfg = api_env
    cfg["llm"] = {"provider": "mock", "model": "mock", "api_key": "llm-key-should-not-leak"}
    cfg["api_key"] = "upstream-key-should-not-leak"
    cfg["lan_token"] = "secret-token-should-not-leak"
    # 统一 Job 后 Tela 通道提交前会做模型准入检查；本用例只验证密钥不落库，走 ComfyUI 通道避免依赖 Tela
    cfg["image_provider"] = "comfyui"

    r = client.post("/api/v1/image-jobs", json={"prompt": "山间小屋", "owner": {"type": "gen"}})
    assert r.status_code in (200, 202), r.text
    job_id = r.json()["job_id"]
    assert job_id

    # 调度器内部存储的任务 payload：cfg 只剩白名单，不含任何密钥
    sched_jobs = SCHEDULER.list_jobs(limit=50)
    target = next(j for j in sched_jobs if j.get("legacy_id") == job_id or j.get("id") == job_id)
    cfg_in_payload = target.get("payload", {}).get("cfg", {})
    assert "api_key" not in cfg_in_payload and "lan_token" not in cfg_in_payload
    assert "llm" not in cfg_in_payload and "paths" in cfg_in_payload

    # GET /jobs 对外视图不带 payload
    r = client.get("/api/v1/jobs")
    assert r.status_code == 200
    assert all("payload" not in j for j in r.json()["jobs"])
    r = client.get("/api/v1/jobs/" + target["id"])
    assert r.status_code == 200 and "payload" not in r.json()["job"]

    # 事件表与 SSE 回放不落任何密钥
    events = state_repo.events_after(0, 1000)
    blob = json.dumps(events, ensure_ascii=False)
    assert "should-not-leak" not in blob
    for ev in events:
        if isinstance(ev, dict) and isinstance(ev.get("data"), dict) and isinstance(ev["data"].get("job"), dict):
            assert "payload" not in ev["data"]["job"]


def _prepare_scene(client):
    r = client.post("/api/v1/projects", json={"name": "P0覆盖测试"})
    assert r.status_code == 201
    pid = r.json()["active"]
    items = _stream_post(client, f"/api/v1/projects/{pid}/outline:stream", {"theme": "荆轲刺秦"})
    final = [x for x in items if isinstance(x, dict) and "outline" in x][-1]
    sid = final["scenes"][0]["id"]
    return pid, sid


def _advance_to_first_delta(gen):
    for ev in gen:
        if "delta" in ev:
            return ev
    raise AssertionError("generator produced no delta event")


def test_storyboard_stream_preserves_concurrent_asset_edits(api_env, client, monkeypatch):
    from studio.services import generation
    monkeypatch.setattr(generation.time, "sleep", lambda *_a, **_k: None)
    api_env["llm"] = {"provider": "mock", "model": "mock"}
    pid, sid = _prepare_scene(client)

    story = client.get(f"/api/v1/projects/{pid}/story").json()
    assets = {"characters": [_asset("C01", "荆轲")], "props": [], "scenes": []}
    r = client.patch(f"/api/v1/projects/{pid}/story",
                     json={"base_revision": story["revision"], "assets": assets})
    assert r.status_code == 200

    # 配置了已有资产 -> mock 不再追加新资产，专测「生成期间用户改已有资产」
    gen = generation.storyboard_stream_events(api_env, pid, sid, {})
    _advance_to_first_delta(gen)

    story = client.get(f"/api/v1/projects/{pid}/story").json()
    cur_assets = story["project"]["assets"]
    updated = _asset("C01", "荆轲（用户改名）", picked="img_user_pick")
    r = client.patch(f"/api/v1/projects/{pid}/story",
                     json={"base_revision": story["revision"],
                           "assets": {"characters": [updated], "props": [], "scenes": []}})
    assert r.status_code == 200

    rest = list(gen)
    assert any("shots" in e for e in rest if isinstance(e, dict)), rest
    assert not any("error" in e for e in rest if isinstance(e, dict))

    final = client.get(f"/api/v1/projects/{pid}/story").json()["project"]
    ch = {a["code"]: a for a in final["assets"]["characters"]}
    assert ch["C01"]["picked"] == "img_user_pick"
    assert ch["C01"]["name"] == "荆轲（用户改名）"


def test_storyboard_stream_merges_new_assets_without_losing_user_assets(api_env, client, monkeypatch):
    from studio.services import generation
    monkeypatch.setattr(generation.time, "sleep", lambda *_a, **_k: None)
    api_env["llm"] = {"provider": "mock", "model": "mock"}
    pid, sid = _prepare_scene(client)

    # 初始无资产 -> mock 会生成新资产/说话人；生成期间用户自己加资产与说话人
    gen = generation.storyboard_stream_events(api_env, pid, sid, {})
    _advance_to_first_delta(gen)

    story = client.get(f"/api/v1/projects/{pid}/story").json()
    r = client.patch(f"/api/v1/projects/{pid}/story",
                     json={"base_revision": story["revision"],
                           "speakers": [{"id": "S1", "name": "用户说话人"}],
                           "assets": {"characters": [_asset("U01", "用户角色")], "props": [], "scenes": []}})
    assert r.status_code == 200

    rest = list(gen)
    assert any("shots" in e for e in rest if isinstance(e, dict)), rest
    assert not any("error" in e for e in rest if isinstance(e, dict))

    final = client.get(f"/api/v1/projects/{pid}/story").json()["project"]
    codes = {a["code"] for a in final["assets"]["characters"]}
    assert "U01" in codes, codes            # 用户并发新增的资产保留
    assert "C01" in codes, codes            # LLM 新增的资产也合并进来
    spk = {s["id"]: s["name"] for s in final["speakers"]}
    assert spk.get("S1") == "用户说话人"      # 用户说话人未被 mock 覆盖
    assert "S2" in spk                       # mock 新增说话人已合并


def test_archive_delete_blocks_referenced(api_env, client):
    from studio.services.archive import archive_dir

    r = client.post("/api/v1/projects", json={"name": "归档引用"})
    pid = r.json()["active"]
    story = client.get(f"/api/v1/projects/{pid}/story").json()
    r = client.patch(f"/api/v1/projects/{pid}/story",
                     json={"base_revision": story["revision"],
                           "assets": {"characters": [_asset("C01", "甲", picked="vid_kept")],
                                      "props": [], "scenes": []}})
    assert r.status_code == 200

    d = archive_dir(api_env)
    mp4 = f"{d}/vid_kept.mp4"
    with open(mp4, "wb") as fh:
        fh.write(b"not-empty")

    r = client.delete("/api/v1/archive/vid_kept")
    assert r.status_code == 409 and r.json()["error"]["code"] == "in_use"
    assert __import__("os").path.isfile(mp4)

    # 解除引用后可删，并在 media 索引里登记 deleted_at
    from studio.adapters.repos import media_repo
    media_repo.upsert_video({"duration_s": 1.0, "owner": {}}, "vid_kept", mp4)
    story = client.get(f"/api/v1/projects/{pid}/story").json()
    r = client.patch(f"/api/v1/projects/{pid}/story",
                     json={"base_revision": story["revision"],
                           "assets": {"characters": [_asset("C01", "甲", picked="")],
                                      "props": [], "scenes": []}})
    assert r.status_code == 200
    r = client.delete("/api/v1/archive/vid_kept")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert not __import__("os").path.exists(mp4)
    assert media_repo.get("vid_kept")["deleted_at"]
    # 再删一次 404
    r = client.delete("/api/v1/archive/vid_kept")
    assert r.status_code == 404