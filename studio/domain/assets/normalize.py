"""资产出图提示词整理（纯函数）：清洗成纯内容 + 统一追加定妆/纯白底/空镜指令与画幅。

风格库 registry（cards）由调用方传入（可传 None，此时不做风格锚句剔除）。
"""
import re

from .. import style_cards as _sc
from ..media import project_aspect_info
from .sensitive import (
    _SAFE_PROXY_CORE, _SAFE_PROXY_DIRECTIVE, _GORE_TEXT_RE, asset_directive_text,
    proxy_style_anchor, sensitive_asset_proxy_kind,
)


def asset_group_for_code(code: str) -> str:
    c = str(code or "").strip().upper()
    if c.startswith("SC"):
        return "scenes"
    if c.startswith("P"):
        return "props"
    return "characters"


ASSET_ASPECT_TEXT = {"characters": "9:16 竖构图", "props": "3:4 竖构图", "scenes": "9:16 竖构图"}
ASSET_ASPECT_INFO = {
    "characters": {"aspect": "9:16", "size": "768x1344"},
    "props": {"aspect": "3:4", "size": "896x1152"},
    "scenes": {"aspect": "9:16", "size": "768x1344"},
}


def asset_aspect_info(proj, group: str) -> dict:
    """人物/道具保持竖版参考图；场景空镜跟随项目画幅，便于宽屏/方屏项目使用。"""
    if group == "scenes":
        pi = project_aspect_info(proj)
        return {"aspect": pi["aspect"], "size": pi["scene_size"]}
    return ASSET_ASPECT_INFO.get(group) or ASSET_ASPECT_INFO["characters"]


def asset_aspect_text(proj, group: str) -> str:
    if group == "scenes":
        return project_aspect_info(proj)["scene_aspect"]
    return ASSET_ASPECT_TEXT.get(group, "9:16 竖构图")


# 画幅/比例/横竖屏 说明词：LLM 或旧数据写的可能与实际出图尺寸冲突，统一剥掉后按资产类型追加
_ASPECT_PHRASE_RE = re.compile(
    r"(?:(?<!\d)\d{1,2}\s*[:：]\s*\d{1,2}(?!\d)|横构图|竖构图|横屏|竖屏|横版|竖版|横画幅|竖画幅|宽银幕|横图|竖图|画幅比例|画幅)")
_CHAR_CONSISTENCY_TEXT_RE = re.compile(r"[；;，,\s]*(?:三维|二维)?角色一致性[:：][^。；;\n]*[。]?")
_CHAR_SAME_FACE_TEXT_RE = re.compile(r"[；;，,\s]*同一角色任何角度都保持同一张脸[。]?")

# 人物/道具/场景的统一出图规范（最终提示词和整理后的 image_prompt 都会带上）
ASSET_CHAR_CN_PREFIX = "中国古代人物，东亚华夏面孔，黑发黑眼，自然东亚肤色"
_CN_SETTING_RE = re.compile(
    r"战国|先秦|秦朝|秦末|秦汉|秦王|西汉|东汉|汉末|汉朝|三国|魏晋|南北朝|隋朝|唐朝|宋朝|元朝|明朝|清朝|民国|"
    r"古代|古装|朝服|官服|深衣|汉服|燕国|秦国|楚国|赵国|齐国|魏国|韩国|太子|皇帝|中国|华夏|中原|荆轲|秦始皇")


def _is_cn_setting(proj, text: str = "") -> bool:
    blob = " ".join([
        str((proj or {}).get("theme") or "") if isinstance(proj, dict) else "",
        str((proj or {}).get("name") or "") if isinstance(proj, dict) else "",
        str((proj or {}).get("title") or "") if isinstance(proj, dict) else "",
        str(text or ""),
    ])
    return bool(_CN_SETTING_RE.search(blob))


