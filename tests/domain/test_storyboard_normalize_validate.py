import copy
import subprocess
import sys
from pathlib import Path

from studio.domain.storyboard import normalize as N
from studio.domain.storyboard import ref_plan, render, templates
from studio.domain.storyboard import validate as V

ROOT = Path(__file__).resolve().parents[2]


def _mock_clean():
    shots = N.mock_scene_storyboard({"id": "S01", "title": "当阳桥"},
                                    copy.deepcopy(templates.MOCK_ASSETS), templates.MOCK_SPEAKERS)
    raw = {"title": "长坂坡", "speakers": copy.deepcopy(templates.MOCK_SPEAKERS),
           "assets": copy.deepcopy(templates.MOCK_ASSETS), "shots": shots}
    return N._build_storyboard_project(raw)


def test_mock_roundtrip_clean_render_validate():
    clean, val = _mock_clean()
    assert val["issues"] == []
    assert val["total_shots"] == 2
    assert val["total_frames"] == 107 + 124
    md = render.render_storyboard_md(clean)
    assert "### SH01｜" in md and "### SH02｜" in md
    res = V.validate_rendered_md(md)
    assert res["ok"] is True, res["errors"]
    assert res["shots"] == 2
    assert "OK: no structural errors" in V.format_md_report(res)


def test_validate_rendered_md_reports_breakage():
    clean, _ = _mock_clean()
    md = render.render_storyboard_md(clean)
    broken = md.replace("non_diegetic_music:", "music_removed:")
    res = V.validate_rendered_md(broken)
    assert res["ok"] is False
    assert any("non_diegetic_music" in e for e in res["errors"])
    assert V.validate_rendered_md("没有镜头")["ok"] is False


def test_clean_shot_snaps_frames_and_fixes_prev_tail():
    shots = N.mock_scene_storyboard({"id": "S01", "title": "当阳桥"},
                                    copy.deepcopy(templates.MOCK_ASSETS), templates.MOCK_SPEAKERS)
    raw = {"title": "t", "speakers": copy.deepcopy(templates.MOCK_SPEAKERS),
           "assets": copy.deepcopy(templates.MOCK_ASSETS), "shots": shots}
    raw["shots"][0]["frames"] = 100
    raw["shots"][1]["frames"] = 200
    clean, val = N._build_storyboard_project(raw)
    assert clean["shots"][0]["frames"] == 107
    assert clean["shots"][1]["frames"] == 192
    assert any("17k+5" in i for i in val["issues"])


def test_prev_tail_in_first_shot_is_dropped():
    shots = N.mock_scene_storyboard({"id": "S01", "title": "当阳桥"},
                                    copy.deepcopy(templates.MOCK_ASSETS), templates.MOCK_SPEAKERS)
    first = shots[0]
    first["refs"].append({"slot": 4, "type": "prev_tail", "from_shot": "SH00", "asset": "TAIL_SH00",
                          "name": "上一镜结束帧"})
    raw = {"title": "t", "speakers": copy.deepcopy(templates.MOCK_SPEAKERS),
           "assets": copy.deepcopy(templates.MOCK_ASSETS), "shots": [first]}
    clean, val = N._build_storyboard_project(raw)
    assert all(r.get("type") != "prev_tail" for r in clean["shots"][0]["refs"])
    assert any("第一镜" in i for i in val["issues"])


def test_parse_outline_and_helpers():
    title, scenes = N._parse_outline("《荆轲刺秦》\nS01｜燕市酒肆｜荆轲与高渐离在酒肆相见\nS02｜秦宫｜献图行刺\n")
    assert title == "荆轲刺秦"
    assert [s["id"] for s in scenes] == ["S01", "S02"]
    assert scenes[0]["title"] == "燕市酒肆" and "高渐离" in scenes[0]["gist"]
    assert scenes[0]["shots"] == [] and scenes[0]["confirmed"] is False

    proj = {"scenes": [{"id": "S01", "shots": [{"id": "SH01", "end_state": "甲"}, {"id": "SH03", "end_state": "乙"}]},
                       {"id": "S02", "shots": [{"id": "SH05", "end_state": "丙"}]}]}
    assert N._global_shot_no(proj) == 5
    assert N._last_end_state(proj) == "丙"

    items, nxt = N._renumber_scene_shots(
        [{"id": "SH01", "refs": [{"slot": 1, "asset": "SC01"}, {"slot": 2, "type": "prev_tail", "from_shot": "SH01", "asset": "TAIL_SH01"}]},
         {"id": "SH02", "refs": []}], 6)
    assert [s["id"] for s in items] == ["SH06", "SH07"] and nxt == 8
    tail = items[0]["refs"][1]
    assert tail["from_shot"] == "SH06" and tail["asset"] == "TAIL_SH06" and tail["name"] == "上一镜结束帧"


