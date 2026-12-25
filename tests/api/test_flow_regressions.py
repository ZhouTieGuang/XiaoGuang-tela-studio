# -*- coding: utf-8 -*-
"""全流程实测确认的回归测试：
1) 故事页改画幅 PUT/PATCH /story 不再 NameError 500；
2) 分镜流「上一场最后一镜结束状态」取紧邻前一场而非全片末镜；
3) 重生成中间场次分镜时全局镜号顺序重排、shot.scene 对齐所在场、未重生成场次的 shot_media 与 prev_tail 正确迁移；
4) 场次移动/删除后重编号保存时 validation 不串场。
"""
import json

from studio.domain.storyboard.normalize import is_prev_tail_ref


def _sse_json_items(body: str):
    out = []
    for line in body.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            if raw and raw != "[DONE]":
                out.append(json.loads(raw))
    return out


def _stream_post(client, url, payload):
    with client.stream("POST", url, json=payload) as r:
        assert r.status_code == 200, r.read()
        body = "".join(r.iter_text())
    return _sse_json_items(body)


def _final(items, key):
    return [x for x in items if isinstance(x, dict) and key in x][-1]


def _proj_from(resp):
    d = resp.json()
    return d.get("project", d)


def test_story_patch_aspect_persists_without_500(api_env, client):
    r = client.post("/api/v1/projects", json={"name": "画幅回归测试", "aspect": "16:9"})
    assert r.status_code == 201, r.text
    pid = r.json()["active"]

    r = client.put(f"/api/v1/projects/{pid}/story", json={"aspect": "4:3"})
    assert r.status_code == 200, r.text
    assert _proj_from(r)["aspect"] == "4:3"

    r = client.patch(f"/api/v1/projects/{pid}/story", json={"aspect": "9:16"})
    assert r.status_code == 200, r.text
    assert _proj_from(r)["aspect"] == "9:16"

    proj = client.get(f"/api/v1/projects/{pid}/story").json()["project"]
    assert proj["aspect"] == "9:16"


def test_scene_prev_end_state_uses_adjacent_scene_only(api_env, client, monkeypatch):
    from studio.services import generation

    proj = {
        "scenes": [
            {"id": "S01", "title": "第一场", "shots": [{"id": "SH01", "end_state": "S01的结尾状态"}]},
            {"id": "S02", "title": "第二场", "shots": []},
            {"id": "S03", "title": "第三场", "shots": [{"id": "SH09", "end_state": "S03后续场的结尾状态"}]},
        ]
    }
    # S02 紧邻前一场 S01 有镜头 -> 取 S01
    assert generation._scene_prev_end_state(proj, proj["scenes"][1]) == "S01的结尾状态"
    # S03 紧邻前一场 S02 还没分镜 -> 明确提示前一场未生成，不能拿 S01 或自己末镜
    txt_s03 = generation._scene_prev_end_state(proj, proj["scenes"][2])
    assert "S02" in txt_s03 and "S01的结尾状态" not in txt_s03
    # S01 是第一场 -> 自由开场
    assert "第一场" in generation._scene_prev_end_state(proj, proj["scenes"][0])


def test_storyboard_stream_prompt_context_uses_prev_scene(api_env, client, monkeypatch):
    from studio.services import generation

    api_env["llm"] = {"provider": "mock", "model": "mock"}
    monkeypatch.setattr(generation.time, "sleep", lambda *_a, **_k: None)

    r = client.post("/api/v1/projects", json={"name": "上下文测试", "theme": "测试"})
    pid = r.json()["active"]
    items = _stream_post(client, f"/api/v1/projects/{pid}/outline:stream", {"theme": "测试"})
    scenes = _final(items, "scenes")["scenes"]
    assert len(scenes) >= 3
    for sc in scenes:
        sc["script"] = "本场剧本：%s" % sc["id"]
    scenes[0]["shots"] = [{"id": "SH01", "end_state": "第一场的独有结束状态", "scene": "S01"}]
    scenes[2]["shots"] = [{"id": "SH50", "end_state": "第三场的独有结束状态", "scene": "S03"}]
    r = client.put(f"/api/v1/projects/{pid}/story", json={"scenes": scenes})
    assert r.status_code == 200, r.text

    captured = {}

    def fake_stream(c, messages, *args, **kwargs):
        captured["user"] = messages[-1]["content"]
        payload = {
            "shots": [{
                "id": "SH01", "scene": "S99", "title": "测试镜", "frames": 107,
                "refs": [], "dialogue": [],
                "prompt": "summary:\n[reference generation] 测试。\n\ndetailed_description:\n[Shot 1] 【开头状态】画面中：无人。0.5s 空镜。\n【物理反馈】无。\n【结束状态】画面无字幕、无水印。\n\noverall_soundscape:\n风声。\n\nnon_diegetic_music: N/A",
                "start_state": "画面中：无人。", "end_state": "空镜。",
            }],
            "assets": {}, "speakers": [],
        }
        yield {"delta": json.dumps(payload, ensure_ascii=False)}

    monkeypatch.setattr(generation, "llm_stream_events", fake_stream)
    monkeypatch.setattr(generation, "llm_cfg", lambda cfg: {"provider": "custom_fake", "reasoning_effort": "high"})

    # 生成第 2 场（S02），此时第 3 场（S03）已有结束状态，S01 也有结束状态
    _stream_post(client, f"/api/v1/projects/{pid}/scenes/S02/storyboard:stream", {})
    assert "第一场的独有结束状态" in captured["user"]
    assert "第三场的独有结束状态" not in captured["user"]


