import copy

from studio.domain.project_validate import validate_project


def _project():
    return {
        "id": "changbanpo",
        "name": "长坂坡",
        "title": "长坂坡",
        "theme": "三国",
        "style": "real",
        "aspect": "9:16",
        "speakers": [{"id": "S1", "name": "刘备"}, {"id": "S2", "name": "张飞"}],
        "assets": {
            "characters": [
                {"code": "C01", "name": "刘备", "status": "existing", "images": ["img1", "img2"], "picked": "img1"},
                {"code": "C02", "name": "张飞", "status": "need_image", "image_prompt": "三国猛将"},
            ],
            "props": [{"code": "P01", "name": "蛇矛", "status": "optional"}],
            "scenes": [{"code": "SC01", "name": "当阳桥", "status": "need_image"}],
        },
        "scenes": [
            {"id": "S01", "title": "当阳桥", "shots": [
                {"id": "SH01", "scene": "S01", "title": "起势", "frames": 107,
                 "refs": [{"slot": 1, "asset": "SC01"}, {"slot": 2, "asset": "C01"}],
                 "dialogue": [{"speaker": "S1", "text": "子龙何在"}],
                 "prompt": "任意写法都可以，结构校验不检查内容",
                 "start_state": "", "end_state": ""},
                {"id": "SH02", "scene": "S01", "title": "承接", "frames": 124,
                 "refs": [{"slot": 1, "asset": "SC01"}, {"slot": 2, "asset": "C01"},
                          {"slot": 3, "asset": "C02"}, {"slot": 4, "asset": "P01"},
                          {"slot": 5, "type": "prev_tail", "from_shot": "SH01", "asset": "TAIL_SH01"}],
                 "dialogue": [{"speaker": "S2", "text": "某在此"}],
                 "prompt": ""},
            ]},
            {"id": "S02", "title": "长坂桥", "shots": [
                {"id": "SH03", "scene": "S02", "frames": 73,
                 "refs": [{"slot": 1, "asset": "SC01"}], "dialogue": [], "prompt": "x"},
            ]},
        ],
        "shot_media": {"SH01": {"videos": ["vid1"], "picked": "vid1"},
                       "SH02": {"videos": [], "picked": ""}},
    }


def test_valid_project_passes():
    res = validate_project(_project(), media_ids={"vid1"})
    assert res == {"ok": True, "errors": [], "warnings": []}


def test_non_object_project():
    assert validate_project([])["ok"] is False


def test_structure_and_reference_errors():
    p = _project()
    p["aspect"] = "21:9"
    p["scenes"][0]["shots"][0]["frames"] = 100                       # 不在 17k+5 网格
    p["scenes"][0]["shots"][0]["refs"][1]["asset"] = "C99"           # 引用不存在的资产
    p["scenes"][0]["shots"][0]["dialogue"][0]["speaker"] = "S9"      # 不在说话人表
    p["scenes"][0]["shots"][1]["refs"][4]["from_shot"] = "SH09"      # prev_tail 不是紧邻上一镜
    p["shot_media"]["SH99"] = {"videos": [], "picked": ""}           # 不存在的镜号
    p["assets"]["props"].append({"code": "P01", "name": "重复"})       # 资产编号重复
    p["assets"]["characters"][1]["status"] = "weird"                 # 枚举非法
    res = validate_project(p)
    errors = "\n".join(res["errors"])
    assert res["ok"] is False
    for needle in ("aspect", "17k+5", "不在资产库", "不在全局说话人表", "上一镜", "shot_media", "资产编号重复", "status"):
        assert needle in errors, f"缺少错误：{needle}\n{errors}"


def test_prev_tail_and_slot_rules():
    p = _project()
    shots = p["scenes"][0]["shots"]
    shots[1]["refs"] = [
        {"slot": 1, "asset": "SC01"},
        {"slot": 2, "type": "prev_tail", "from_shot": "SH01", "asset": "TAIL_SH01"},  # 不在最后
        {"slot": 3, "asset": "C01"},
        {"slot": 3, "asset": "C01"},                                                    # 槽位不连续 + 重复资产
    ]
    shots[0]["refs"] = [{"slot": 1, "asset": "C01"}]                                    # 第 1 槽不是 SC
    res = validate_project(p)
    text = "\n".join(res["errors"])
    assert "最后一个槽位" in text
    assert "不连续" in text
    assert "占多个槽位" in text
    assert "第 1 槽必须是场景资产" in text


def test_first_shot_cannot_use_prev_tail():
    p = _project()
    p["scenes"][0]["shots"][0]["refs"].append(
        {"slot": 3, "type": "prev_tail", "from_shot": "SH00", "asset": "TAIL_SH00"})
    res = validate_project(p)
    assert any("第一镜" in e for e in res["errors"])


def test_refs_limit_and_max_refs():
    p = _project()
    p["assets"]["props"] = [{"code": "P%02d" % i, "name": "道具%d" % i} for i in range(1, 10)]
    p["scenes"][0]["shots"][0]["refs"] = [{"slot": 1, "asset": "SC01"}] + [
        {"slot": i + 2, "asset": "P%02d" % i} for i in range(1, 10)]
    res = validate_project(p)
    assert any("超过上限" in e for e in res["errors"])


def test_media_ids_reference_check():
    p = _project()
    res = validate_project(p, media_ids={"other"})
    assert res["ok"] is False
    assert any("不存在" in e for e in res["errors"])
    # 不给 media_ids 时不检查归档存在性
    assert validate_project(p)["ok"] is True


def test_content_is_not_validated():
    """刻意不校验内容：prompt 为空/随手写、无六段式、台词长短都合法。"""
    p = _project()
    p["scenes"][0]["shots"][0]["prompt"] = ""
    p["scenes"][0]["shots"][0]["dialogue"][0]["text"] = "超长" * 200
    assert validate_project(p)["ok"] is True


def test_custom_shot_refs_are_valid_structural_refs():
    p = _project()
    p["scenes"][0]["shots"][0]["refs"].append(
        {"slot": 3, "type": "custom", "iid": "ref_abc123", "name": "香案酒碗"})
    res = validate_project(p)
    assert res["ok"] is True, res

    p["scenes"][0]["shots"][0]["refs"][2] = {"slot": 3, "type": "custom", "name": "缺图"}
    res = validate_project(p)
    assert any("缺少 iid" in e for e in res["errors"])

    p["scenes"][0]["shots"][0]["refs"] = [{"slot": 1, "type": "custom", "iid": "ref_abc123", "name": "错位"}]
    res = validate_project(p)
    assert any("第 1 槽必须是场景资产" in e for e in res["errors"])