# 旧提示词里常见“从场景分镜里摘出来”的污染分句：背景/姿势/手持动作/光线/镜头/影调，整理时整句剔除
_CHAR_DROP_CLAUSE_RE = re.compile(
    r"背景|场景|环境|室内|室外|庭院|酒肆|街巷|街头|人群|远处|虚化|石阶|青石|青砖|地面|土坡|枯草|"
    r"墙面|窗户|窗外|木门|院门|房门|门框|门口|门廊|廊柱|建筑|天空|河面|殿内|"
    r"坐在|盘坐|侧坐|坐姿|坐于|跪坐|跪|蹲|躺|卧|站姿|站立|站在|立于|位于|分列|半身|侧身|身体|前倾|小跑|奔跑|行走|骑马|"
    r"双手|右手|左手|手指|指节|手背|手掌|手持|握|攥|捧|按|托|端着|端在|持剑|持刀|持着|膝上|横置|横放|横于|"
    r"目光低垂|低头|抬头|仰头|张口|呼喊|侧后|背对|回头|前扑|后退|姿态|被风吹|风吹乱|"
    r"顶光|侧光|逆光|顺光|布光|补光|轮廓光|自然光|光线|光照|光源|照亮|灯光|日光|晨光|暮光|阳光|天光|烛光|冷光|光下|泛冷光|光影|阴影|投影|高光|反光|"
    r"浅景深|景深|广角|镜头|构图|三分线|视角|机位|写实|电影质感|微距质感|细节清晰|"
    r"纯白背景|纯白底|纯灰背景|中性灰背景|灰色背景|无人物|空镜|"
    r"角色一致性|同一张脸|任何角度|五官比例|全身正面|正面全身|全身照|正面照|半身照|半身像|全身像|三视图|多视图|拼图|"
    r"中国古代人物|中国古人|东亚华夏|华夏面孔|东亚面孔|中国古人相貌|黑发黑眼|自然东亚肤色|双臂自然下垂|平视镜头|全身完整入画|"
    r"纯白无缝|无场景|无道具|无其他人物|柔和均匀棚拍光|棚拍光|角色定妆照|角色群像定妆照|道具单体图|正面站立|头顶到脚底|"
    r"完整入画|无手|无其他道具|无台面布景|画面干净|无文字|无水印|多人并排|队列整齐|完整居中|"
    r"皮肤偏白|肤色偏白|白皙|金发|卷发|蓝眼|绿眼|高鼻深目|络腮胡|欧美|西方面孔|外国人|混血|"
    r"高清|超清")
_PROP_DROP_CLAUSE_RE = re.compile(
    r"背景|场景|环境|室内|室外|地面|青砖|青石|石阶|台面|桌面|案上|桌上|麻布上|麻布背景|布上|远处|虚化|"
    r"人物|角色|手指|双手|右手|左手|一只手|手中|手持|手拿|被手|指节|握|攥|捧|拿|端着|端在|托|按|摆|横置|横放|横于|"
    r"放在|置于|平放|歪倒|侧卧|倒卧|斜靠|停于|"
    r"残留|浸湿|水痕|酒液|液体|血迹|旁边|散落|周围|旁置|"
    r"顶光|侧光|逆光|顺光|布光|补光|轮廓光|自然光|光线|光照|光源|照亮|灯光|日光|晨光|暮光|阳光|天光|烛光|冷光|光下|柔和光|光影|阴影|投影|短影|投下|高光|反光|"
    r"浅景深|景深|广角|镜头|构图|视角|机位|俯视|写实|电影质感|细节清晰|纯白背景|纯白底|纯灰背景|中性灰背景|灰色背景|无人物|空镜|"
    r"角色一致性|同一张脸|任何角度|全身|半身|正面照|正面图|正面视图|特写|"
    r"中国古代人物|中国古人|东亚华夏|华夏面孔|黑发黑眼|自然东亚肤色|"
    r"单体道具|完整居中|纯白无缝|无手|无其他道具|无台面布景|柔和均匀棚拍光|棚拍光|无其他人物|无场景|无道具|"
    r"角色定妆照|道具单体图|正面站立|头顶到脚底|完整入画|画面干净|无文字|无水印|多人并排|队列整齐|"
    r"泥土地|车辙|碎石|案后|夯土高台|冷调|高清|超清")