def test_regenerate_middle_scene_renumbers_and_migrates_media(api_env, client, monkeypatch):
    from studio.services import archive as archive_mod
    from studio.services import generation

    monkeypatch.setattr(generation.time, "sleep", lambda *_a, **_k: None)
    api_env["llm"] = {"provider": "mock", "model": "mock"}

    r = client.post("/api/v1/projects", json={"name": "重生成镜号测试", "theme": "测试"})
    pid = r.json()["active"]
    items = _stream_post(client, f"/api/v1/projects/{pid}/outline:stream", {"theme": "测试"})
    assert len(_final(items, "scenes")["scenes"]) >= 3

    for sid in ("S01", "S02", "S03"):
        _stream_post(client, f"/api/v1/projects/{pid}/scenes/{sid}/script:stream", {})
        items = _stream_post(client, f"/api/v1/projects/{pid}/scenes/{sid}/storyboard:stream", {})
        assert "shots" in _final(items, "shots")

    proj = client.get(f"/api/v1/projects/{pid}/story").json()["project"]
    s2_old = [dict(s) for s in proj["scenes"][1]["shots"]]
    assert len(s2_old) >= 2

    # 给 S02 第 2 镜补一个合法的 prev_tail 指向 S02 第 1 镜（最后槽位），测试重排后 from_shot 迁移
    scene_asset = next((a["code"] for a in proj["assets"]["scenes"]), None)
    s2_sc = proj["scenes"][1]
    refs = [r for r in (s2_sc["shots"][1].get("refs") or []) if not is_prev_tail_ref(r)]
    for i, r in enumerate(refs, 1):
        r["slot"] = i
    prev_id = s2_sc["shots"][0]["id"]
    refs.append({"slot": len(refs) + 1, "type": "prev_tail", "from_shot": prev_id,
                 "asset": "TAIL_" + prev_id, "name": "上一镜结束帧", "reuse": False})
    s2_sc["shots"][1]["refs"] = refs

    # 给现有所有镜头绑定假成片，并把假成片注册进归档列表供 /validate 的 media_ids 检查
    all_vids = {}
    for sc in proj["scenes"][:3]:
        for sh in sc["shots"]:
            vid = "vid_" + sh["id"]
            all_vids[vid] = {"id": vid}
            sh["scene"] = sc["id"]
    monkeypatch.setattr(archive_mod, "archive_list", lambda cfg: list(all_vids.values()))
    shot_media = {sh["id"]: {"videos": ["vid_" + sh["id"]], "picked": "vid_" + sh["id"]}
                  for sc in proj["scenes"][:3] for sh in sc["shots"]}

    r = client.put(f"/api/v1/projects/{pid}/story",
                   json={"scenes": proj["scenes"], "shot_media": shot_media})
    assert r.status_code == 200, r.text
    val_before = client.get(f"/api/v1/projects/{pid}/validate").json()["validation"]
    assert val_before["ok"] is True, val_before

    # 模拟重生成 S01 只产出 3 镜（S02/S03 镜头数不变，全局镜号会前移）
    real_bsb = generation.build_scene_storyboard

    def fake_bsb(proj_arg, scene_arg, raw):
        if str(scene_arg.get("id") or "").upper() == "S01":
            raw = {
                "shots": [
                    {"id": "SH01", "scene": "S99", "title": "新镜1", "frames": 107,
                     "refs": ([{"slot": 1, "asset": scene_asset, "name": "场景"}] if scene_asset else []),
                     "dialogue": [],
                     "prompt": "summary:\n[reference generation] 新镜1。\n\ndetailed_description:\n[Shot 1] 【开头状态】画面中：无人。0.5s 空镜。\n【物理反馈】无。\n【结束状态】画面无字幕、无水印。\n\noverall_soundscape:\n风声。\n\nnon_diegetic_music: N/A",
                     "start_state": "画面中：无人。", "end_state": "空镜1。"},
                    {"id": "SH02", "title": "新镜2", "frames": 107,
                     "refs": ([{"slot": 1, "asset": scene_asset, "name": "场景"}] if scene_asset else []),
                     "dialogue": [],
                     "prompt": "summary:\n[reference generation] 新镜2。\n\ndetailed_description:\n[Shot 1] 【开头状态】画面中：无人。0.5s 空镜。\n【物理反馈】无。\n【结束状态】画面无字幕、无水印。\n\noverall_soundscape:\n风声。\n\nnon_diegetic_music: N/A",
                     "start_state": "画面中：无人。", "end_state": "空镜2。"},
                ],
                "assets": {}, "speakers": [],
            }
        return real_bsb(proj_arg, scene_arg, raw)

    monkeypatch.setattr(generation, "build_scene_storyboard", fake_bsb)
    items = _stream_post(client, f"/api/v1/projects/{pid}/scenes/S01/storyboard:stream", {})
    fin = _final(items, "shots")
    assert [s["id"] for s in fin["shots"]] == ["SH01", "SH02"]

    after = client.get(f"/api/v1/projects/{pid}/story").json()["project"]
    flat = [(sc["id"], s) for sc in after["scenes"] for s in (sc.get("shots") or [])]
    ids = [s["id"] for _scid, s in flat]
    assert ids == ["SH%02d" % i for i in range(1, len(ids) + 1)], ids
    for scid, s in flat:
        assert s["scene"] == scid

    # S02 未重生成：它的旧第 1、2 镜（原 prev_id 与带 prev_tail 的镜头）绑定和 from_shot 都跟随新号
    s2_new = after["scenes"][1]["shots"]
    after_media = after["shot_media"]
    assert after_media[s2_new[0]["id"]]["picked"] == "vid_" + s2_old[0]["id"]
    assert after_media[s2_new[1]["id"]]["picked"] == "vid_" + s2_old[1]["id"]
    tail_refs = [r for r in s2_new[1]["refs"] if is_prev_tail_ref(r)]
    assert len(tail_refs) == 1
    assert tail_refs[0]["from_shot"] == s2_new[0]["id"]
    assert tail_refs[0]["asset"] == "TAIL_" + s2_new[0]["id"]

    # S01 重生成的新镜头不继承旧 SH01/SH02 的成片
    for s in after["scenes"][0]["shots"]:
        assert after_media.get(s["id"], {}).get("picked") in (None, "")

    # shot_media 键不残留不存在的旧镜号，结构校验完全通过
    val_after = client.get(f"/api/v1/projects/{pid}/validate").json()["validation"]
    assert val_after["ok"] is True and val_after["errors"] == [], val_after

    cmp = client.get(f"/api/v1/projects/{pid}/compose")
    assert cmp.status_code == 200, cmp.text


