"""画面风格卡（纯函数）：解析风格库 JSON、选卡、生成风格锚句。

风格库文件读取由调用方（studio/legacy.py load_style_cards）负责，这里只处理已解析的
registry：{"default": "real", "styles": [{"id","label","family","group","anchor","negative"}, ...]}。
"""
import re

FALLBACK_STYLE_ID = "real"

STYLE_FAMILY_LABELS = {"realistic": "真人实拍", "anime": "二次元 · 插画 · 定格", "3d": "三维 CG"}
STYLE_GROUP_LABELS = {
    "live_action": "真人实拍", "cg3d": "三维 CG", "chinese_ink": "国风 / 水墨",
    "illustration": "插画 / 漫画", "animation": "二维动画", "stop_motion": "定格动画",
}
STYLE_CONSISTENCY = {
    "realistic": "；角色一致性：五官比例、发型、肤色、体型与服装材质全片同一标准，同一角色任何角度都保持同一张脸",
    "3d": "；三维角色一致性：模型比例、服装分件、材质粗糙度与毛发方向全片固定，同一角色任何角度都保持同一张脸",
    "anime": "；二维角色一致性：线稿粗细、色指定、阴影分层规则全片统一，同一角色任何角度都保持同一张脸",
}


def parse_style_cards(raw, default_id: str = FALLBACK_STYLE_ID) -> dict:
    """把 style_cards.json 原始内容解析成 registry（只保留 active 卡）。"""
    cards = []
    default = default_id
    if isinstance(raw, dict):
        default = str(raw.get("default") or default_id)
        for s in raw.get("styles") or []:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            if str(s.get("status") or "active") != "active":
                continue
            cards.append({
                "id": str(s.get("id")), "label": str(s.get("label") or s.get("id")),
                "family": str(s.get("family") or ""), "group": str(s.get("group") or ""),
                "anchor": str(s.get("anchor") or ""), "negative": str(s.get("negative") or ""),
            })
    return {"default": default, "styles": cards}


def default_style_id(cards) -> str:
    styles = (cards or {}).get("styles") or []
    ids = [c["id"] for c in styles]
    d = str((cards or {}).get("default") or FALLBACK_STYLE_ID)
    return d if d in ids else (ids[0] if ids else FALLBACK_STYLE_ID)


def style_card(cards, sid: str):
    for c in (cards or {}).get("styles") or []:
        if c["id"] == sid:
            return c
    return None


def style_full_anchor(card: dict) -> str:
    a = str((card or {}).get("anchor") or "").strip()
    suf = STYLE_CONSISTENCY.get(str((card or {}).get("family") or ""), "")
    if a and suf and "角色一致性" not in a:
        a += suf
    return a


# 只属于人物的风格分句：生成场景/道具资产图时要去掉，避免空镜里冒出“同一张脸/皮肤毛孔”
_CHAR_ONLY_CLAUSE_RE = re.compile(
    r"角色一致性|同一张脸|任何角度|五官比例|角色|人物|皮肤|肤色|妆面|毛孔|绒毛|血色|五官|面部|脸部|脸|发型|眼神|表情|体型|双人|单人|群像|身姿|服饰|服装")
_NO_CHAR_KEEP_RE = re.compile(r"无人物|无人|没有人物|不出现.*人物|空镜")

# 人物/道具参考图是纯白底：风格锚句里与背景、光线、镜头构图、调色、场景氛围有关的分句要剔除；
# 只保留画风本体（笔触/线稿/材质/渲染/着色方式），再由系统统一追加纯白底棚拍指令。
_ASSET_NO_FRAME_CLAUSE_RE = re.compile(
    r"构图|取景|镜头|景深|视角|机位|仰拍|俯拍|平拍|远景|全景|中景|近景|特写|景别|"
    r"背景|前景|留白|三分线|画面|透视|展开|"
    r"布光|侧光|逆光|顶光|顺光|自然光|灯光|光源|光线|光照|照明|光影|阴影|投影|明暗|曝光|暗角|光斑|体积光|光束|"
    r"火光|暖灯|荧光灯|背光|发光|光效|仪表光|"
    r"体积雾|雾气|薄雾|烟雾|山雾|尘土|浮动|流动|风吹|"
    r"场景|建筑|街|城市|都市|空间|棚拍|低照度|照度|主光|补光|轮廓光|硬光|柔光|反射|霓虹|"
    r"天空|云层|植被|田园|小镇|压迫感|驾驶舱|推进器|运动模糊|动态线|"
    r"动作|晃动|手持摄影机|白平衡|颗粒|氛围|暧昧|疏离")
