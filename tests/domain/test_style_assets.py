from studio.domain import style_cards as sc
from studio.domain.assets import normalize as an
from studio.domain.assets import sensitive as se

RAW = {
    "default": "real",
    "styles": [
        {"id": "real", "label": "真人实拍", "family": "realistic", "group": "live_action", "status": "active",
         "anchor": "真人实拍电影质感；构图：三分线构图；光线：暖色侧逆光"},
        {"id": "ink", "label": "国风水墨", "family": "anime", "group": "chinese_ink", "status": "active",
         "anchor": "工笔重彩国风，绢本设色"},
        {"id": "off", "label": "停用", "family": "anime", "group": "chinese_ink", "status": "disabled", "anchor": "x"},
    ],
}
CARDS = sc.parse_style_cards(RAW)


def test_parse_and_select():
    assert [c["id"] for c in CARDS["styles"]] == ["real", "ink"]
    assert sc.default_style_id(CARDS) == "real"
    assert sc.style_card(CARDS, "ink")["label"] == "国风水墨"
    assert sc.style_card(CARDS, "off") is None
    assert sc.default_style_id({"default": "missing", "styles": []}) == "real"
    assert sc.default_style_id(None) == "real"


def test_anchors():
    card = sc.style_card(CARDS, "real")
    full = sc.style_full_anchor(card)
    assert full.startswith("真人实拍电影质感") and "角色一致性" in full
    # 人物资产锚句剔除构图/光线分句
    assert sc.style_anchor_for_asset(card, "characters") == "真人实拍电影质感"
    # 场景锚句保留构图/光线分句
    assert "构图" in sc.style_anchor_for_asset(card, "scenes")


def test_resolve_project_style_and_payload():
    proj = {"style": "ink"}
    assert sc.resolve_project_style(CARDS, proj)["id"] == "ink"
    assert sc.resolve_project_style(CARDS, proj, "characters")["anchor"].startswith("工笔重彩国风")
    assert sc.resolve_project_style(CARDS, {"style": "nope"})["id"] == "real"
    assert sc.resolve_project_style(None, {"style": "ink"})["anchor"] == ""
    payload = sc.styles_payload(CARDS)
    assert payload["ok"] and payload["default"] == "real"
    assert payload["styles"][0]["family_label"] == "真人实拍"


def test_prepend_style():
    p = sc.prepend_style("一个角色", "工笔重彩国风")
    assert p == "工笔重彩国风\n一个角色"
    assert sc.prepend_style(p, "工笔重彩国风") == p
    assert sc.prepend_style("  ", "") == ""
    assert sc.prepend_style("", "A") == "A"


def test_normalize_asset_prompt_idempotent_and_clean():
    proj = {"style": "real", "aspect": "9:16", "title": "三国"}
    raw = "工笔重彩国风角色设定图，汉末儒将装束，绯色战袍，9:16 竖版，纯白背景，全身站立，角色一致性：同一张脸"
    p1 = an.normalize_asset_prompt(raw, "characters", proj=proj, code="C02", name="周瑜", cards=CARDS)
    assert "9:16 竖版" not in p1
    assert "9:16" not in p1.split("9:16 竖构图")[0]
    assert "角色一致性" not in p1
    assert "角色定妆照" in p1 and p1.endswith("9:16 竖构图")
    assert p1.startswith(an.ASSET_CHAR_CN_PREFIX)
    p2 = an.normalize_asset_prompt(p1, "characters", proj=proj, code="C02", name="周瑜", cards=CARDS)
    assert p1 == p2
    # 风格锚句会被先剔掉（normalize 只保留纯内容 + 统一规范）
    with_anchor = sc.resolve_project_style(CARDS, proj, "characters")["anchor"] + "\n" + raw
    p3 = an.normalize_asset_prompt(with_anchor, "characters", proj=proj, code="C02", name="周瑜", cards=CARDS)
    assert p3 == p1


def test_compose_asset_prompt_adds_anchor():
    proj = {"style": "ink", "aspect": "9:16", "assets": {"characters": [{"code": "C01", "name": "赵云"}]}}
    out = an.compose_asset_prompt("三国时期青年武将，亮银甲，白袍", proj, "C01", cards=CARDS)
    lines = out.splitlines()
    assert lines[0].startswith("工笔重彩国风")
    assert "角色定妆照" in out and out.endswith("9:16 竖构图")


def test_asset_groups_and_aspect():
    assert an.asset_group_for_code("SC01") == "scenes"
    assert an.asset_group_for_code("p02") == "props"
    assert an.asset_group_for_code("C01") == "characters"
    assert an.asset_aspect_info({"aspect": "16:9"}, "scenes") == {"aspect": "16:9", "size": "1344x768"}
    assert an.asset_aspect_info({"aspect": "16:9"}, "characters")["size"] == "768x1344"
    assert an.asset_aspect_text({"aspect": "16:9"}, "scenes") == "16:9 横构图"
    assert an.asset_aspect_text({}, "props") == "3:4 竖构图"


def test_sensitive_proxy():
    assert se.sensitive_asset_proxy_kind("樊於期首级") == "head_box"
    assert se.sensitive_asset_proxy_kind("樊於期尸身") == "covered_body"
    assert se.sensitive_asset_proxy_kind("荆轲", "青年剑客") == ""
    assert se.sensitive_asset_proxy_kind("", "无头尸身倒在血泊里") == "covered_body"
    proj = {"style": "real", "aspect": "9:16",
            "assets": {"characters": [{"code": "C09", "name": "樊於期尸身"}]}}
    out = an.normalize_asset_prompt("血淋淋的断头", "characters", proj=proj, code="C09",
                                    name="樊於期尸身", cards=CARDS)
    assert "血迹" not in out and "断头" not in out
    assert "素白麻布完整覆盖" in out
    composed = an.compose_asset_prompt("随便写", proj, "C09", cards=CARDS)
    assert composed.splitlines()[0] == "真人实拍电影质感"
    assert "素白麻布完整覆盖" in composed
    assert se.asset_directive_text("props", "青铜爵") .startswith("道具单体图")
    assert se.asset_directive_text("scenes", "大殿") == "场景空镜：无人物、无文字、无水印"