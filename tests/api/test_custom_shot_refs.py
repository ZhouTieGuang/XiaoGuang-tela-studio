# -*- coding: utf-8 -*-
"""片场给分镜新增自定义参考图：入库 + 写回 refs + 预填/校验可用。"""
import base64

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)


def test_import_custom_image_and_prefill_shot_ref_flow(api_env, client):
    # 1) 片场把本地参考图导入图片库（写回分镜前先落库拿 iid）
    data_url = "data:image/png;base64," + base64.b64encode(PNG_1X1).decode("ascii")
    r = client.post("/api/v1/images", json={"data": data_url, "name": "香案酒碗", "w": 1, "h": 1})
    assert r.status_code == 200, r.text
    img = r.json()["image"]
    iid = img["id"]
    assert iid.startswith("ref_") and img["name"] == "香案酒碗"
    assert client.get(f"/api/v1/images/{iid}/file").status_code == 200

    # 非法数据拒绝
    bad = client.post("/api/v1/images", json={"data": "not-an-image"})
    assert bad.status_code == 400

    # 场景主图（另一个图片库条目）
    r = client.post("/api/v1/images", json={"data": data_url, "name": "桃园场景", "w": 1, "h": 1})
    scene_iid = r.json()["image"]["id"]

    # 2) 建立项目并把场景+自定义参考图写回分镜 refs
    r = client.post("/api/v1/projects", json={"name": "参考图写回测试", "theme": "三国"})
    assert r.status_code == 201, r.text
    pid = r.json()["active"]
    assets = {"characters": [], "props": [], "scenes": [
        {"code": "SC01", "name": "桃园", "picked": scene_iid, "images": [scene_iid]}]}
    scenes = [{"id": "S01", "title": "桃园", "shots": [{
        "id": "SH01", "scene": "S01", "title": "开镜", "frames": 107,
        "refs": [
            {"slot": 1, "asset": "SC01", "name": "桃园"},
            {"slot": 2, "type": "custom", "iid": iid, "name": "香案酒碗"},
        ],
        "dialogue": [],
        "prompt": "summary:\n[reference generation] 测试。\n\ndetailed_description:\n[Shot 1] 【开头状态】画面中：香案。0.5s 镜头推近。\n【物理反馈】无。\n【结束状态】画面无字幕、无水印。\n\noverall_soundscape:\n风声。\n\nnon_diegetic_music: N/A",
        "start_state": "", "end_state": "",
    }]}]
    r = client.patch(f"/api/v1/projects/{pid}/story",
                     json={"assets": assets, "scenes": scenes, "base_revision": 1})
    assert r.status_code == 200, r.text

    # 3) 校验通过
    r = client.get(f"/api/v1/projects/{pid}/validate")
    assert r.status_code == 200, r.text
    assert r.json()["validation"]["ok"] is True, r.json()

    # 4) 预填能加载自定义参考图并生成 subject_definitions
    r = client.get(f"/api/v1/projects/{pid}/shots/SH01/prefill")
    assert r.status_code == 200, r.text
    pre = r.json()
    assert pre["missing"] == []
    refs = pre["refs"]
    assert refs[1]["type"] == "custom" and refs[1]["iid"] == iid and refs[1]["name"] == "香案酒碗"
    assert "<Subject 1>: <Picture 2> 香案酒碗。" in pre["prompt"]
    assert "<Picture 2>" in pre["prompt"]

    # 5) 仍被分镜引用时不允许从图片库直接删除
    r = client.delete(f"/api/v1/images/{iid}")
    assert r.status_code == 409, r.text


def test_draft_keeps_custom_ref_metadata(client):
    r = client.patch("/api/v1/draft", json={"prompt": "p", "refs": [{
        "id": "rmy2i4trlu18m", "kind": "image", "name": "香案.png", "role": "香案",
        "asset": "SC01", "iid": "ref_abc123", "custom": True,
    }]})
    assert r.status_code == 200, r.text
    refs = client.get("/api/v1/draft").json()["draft"]["refs"]
    assert refs[0]["asset"] == "SC01" and refs[0]["iid"] == "ref_abc123" and refs[0]["custom"] is True