_CHAR_CUT_MARKERS = re.compile(r"(?:分列|站在|坐在|盘坐|侧坐|跪坐|端坐|立于|位于|列成|排成|停在|坐于)")
_PROP_CUT_MARKERS = re.compile(r"(?:停在|停于|放在|置于|横置|横放|斜靠|平放|倒卧|侧卧)")
_SCENE_STYLE_ONLY_RE = re.compile(
    r"无人物|无字幕|无文字|无水印|写实(?:电影)?质感|电影质感|微距质感|细节清晰|高清|超清|8k|4k|广角|空镜|无人", re.I)


def strip_aspect_phrases(text: str) -> str:
    """去掉提示词里的画幅/比例/横竖屏说明（如 16:9 横构图、9:16 竖屏），统一由系统按资产类型追加。"""
    s = str(text or "").strip()
    if not s:
        return ""
    kept = []
    for clause in re.split(r"[，,；;。\n]+", s):
        c = clause.strip()
        if not c:
            continue
        if _ASPECT_PHRASE_RE.search(c):
            rest = _ASPECT_PHRASE_RE.sub("", c)
            rest = re.sub(r"^[的、\s]+|[的、\s]+$", "", rest).strip()
            if not rest or not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", rest):
                continue
            if re.fullmatch(r"(?:画面|画幅|比例|构图|横|竖|版|屏|图)+", rest):
                continue
            kept.append(rest)
            continue
        kept.append(c)
    return "，".join(kept).strip("，")


def _strip_consistency_text(text: str) -> str:
    p = _CHAR_CONSISTENCY_TEXT_RE.sub("", str(text or ""))
    p = _CHAR_SAME_FACE_TEXT_RE.sub("", p)
    return p.strip()


def sanitize_asset_core(prompt: str, group: str) -> str:
    """把资产描述清洗成纯内容核心（不含画风/画幅/背景/姿势/镜头/纯白底指令等）。"""
    p = str(prompt or "").strip()
    if not p:
        return ""
    kept = []
    for clause in re.split(r"[，,；;。\n]+", p):
        c = clause.strip()
        if not c:
            continue
        c2 = _ASPECT_PHRASE_RE.sub("", c).strip(" 的、，；;")
        if not c2:
            continue
        if _GORE_TEXT_RE.search(c2):
            continue
        if group == "characters":
            if re.fullmatch(r"(?:全身|全身体|全身照|正面|正面照|半身|半身照)", c2):
                continue
            if _CHAR_DROP_CLAUSE_RE.search(c2):
                m = _CHAR_CUT_MARKERS.search(c2)
                if m:
                    pre = c2[:m.start()].strip("，,、 ")
                    if len(pre) >= 4 and not _CHAR_DROP_CLAUSE_RE.search(pre):
                        kept.append(pre)
                continue
            kept.append(c2)
        elif group == "props":
            if re.fullmatch(r"(?:全身|全身照|半身|半身照|正面|正面照|特写)", c2):
                continue
            if _PROP_DROP_CLAUSE_RE.search(c2):
                m = _PROP_CUT_MARKERS.search(c2)
                if m:
                    pre = c2[:m.start()].strip("，,、 ")
                    if len(pre) >= 4 and not _PROP_DROP_CLAUSE_RE.search(pre):
                        kept.append(pre)
                continue
            kept.append(c2)
        else:
            rest = _SCENE_STYLE_ONLY_RE.sub("", c2)
            rest = re.sub(r"[\s：:，,、；;。]+", "", rest)
            if not rest or rest == "场景":
                continue
            kept.append(c2)
    return "，".join(kept).strip("，")


def _asset_name_for_code(proj, code: str) -> str:
    code = str(code or "").strip().upper()
    ad = (proj or {}).get("assets") if isinstance(proj, dict) else {}
    if isinstance(ad, dict):
        for g in ("characters", "props", "scenes"):
            for a in (ad.get(g) or []):
                if isinstance(a, dict) and str(a.get("code") or "").upper() == code:
                    return str(a.get("name") or "")
    return ""


