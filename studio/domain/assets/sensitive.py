"""敏感资产（尸体/尸身/首级等会被出图模型审核拒绝）的合规视觉替代（纯函数）。"""
import re

from .. import style_cards as _sc

# ===== 敏感资产合规替代（尸体/尸身/首级等会被出图模型审核拒绝，或 LLM 直接留空） =====
# 出图时绝不写血腥/尸体/断头字眼，改用安全的视觉替代：
#   - 遗体/尸身 → 素白麻布完整覆盖的平卧身形（头部位置全部遮盖、只见衣摆与布靴）
#   - 首级/断头 → 封闭的深色漆木长匣（史书里的“函封”，白布包裹、麻绳捆扎）
_SENSITIVE_HEAD_NAME_RE = re.compile(r"首级|头颅|人头|断头|斩首|砍头|人头匣|函首")
_SENSITIVE_BODY_NAME_RE = re.compile(r"尸身|尸体|尸首|死尸|遗骸|遗体|无头尸|无头")
_GORE_TEXT_RE = re.compile(
    r"无头|断头|断口|断颈|颈部断|尸身|尸体|尸首|死尸|遗体|遗骸|首级|头颅|人头|"
    r"血腥|血迹|血污|鲜血|血液|血肉|带血|沾血|伤口|创口|断面|内脏|残肢|残躯|斩首|砍头|割喉|剖开")
_SAFE_PROXY_CORE = {
    "covered_body": "素白麻布完整覆盖的平卧身形，头部位置完全遮盖，只露出深褐色旧战袍下摆与黑色布靴，布面平整干净，无人物面部、无裸露皮肤",
    "head_box": "一只封闭的深色漆木长匣，匣盖严合，匣身用素白麻布包裹并以麻绳十字捆扎，木纹清晰，漆面旧化，无人物",
}
_SAFE_PROXY_DIRECTIVE = {
    "covered_body": "合规概念示意图：平卧在纯白无缝背景上的白布覆盖身形，全身完整入画，无人物面部、无裸露皮肤、无场景、无其他人物，画面整洁干净，柔和均匀棚拍光，无文字无水印",
    "head_box": "合规道具示意图：木匣完整居中展示，纯白无缝背景，无人物、无手、无其他道具、无台面布景，柔和均匀棚拍光，画面干净，无文字无水印",
}
_CHAR_GROUP_RE = re.compile(r"群像|一队|一列|多名|数名|十余名|八名|几名|众人|群臣|百姓|人群")


def sensitive_asset_proxy_kind(name: str = "", prompt: str = "") -> str:
    """命中敏感资产时返回合规替代类型：covered_body / head_box；否则空字符串。"""
    n = str(name or "")
    if _SENSITIVE_HEAD_NAME_RE.search(n):
        return "head_box"
    if _SENSITIVE_BODY_NAME_RE.search(n):
        return "covered_body"
    p = str(prompt or "")
    if re.search(r"尸身|尸体|尸首|死尸|遗骸|无头", p):
        if _SENSITIVE_HEAD_NAME_RE.search(p) and not re.search(r"尸身|尸体|遗体", p):
            return "head_box"
        return "covered_body"
    return ""


def _is_group_character(core: str, name: str = "") -> bool:
    return bool(_CHAR_GROUP_RE.search("%s %s" % (name or "", core or "")))


def proxy_style_anchor(proj, group: str = "characters", cards=None) -> str:
    """合规替代图只保留画风本身（写实/水墨等），剔掉皮肤/布光/镜头/构图等会干扰的词。"""
    try:
        anchor = _sc.resolve_project_style(cards, proj, group).get("anchor") or ""
    except Exception:
        anchor = ""
    keep = []
    for c in re.split(r"[；;，,\n]+", str(anchor or "")):
        c = c.strip()
        if not c:
            continue
        if re.search(r"皮肤|毛孔|绒毛|血色|妆容|妆面|五官|发型|发丝|服装|衣料|布料|皮革|金属|人物|角色|人脸|"
                     r"镜头|景深|构图|三分线|布光|轮廓光|光源|光线|光照|调色|青橙|阴影|高光|反光|日光", c):
            continue
        if c not in keep:
            keep.append(c)
        if len(keep) >= 2:
            break
    if not keep and str((proj or {}).get("style") or "") == "real":
        keep = ["写实电影质感"]
    return "，".join(keep)


def asset_directive_text(group: str, core: str = "", name: str = "", proxy_kind: str = "") -> str:
    kind = proxy_kind or sensitive_asset_proxy_kind(name, core)
    if kind in _SAFE_PROXY_DIRECTIVE:
        return _SAFE_PROXY_DIRECTIVE[kind]
    if group == "characters":
        if _is_group_character(core, name):
            return ("角色群像定妆照：多人并排正面全身站立，队列整齐，正面平视镜头，每个人头顶到脚底完整入画，"
                    "纯白无缝背景，无场景、无道具、无其他人物，柔和均匀棚拍光，画面干净，无文字无水印")
        return ("角色定妆照：正面全身站立，双臂自然下垂，平视镜头，头顶到脚底完整入画，"
                "纯白无缝背景，无场景、无道具、无其他人物，柔和均匀棚拍光，画面干净，无文字无水印")
    if group == "props":
        return ("道具单体图：完整居中展示，纯白无缝背景，无人物、无手、无其他道具、无台面布景，"
                "柔和均匀棚拍光，画面干净，无文字无水印")
    return "场景空镜：无人物、无文字、无水印"