def test_regenerate_middle_scene_expanding_shot_count_keeps_prev_tail(api_env, client, monkeypatch):
    from studio.services import archive as archive_mod
    from studio.services import generation

    monkeypatch.setattr(generation.time, "sleep", lambda *_a, **_k: None)
    api_env["llm"] = {"provider": "mock", "model": "mock"}

    r = client.post("/api/v1/projects", json={"name": "中间场扩镜重生成测试", "theme": "测试"})
    pid = r.json()["active"]

    sc_code = "SC01"
    assets = {
        "scenes": [{"code": sc_code, "name": "测试场景", "prompt": "测试场景空镜", "image_prompt": "场景空镜", "status": "need_image"}],
        "characters": [], "props": [],
    }

    def mk_shot(sid, scid, prev=None):
        refs = [{"slot": 1, "asset": sc_code, "name": "测试场景"}]
        if prev:
            refs.append({"slot": 2, "type": "prev_tail", "from_shot": prev,
                         "asset": "TAIL_" + prev, "name": "上一镜结束帧", "reuse": False})
        return {
            "id": sid, "scene": scid, "title": "镜" + sid, "frames": 73,
            "refs": refs, "dialogue": [],
            "prompt": f"summary:\n[reference generation] 镜{sid}。\n\ndetailed_description:\n[Shot 1] 【开头状态】画面中：室内。0.5s 静止。\n【物理反馈】无。\n【结束状态】画面无字幕、无水印。\n\noverall_soundscape:\n风声。\n\nnon_diegetic_music: N/A",
            "start_state": "画面中：室内。", "end_state": f"{sid}结束",
        }

    s1 = [mk_shot("SH01", "S01"), mk_shot("SH02", "S01", "SH01"), mk_shot("SH03", "S01", "SH02")]
    s2 = [mk_shot("SH04", "S02"), mk_shot("SH05", "S02", "SH04")]
    s3 = [mk_shot("SH06", "S03"), mk_shot("SH07", "S03", "SH06"), mk_shot("SH08", "S03", "SH07")]
    scenes = [
        {"id": "S01", "title": "第一场", "gist": "a", "script": "a", "shots": s1},
        {"id": "S02", "title": "第二场", "gist": "b", "script": "b", "shots": s2},
        {"id": "S03", "title": "第三场", "gist": "c", "script": "c", "shots": s3},
    ]
    all_ids = [s["id"] for sc in scenes for s in sc["shots"]]
    all_vids = {f"vid_{i}": {"id": f"vid_{i}"} for i in all_ids}
    shot_media = {i: {"videos": [f"vid_{i}"], "picked": f"vid_{i}"} for i in all_ids}
    monkeypatch.setattr(archive_mod, "archive_list", lambda cfg: list(all_vids.values()))

    r = client.put(f"/api/v1/projects/{pid}/story",
                   json={"scenes": scenes, "assets": assets, "shot_media": shot_media})
    assert r.status_code == 200, r.text
    v0 = client.get(f"/api/v1/projects/{pid}/validate").json()["validation"]
    assert v0["ok"] is True, v0

    # 真实 build_scene_storyboard 会把 S02 的新镜头预编号为 start=4 的全局号（SH04..SH07），from_shot 同步指向这些预编号
    real_bsb = generation.build_scene_storyboard

    def fake_bsb(proj_arg, scene_arg, raw):
        if str(scene_arg.get("id") or "").upper() == "S02":
            raw = {
                "shots": [
                    {"id": "SH01", "title": f"S02新{idx}", "frames": 73,
                     "refs": [{"slot": 1, "asset": sc_code, "name": "测试场景"}] + (
                         [{"slot": 2, "type": "prev_tail", "from_shot": f"SH{idx:02d}", "asset": f"TAIL_SH{idx:02d}", "name": "上一镜结束帧", "reuse": False}]
                         if idx > 1 else []),
                     "dialogue": [],
                     "prompt": "summary:\n[reference generation] 新镜。\n\ndetailed_description:\n[Shot 1] 【开头状态】画面中：室内。0.5s 静止。\n【物理反馈】无。\n【结束状态】画面无字幕、无水印。\n\noverall_soundscape:\n风声。\n\nnon_diegetic_music: N/A",
                     "start_state": "画面中：室内。", "end_state": f"结束{idx}"}
                    for idx in range(1, 5)
                ],
                "assets": {}, "speakers": [],
            }
        return real_bsb(proj_arg, scene_arg, raw)

    monkeypatch.setattr(generation, "build_scene_storyboard", fake_bsb)
    items = _stream_post(client, f"/api/v1/projects/{pid}/scenes/S02/storyboard:stream", {})
    fin = _final(items, "shots")
    assert [s["id"] for s in fin["shots"]] == ["SH04", "SH05", "SH06", "SH07"], fin["shots"]

    after = client.get(f"/api/v1/projects/{pid}/story").json()["project"]
    ids_all = [s["id"] for sc in after["scenes"] for s in sc["shots"]]
    assert ids_all == ["SH01", "SH02", "SH03", "SH04", "SH05", "SH06", "SH07", "SH08", "SH09", "SH10"], ids_all

    # S02 新镜头内部 prev_tail 指向 S02 自己的紧邻前镜
    s2n = after["scenes"][1]["shots"]
    for pos in range(1, 4):
        tr = [r for r in s2n[pos]["refs"] if is_prev_tail_ref(r)]
        assert len(tr) == 1 and tr[0]["from_shot"] == s2n[pos - 1]["id"] and tr[0]["asset"] == "TAIL_" + s2n[pos - 1]["id"]

    # S03 未重生成：其 prev_tail 必须指向 S03 的新紧邻前镜（不能被 S02 预编号 SH06/SH07 抢走）
    s3n = after["scenes"][2]["shots"]
    assert [s["id"] for s in s3n] == ["SH08", "SH09", "SH10"]
    for pos in range(1, 3):
        tr = [r for r in s3n[pos]["refs"] if is_prev_tail_ref(r)]
        assert tr[0]["from_shot"] == s3n[pos - 1]["id"] and tr[0]["asset"] == "TAIL_" + s3n[pos - 1]["id"]
    # S03 绑定成片按原旧镜号 SH06..SH08 迁移到 SH08..SH10
    sm = after["shot_media"]
    assert sm["SH08"]["picked"] == "vid_SH06"
    assert sm["SH09"]["picked"] == "vid_SH07"
    assert sm["SH10"]["picked"] == "vid_SH08"
    for s in s2n:
        assert sm.get(s["id"], {}).get("picked") in (None, "")

    va = client.get(f"/api/v1/projects/{pid}/validate").json()["validation"]
    assert va["ok"] is True and va["errors"] == [], va