def _strip_style_anchor_text(p: str, proj, group: str, cards=None) -> str:
    p = str(p or "").strip()
    if not p:
        return ""
    sid = str(((proj or {}).get("style") if isinstance(proj, dict) else "") or "").strip()
    card = _sc.style_card(cards, sid) or _sc.style_card(cards, _sc.default_style_id(cards))
    anchors = []
    if card:
        anchors.extend([_sc.style_full_anchor(card), str(card.get("anchor") or "")])
    try:
        anchors.append(_sc.resolve_project_style(cards, proj, group).get("anchor") or "")
    except Exception:
        pass
    for cand in sorted({a.strip() for a in anchors if a and a.strip()}, key=len, reverse=True):
        if cand in p:
            p = p.replace(cand, "", 1).strip()
        elif len(cand) > 28 and cand[:28] in p:
            p = "\n".join(ln for ln in p.splitlines() if cand[:28] not in ln).strip()
    return p.strip(" \n，,；;")


def normalize_asset_prompt(prompt: str, group: str, proj=None, code: str = "", name: str = "", cards=None) -> str:
    """整理资产 image_prompt：清洗成纯内容（人物只留时代/人物外观，道具只留道具，场景只留空镜），
    再按资产类型追加正面全身/纯白底/空镜指令与正确画幅。幂等。"""
    p = str(prompt or "").strip()
    kind = sensitive_asset_proxy_kind(name, p)
    if kind:
        # 尸体/尸身/首级等敏感资产：强制改用合规视觉替代，忽略模型可能写出的血腥描述或空提示词
        core = _SAFE_PROXY_CORE[kind]
        return "，".join([core, _SAFE_PROXY_DIRECTIVE[kind],
                          asset_aspect_text(proj, group)])
    if not p:
        return ""
    if proj is not None:
        p = _strip_style_anchor_text(p, proj, group, cards)
    p = _strip_consistency_text(p)
    p = strip_aspect_phrases(p)
    core = sanitize_asset_core(p, group)
    if not core:
        return ""
    parts = []
    if group == "characters" and _is_cn_setting(proj, core):
        parts.append(ASSET_CHAR_CN_PREFIX)
    parts.append(core)
    parts.append(asset_directive_text(group, core, name, proxy_kind=kind))
    parts.append(asset_aspect_text(proj, group))
    return "，".join(parts)


def compose_asset_prompt(prompt: str, proj, code: str, cards=None) -> str:
    """生成资产图最终提示词：资产专用风格锚句 + 清洗后的纯内容 + 正面全身/纯白底/空镜指令 + 画幅。
    人物/道具纯白底、人物正面全身、场景空镜；支持重复调用（幂等）。"""
    group = asset_group_for_code(code)
    name = _asset_name_for_code(proj, code)
    p = str(prompt or "").strip()
    kind = sensitive_asset_proxy_kind(name, p)
    if kind:
        core = _SAFE_PROXY_CORE[kind]
        parts = []
        anchor = proxy_style_anchor(proj, group, cards)
        if anchor:
            parts.append(anchor)
        parts.append(core)
        parts.append(_SAFE_PROXY_DIRECTIVE[kind])
        parts.append(asset_aspect_text(proj, group))
        return "\n".join(parts)
    p = _strip_style_anchor_text(p, proj, group, cards)
    p = _strip_consistency_text(p)
    p = strip_aspect_phrases(p)
    core = sanitize_asset_core(p, group)
    if not core:
        return ""
    anchor = _sc.resolve_project_style(cards, proj, group).get("anchor") or ""
    if group == "characters" and _is_cn_setting(proj, core):
        core = ASSET_CHAR_CN_PREFIX + "，" + core
    parts = []
    if anchor:
        parts.append(anchor)
    parts.append(core)
    parts.append(asset_directive_text(group, core, name, proxy_kind=kind))
    parts.append(asset_aspect_text(proj, group))
    return "\n".join(parts)