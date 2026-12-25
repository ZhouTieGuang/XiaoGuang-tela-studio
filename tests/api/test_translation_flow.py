# -*- coding: utf-8 -*-
"""英文发送链路：提交模型前强制翻译、任务保留中文源稿、预览接口。"""
import json


def test_video_submit_translates_to_english_and_keeps_zh_source(api_env, client, monkeypatch):
    from studio.runtime.scheduler import SCHEDULER
    from studio.services import video_gen

    monkeypatch.setattr(video_gen, "served_mode_error", lambda *a, **k: "")
    monkeypatch.setattr(video_gen, "translate_video_prompt", lambda cfg, prompt, **kw: {
        "prompt_zh": prompt, "prompt_en": "English send prompt.", "has_first_frame": False,
        "tail_slot": 0, "structured": False, "cached": 0, "translated": 1, "mock": False,
    })
    r = client.post("/api/v1/video-jobs", json={
        "prompt": "中文视频提示词", "frames": 73, "size": "1024x576", "owner": {"type": "gen"},
    })
    assert r.status_code == 202, r.text
    jid = r.json()["job_id"]
    sched = next(j for j in SCHEDULER.list_jobs(kind="video.generate", limit=100) if j.get("id") == jid)
    assert sched["payload"]["prompt"] == "English send prompt."
    assert sched["payload"]["prompt_zh"] == "中文视频提示词"
    listed = next(j for j in client.get("/api/v1/video-jobs").json()["jobs"] if j["id"] == jid)
    # 任务列表显示中文源稿，同时保留实际发送的英文稿
    assert listed["prompt"] == "中文视频提示词"
    assert listed["prompt_en"] == "English send prompt."
    client.post(f"/api/v1/jobs/{jid}/cancel", json={})


def test_image_submit_translates_to_english_and_keeps_zh_source(api_env, client, monkeypatch):
    from studio.runtime.scheduler import SCHEDULER
    from studio.services import image_gen

    api_env["image_provider"] = "comfyui"
    monkeypatch.setattr(image_gen, "translate_image_prompt", lambda cfg, prompt, **kw: {
        "prompt_zh": prompt, "prompt_en": "English image prompt.", "cached": 0,
        "translated": 1, "mock": False, "dropped_aspect": [],
    })
    r = client.post("/api/v1/image-jobs", json={"prompt": "中文生图提示词", "owner": {"type": "gen"}})
    assert r.status_code == 202, r.text
    jid = r.json()["job_id"]
    sched = next(j for j in SCHEDULER.list_jobs(kind="image.generate", limit=100)
                 if str((j.get("payload") or {}).get("legacy_id") or "") == jid or j.get("id") == jid)
    assert sched["payload"]["prompt"] == "English image prompt."
    assert sched["payload"]["prompt_zh"] == "中文生图提示词"
    mine = next(j for j in client.get("/api/v1/image-jobs").json()["jobs"] if j["id"] == jid)
    assert mine["prompt"] == "中文生图提示词"
    assert mine["prompt_en"] == "English image prompt."
    client.post(f"/api/v1/image-jobs/{jid}/cancel", json={})


def test_translate_preview_endpoint_and_missing_key(api_env, client, monkeypatch):
    import studio.api.routers.translate as tr_router

    monkeypatch.setattr(tr_router, "translate_video_prompt", lambda cfg, prompt, **kw: {
        "prompt_zh": prompt, "prompt_en": "English preview.", "has_first_frame": bool(kw.get("has_first_frame")),
        "tail_slot": int(kw.get("tail_slot") or 0), "structured": True, "cached": 2,
        "translated": 1, "mock": False,
    })
    r = client.post("/api/v1/translate/preview", json={
        "kind": "video", "prompt": "中文六段稿",
        "owner": {"type": "shot", "shot": "SH01", "project": "p1"}, "has_first_frame": True,
    })
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] and d["prompt_en"] == "English preview." and d["cached"] == 2 and d["tail_slot"] == 0

    # 非 mock 且没配 key：不静默发中文，直接返回 translation_failed
    api_env["llm"] = {"provider": "custom", "model": "t", "base_url": "http://example.invalid", "api_key": ""}
    r = client.post("/api/v1/translate/preview", json={"kind": "image", "prompt": "山间小屋"})
    assert r.status_code == 502, r.text
    assert r.json()["error"]["code"] == "translation_failed"