def test_move_scene_keeps_own_validation_via_flag(api_env, client):
    from studio.services import story as story_service

    r = client.post("/api/v1/projects", json={"name": "场次移动validation测试"})
    pid = r.json()["active"]
    scenes = [
        {"id": "S01", "title": "甲", "script": "甲剧本",
         "shots": [{"id": "SH01", "scene": "S01", "frames": 73, "refs": [], "dialogue": []}]},
        {"id": "S02", "title": "乙", "script": "乙剧本",
         "shots": [{"id": "SH02", "scene": "S02", "frames": 107, "refs": [], "dialogue": []}]},
    ]
    r = client.put(f"/api/v1/projects/{pid}/story", json={"scenes": scenes})
    assert r.status_code == 200, r.text

    # 服务端内部写入初始 validation（等价于分镜生成落盘的产物字段）
    def _seed_validation(proj):
        proj["scenes"][0]["validation"] = {"issues": ["甲的提示"], "total_frames": 73}
        proj["scenes"][1]["validation"] = {"issues": ["乙的提示"], "total_frames": 107}
        return True

    story_service.mutate_project(pid, _seed_validation)

    # 模拟前端 moveScene(1, -1)：对象互换后统一重编号，validation 随原场次对象走
    proj = client.get(f"/api/v1/projects/{pid}/story").json()["project"]
    arr = proj["scenes"]
    arr[0], arr[1] = arr[1], arr[0]
    # 重编号（与前端 renumber 对应）
    for i, sc in enumerate(arr, 1):
        old_sh = sc["shots"][0]["id"]
        sc["id"] = "S%02d" % i
        sc["shots"][0]["id"] = "SH%02d" % i
        sc["shots"][0]["scene"] = sc["id"]
        issues = ["提示(原镜%s)" % old_sh]
        sc["validation"] = {**sc.get("validation", {}), "issues": issues}

    r = client.put(f"/api/v1/projects/{pid}/story",
                   json={"scenes": arr, "keep_client_scene_validation": True})
    assert r.status_code == 200, r.text
    saved = client.get(f"/api/v1/projects/{pid}/story").json()["project"]["scenes"]
    assert saved[0]["title"] == "乙" and saved[0]["validation"]["total_frames"] == 107
    assert saved[1]["title"] == "甲" and saved[1]["validation"]["total_frames"] == 73

    # 未传 flag 的普通保存保持旧语义（按场次 id 保留服务端旧值，忽略客户端伪造 validation）
    arr2 = client.get(f"/api/v1/projects/{pid}/story").json()["project"]["scenes"]
    arr2[0]["validation"] = {"issues": ["客户端伪造"]}
    client.put(f"/api/v1/projects/{pid}/story", json={"scenes": arr2})
    saved2 = client.get(f"/api/v1/projects/{pid}/story").json()["project"]["scenes"]
    assert saved2[0]["validation"]["total_frames"] == 107