_ASSET_COLOR_CLAUSE_RE = re.compile(
    r"调色|色调|低饱和|配色|色彩|颜色|主调|色对比|色板|主色|点染|暗部|亮部|高饱和|饱和度|对比|为主|光比|柔和光|"
    r"洋红|青绿|青蓝|粉金|粉紫|奶油|米白|浅杏|雾蓝|暖金|墨绿|黛青|绛红|赭石|米黄|冷白|冷蓝|警示橙")
_PROP_STYLE_EXTRA_RE = re.compile(r"兵器|盔甲")


def _asset_anchor_bad(c: str, group: str) -> bool:
    if _ASSET_NO_FRAME_CLAUSE_RE.search(c) or _ASSET_COLOR_CLAUSE_RE.search(c):
        return True
    if group == "props":
        if _CHAR_ONLY_CLAUSE_RE.search(c) or _PROP_STYLE_EXTRA_RE.search(c):
            return True
    if group == "characters" and re.search(r"道具为|道具", c):
        return True
    return False


def style_anchor_for_asset(card: dict, group: str = "characters") -> str:
    """资产用风格锚句：
    - 场景：保留环境/光线/构图风格，只剔除只属于人物的分句；
    - 人物/道具：只保留画风本体与材质/笔触，剔除背景/光线/构图/调色/场景/道具等会污染纯白底参考图的词。"""
    base = str((card or {}).get("anchor") or "").strip()
    if not base:
        return ""
    segs = []
    first_done = False
    for seg in re.split(r"[；;]", base):
        kept = []
        for clause in re.split(r"[，,]", seg):
            c = clause.strip()
            if not c:
                continue
            if group == "scenes":
                if _NO_CHAR_KEEP_RE.search(c) or not _CHAR_ONLY_CLAUSE_RE.search(c):
                    kept.append(c)
                continue
            if not first_done:
                first_done = True
                m = re.match(r"^([^：:]+)[：:](.+)$", c)
                if m:
                    title, desc = m.group(1).strip(), m.group(2).strip()
                    if desc and not _asset_anchor_bad(desc, group):
                        kept.append(title + "：" + desc)
                    else:
                        kept.append(title)
                    continue
            if _asset_anchor_bad(c, group):
                continue
            kept.append(c)
        if kept:
            segs.append("，".join(kept))
    anchor = "；".join(segs)
    if group == "scenes":
        anchor = re.sub(r"写实真人", "写实", anchor)
        anchor = re.sub(r"真人(?=电影|剧|实拍)", "", anchor)
    return anchor


def resolve_project_style(cards, proj, asset_group: str = "") -> dict:
    sid = str(((proj or {}).get("style") if isinstance(proj, dict) else "") or "").strip()
    card = style_card(cards, sid) or style_card(cards, default_style_id(cards))
    if not card:
        return {"id": FALLBACK_STYLE_ID, "label": "写实真人", "family": "realistic", "group": "live_action", "anchor": ""}
    anchor = style_anchor_for_asset(card, asset_group) if asset_group in ("characters", "props", "scenes") else style_full_anchor(card)
    return {"id": card["id"], "label": card["label"], "family": card["family"], "group": card["group"],
            "anchor": anchor}


def styles_payload(cards) -> dict:
    items = []
    for c in (cards or {}).get("styles") or []:
        it = dict(c)
        it["family_label"] = STYLE_FAMILY_LABELS.get(c["family"], c["family"])
        it["group_label"] = STYLE_GROUP_LABELS.get(c["group"], c["group"])
        items.append(it)
    return {"ok": True, "default": default_style_id(cards), "families": STYLE_FAMILY_LABELS,
            "groups": STYLE_GROUP_LABELS, "styles": items}


def prepend_style(prompt: str, anchor: str) -> str:
    """把风格锚句放在生图提示词最前面（已有锚句不重复加）。"""
    p = str(prompt or "").strip()
    anchor = str(anchor or "").strip()
    if not anchor:
        return p
    if anchor[:28] and anchor[:28] in p:
        return p
    return (anchor + "\n" + p) if p else anchor