def test_render_assets_md_with_style_info():
    proj = {"title": "长坂坡", "style": "real", "assets": copy.deepcopy(templates.MOCK_ASSETS),
            "scenes": [{"id": "S01", "shots": [{"id": "SH01", "refs": [{"slot": 1, "asset": "SC01"}, {"slot": 2, "asset": "C01"}]}]}]}
    md = render.render_assets_md(proj, {"id": "real", "label": "真人实拍"})
    assert md.startswith("# 长坂坡 资产库 V3")
    assert "真人实拍" in md and "人物资产（C）" in md and "SH01 P2" in md


def test_validator_cli_thin_wrapper(tmp_path):
    clean, _ = _mock_clean()
    md = render.render_storyboard_md(clean)
    good = tmp_path / "ok.md"
    good.write_text(md, encoding="utf-8")
    script = ROOT / "web" / "tela-h3-storyboard" / "scripts" / "validate_storyboard.py"
    r = subprocess.run([sys.executable, str(script), str(good)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OK: no structural errors" in r.stdout

    bad = tmp_path / "bad.md"
    bad.write_text(md.replace("【物理反馈】", ""), encoding="utf-8")
    r2 = subprocess.run([sys.executable, str(script), str(bad)], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60)
    assert r2.returncode == 1
    assert "ERRORS" in r2.stdout


def test_ref_plan_core():
    project = {
        "speakers": [{"id": "S1", "name": "刘备"}, {"id": "S2", "name": "关羽"}, {"id": "S3", "name": "张飞"}],
        "assets": {
            "characters": [{"code": "C01", "name": "刘备"}, {"code": "C02", "name": "关羽"}, {"code": "C03", "name": "张飞"}],
            "props": [{"code": "P01", "name": "青龙偃月刀"}],
            "scenes": [{"code": "SC01", "name": "酒肆大堂"}],
        },
    }
    shot = {
        "id": "SH02",
        "refs": [{"slot": 1, "asset": "SC01", "reuse": True}, {"slot": 2, "asset": "C01", "reuse": True},
                 {"slot": 3, "type": "prev_tail", "from_shot": "SH01", "asset": "TAIL_SH01"}],
        "dialogue": [{"speaker": "S2", "text": "大哥"}],
        "prompt": "张飞立于案侧，青龙偃月刀横在桌边",
    }
    cast = ref_plan.resolve_shot_cast(shot, project)
    assert [(c["code"], c["source"]) for c in cast] == [("C01", "refs"), ("C02", "dialogue"), ("C03", "text")]
    plan = ref_plan.plan_ref_slots(shot, project)
    assert plan["warnings"] == []
    assert [r.get("asset") for r in plan["refs"]] == ["SC01", "C01", "C02", "C03", "P01", "TAIL_SH01"]
    assert [r["slot"] for r in plan["refs"]] == [1, 2, 3, 4, 5, 6]
    assert plan["refs"][0]["reuse"] is True and plan["refs"][4]["reuse"] is False
    assert plan["refs"][-1]["type"] == "prev_tail" and plan["refs"][-1]["from_shot"] == "SH01"


def test_ref_plan_scene_fallback_and_truncation():
    chars = [{"code": "C%02d" % i, "name": "角色%d" % i} for i in range(1, 13)]
    project = {"speakers": [], "assets": {"characters": chars, "props": [],
                                          "scenes": [{"code": "SC01", "name": "大殿"}]}}
    shot = {"id": "SH01", "refs": [{"slot": 1, "asset": "C01"}],
            "prompt": "大殿之中，" + "、".join(c["name"] for c in chars) + " 都在场"}
    plan = ref_plan.plan_ref_slots(shot, project, max_refs=4)
    assert plan["refs"][0]["asset"] == "SC01"
    assert len(plan["refs"]) == 4
    assert all(r["slot"] == i + 1 for i, r in enumerate(plan["refs"]))
    assert plan["warnings"], "超过上限应给出 warning"

    full = ref_plan.plan_ref_slots(shot, project)
    assert len(full["refs"]) == 9
    assert full["refs"][0]["asset"] == "SC01"

    bp = ref_plan.build_ref_plan({"scenes": [{"id": "S01", "shots": [shot]}, {"id": "S02", "shots": []}]})
    assert [s["id"] for s in bp["shots"]] == ["SH01"]
    assert ref_plan.build_ref_plan({"scenes": [{"id": "S01", "shots": [shot]}, {"id": "S02", "shots": []}]},
                                   "S02")["shots"] == []


def _bind_fixture():
    assets = {
        "characters": [
            {"code": "C01", "name": "刘备",
             "image_prompt": "中国古代人物，东亚华夏面孔，黑发黑眼，自然东亚肤色，东汉末年涿县青年，约二十七八岁，面容清瘦，身穿靛青粗布交领长袍"},
            {"code": "C02", "name": "张飞",
             "image_prompt": "中国古代人物，东亚华夏面孔，黑发黑眼，自然东亚肤色，东汉末年燕地壮汉，约二十五岁，体格魁梧，身穿玄黑粗布短褐"},
            {"code": "C03", "name": "关羽",
             "image_prompt": "中国古代人物，东亚华夏面孔，黑发黑眼，自然东亚肤色，东汉末年河东壮士，约三十岁，长须垂至胸前，身穿墨绿战袍"},
        ],
        "props": [],
        "scenes": [{"code": "SC01", "name": "庄后园石桌旁",
                    "image_prompt": "东汉末年涿郡庄园后园，青石方桌一张，桃树成林"}],
    }
    speakers = [{"id": "S1", "name": "刘备"}, {"id": "S2", "name": "张飞"}, {"id": "S3", "name": "关羽"}]
    return assets, speakers


def _prompt_with_detailed(detailed):
    return ("summary:\n[reference generation] 测试。\n\n"
            "detailed_description:\n[Shot 1] " + detailed + "\n"
            "【物理反馈】无。\n【结束状态】画面无字幕、无水印。\n\n"
            "overall_soundscape:\n风声。\n\nnon_diegetic_music: N/A")


def test_speaker_binding_uses_subject_slot_not_global_speaker_number():
    assets, speakers = _bind_fixture()
    refs = [{"slot": 1, "asset": "SC01"},
            {"slot": 2, "asset": "C02"},  # 张飞 -> Subject 1
            {"slot": 3, "asset": "C03"},  # 关羽 -> Subject 2
            {"slot": 4, "asset": "C01"}]  # 刘备 -> Subject 3
    dialogue = [{"speaker": "S2", "text": "云长兄，你那解良的事，细说。"}]
    raw = _prompt_with_detailed(
        "【开头状态】画面内：张飞在右后方，关羽在右侧，刘备在左侧。"
        "2.5s 张飞（S2）说道：<d>[Chinese] 云长兄，你那解良的事，细说。</d>"
        "5.5s 刘备侧身端起陶碗。"
    )
    out = N._compose_prompt_with_assets(raw, refs, N._build_asset_map(assets),
                                        speakers=speakers, dialogue=dialogue)
    assert "2.5s <Subject 1> (S2) 东汉末年燕地壮汉，约二十五岁，男声，张飞说道：" in out
    assert "张飞（S2）" not in out
    assert "<Subject 2> (S2)" not in out
    # 幂等：预填重复组装不会重复叠加标签/声音身份
    assert N._compose_prompt_with_assets(out, refs, N._build_asset_map(assets),
                                         speakers=speakers, dialogue=dialogue) == out


def test_speaker_binding_fixes_missing_ids_and_voice_added_once_per_shot():
    assets, speakers = _bind_fixture()
    refs = [{"slot": 1, "asset": "SC01"},
            {"slot": 2, "asset": "C03"},  # 关羽 -> Subject 1
            {"slot": 3, "asset": "C02"}]  # 张飞 -> Subject 2
    dialogue = [
        {"speaker": "S3", "text": "不求同年同月同日生——"},
        {"speaker": "S2", "text": "不求同年同月同日死——"},
        {"speaker": "S3", "text": "皇天后土，实鉴此心。"},
    ]
    raw = _prompt_with_detailed(
        "【开头状态】画面内：关羽在左、张飞在右。"
        "1.0s 关羽抬眼，沉声接道：<d>[Chinese] 不求同年同月同日生——</d> "
        "3.0s 张飞仰头，嗓门最大：<d>[Chinese] 不求同年同月同日死——</d> "
        "5.0s 关羽再拜：<d>[Chinese] 皇天后土，实鉴此心。</d>"
    )
    out = N._compose_prompt_with_assets(raw, refs, N._build_asset_map(assets),
                                        speakers=speakers, dialogue=dialogue)
    assert "1.0s <Subject 1> (S3) 东汉末年河东壮士，约三十岁，男声，关羽抬眼，沉声接道：" in out
    assert "3.0s <Subject 2> (S2) 东汉末年燕地壮汉，约二十五岁，男声，张飞仰头，嗓门最大：" in out
    assert "5.0s <Subject 1> (S3) 关羽再拜：" in out
    assert out.count("男声，关羽") == 1
    assert out.count("男声，张飞") == 1

    proj = {"speakers": speakers, "assets": assets,
            "scenes": [{"id": "S01", "shots": [{"id": "SH01", "refs": refs,
                                                 "dialogue": dialogue, "prompt": raw}]}]}
    assert N.refresh_project_shot_prompts(proj) == 1
    assert "1.0s <Subject 1> (S3)" in proj["scenes"][0]["shots"][0]["prompt"]