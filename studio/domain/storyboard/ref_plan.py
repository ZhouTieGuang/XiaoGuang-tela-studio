"""参考图规划（纯函数）：由镜头 refs / 台词 / 画面描述推导在场人物，排出规范的槽位顺序。

槽位约定（与 tela-h3-storyboard 一致）：
  1. <Picture 1> 固定为场景资产（SC**，空镜）；
  2. 其后依次为在场人物（C**）、需要入镜的道具（P**），一槽一图；
  3. 可选 prev_tail 尾帧槽固定放最后一个槽位；
  4. 总槽位 ≤ MAX_SHOT_REFS（9）。
"""
import re

from .schema import ASSET_GROUP_KEYS, MAX_SHOT_REFS
from .normalize import _is_prev_tail_ref


def asset_index(project: dict) -> dict:
    """code -> {"code","name","group","status"}（来自 project.assets）。"""
    idx = {}
    assets = project.get("assets") if isinstance(project, dict) else {}
    if not isinstance(assets, dict):
        return idx
    for g in ASSET_GROUP_KEYS:
        for a in assets.get(g) or []:
            if not isinstance(a, dict):
                continue
            code = str(a.get("code") or "").strip().upper()
            if code and code not in idx:
                idx[code] = {"code": code, "name": str(a.get("name") or "").strip(),
                             "group": g, "status": str(a.get("status") or "")}
    return idx


def _shot_text(shot: dict) -> str:
    parts = [shot.get("prompt"), shot.get("start_state"), shot.get("end_state"), shot.get("title")]
    return "\n".join(str(p or "") for p in parts)


def _speaker_name(project: dict, code: str) -> str:
    code = str(code or "").strip().upper()
    for sp in (project.get("speakers") if isinstance(project, dict) else None) or []:
        if isinstance(sp, dict) and str(sp.get("id") or "").strip().upper() == code:
            return str(sp.get("name") or "").strip()
    return ""


def _mention(asset: dict, text: str) -> bool:
    name = str(asset.get("name") or "").strip()
    if len(name) < 2 or not text:
        return False
    return name in text


def resolve_shot_cast(shot: dict, project: dict) -> list:
    """推导镜头在场人物（只含 characters 资产），按 refs -> dialogue -> 画面描述 顺序去重。

    返回 [{"code","name","source"}]，source ∈ refs / dialogue / text。
    """
    idx = asset_index(project)
    out, seen = [], set()

    def add(code, source):
        info = idx.get(code)
        if not info or info["group"] != "characters" or code in seen:
            return
        seen.add(code)
        out.append({"code": code, "name": info["name"], "source": source})

    for r in shot.get("refs") or []:
        if _is_prev_tail_ref(r):
            continue
        add(str(r.get("asset") or r.get("code") or "").strip().upper(), "refs")
    for d in shot.get("dialogue") or []:
        if not isinstance(d, dict):
            continue
        sname = _speaker_name(project, d.get("speaker"))
        for code, info in idx.items():
            if info["group"] == "characters" and sname and info["name"] == sname:
                add(code, "dialogue")
    text = _shot_text(shot)
    for code, info in idx.items():
        if info["group"] == "characters" and _mention(info, text):
            add(code, "text")
    return out


def _plan_target_refs(shot: dict, project: dict, include_tail: bool = True):
    """按规划规则重建 refs（不含 list 截断），返回 (items, warnings)。"""
    idx = asset_index(project)
    warnings = []
    slots = []
    present = set()

    def add_asset(code, source_name=""):
        info = idx.get(code)
        if not info or code in present:
            return
        present.add(code)
        slots.append({"asset": code, "name": info["name"], "reuse": False, "source": info["group"]})

    # 1) 场景：优先 refs 里的第一个场景资产，其次画面描述里提到的场景资产
    raw_refs = [r for r in (shot.get("refs") or []) if isinstance(r, dict) and not _is_prev_tail_ref(r)]
    scene_code = ""
    for r in raw_refs:
        code = str(r.get("asset") or r.get("code") or "").strip().upper()
        if idx.get(code, {}).get("group") == "scenes":
            scene_code = code
            break
    if not scene_code:
        text = _shot_text(shot)
        for code, info in idx.items():
            if info["group"] == "scenes" and _mention(info, text):
                scene_code = code
                warnings.append("refs 未列场景资产，已按画面描述补入 %s" % code)
                break
    if scene_code:
        add_asset(scene_code)
    else:
        warnings.append("缺少场景资产（SC）：请在资产库补场景并在 refs 第 1 槽引用")

    # 2) 人物：refs -> dialogue -> 画面描述
    for c in resolve_shot_cast(shot, project):
        add_asset(c["code"])

    # 3) 道具：refs 中的道具，其次画面描述里提到的道具
    for r in raw_refs:
        code = str(r.get("asset") or r.get("code") or "").strip().upper()
        if idx.get(code, {}).get("group") == "props":
            add_asset(code)
    text = _shot_text(shot)
    for code, info in idx.items():
        if info["group"] == "props" and _mention(info, text):
            add_asset(code)

    # 保留原 refs 的 reuse 标记（便于复用已确认的布局）
    reuse_map = {}
    for r in raw_refs:
        code = str(r.get("asset") or r.get("code") or "").strip().upper()
        if code:
            reuse_map[code] = bool(r.get("reuse"))
    for s in slots:
        s["reuse"] = bool(reuse_map.get(s["asset"], False))

    # 4) prev_tail 尾帧槽固定最后
    tail = None
    if include_tail:
        for r in shot.get("refs") or []:
            if not _is_prev_tail_ref(r):
                continue
            from_sid = str(r.get("from_shot") or "").strip().upper()
            if not from_sid:
                m = re.match(r"^TAIL[_-]?(SH\d+)$", str(r.get("asset") or "").strip().upper())
                from_sid = m.group(1) if m else ""
            if from_sid:
                tail = {"type": "prev_tail", "asset": "TAIL_" + from_sid, "from_shot": from_sid,
                        "name": "上一镜结束帧（%s）" % from_sid, "reuse": False, "source": "prev_tail"}
            break

    # 5) 上限截断：超限时依次丢道具、人物末尾，最后才丢尾帧槽
    while len(slots) + (1 if tail else 0) > MAX_SHOT_REFS:
        drop_i = -1
        for i in range(len(slots) - 1, -1, -1):
            if slots[i]["source"] == "props":
                drop_i = i
                break
        if drop_i < 0:
            for i in range(len(slots) - 1, -1, -1):
                if slots[i]["source"] == "characters":
                    drop_i = i
                    break
        if drop_i < 0:
            if tail:
                warnings.append("参考图超过上限 %d 张，已移除 prev_tail 尾帧槽" % MAX_SHOT_REFS)
                tail = None
                continue
            break
        dropped = slots.pop(drop_i)
        warnings.append("参考图超过上限 %d 张，已移除 %s" % (MAX_SHOT_REFS, dropped["asset"]))

    refs = []
    for s in slots:
        refs.append({"slot": len(refs) + 1, "asset": s["asset"], "name": s["name"], "reuse": s["reuse"]})
    if tail:
        refs.append({"slot": len(refs) + 1, "type": "prev_tail", "asset": tail["asset"],
                     "from_shot": tail["from_shot"], "name": tail["name"], "reuse": False})
    return refs, warnings


def plan_ref_slots(shot: dict, project: dict, max_refs: int = MAX_SHOT_REFS, include_tail: bool = True) -> dict:
    """为单个镜头规划 refs 槽位。返回 {"refs": [...], "warnings": [...]}。"""
    refs, warnings = _plan_target_refs(shot, project, include_tail=include_tail)
    limit = max(1, min(int(max_refs or MAX_SHOT_REFS), MAX_SHOT_REFS))
    if len(refs) > limit:
        tail = [r for r in refs if r.get("type") == "prev_tail"]
        body = [r for r in refs if r.get("type") != "prev_tail"]
        keep_tail = tail if (tail and limit >= 2 and len(body) + 1 > limit) else []
        body = body[:max(0, limit - len(keep_tail))]
        for r in refs:
            if r not in body and r not in keep_tail:
                warnings.append("超过 max_refs=%d，已移除 %s" % (limit, r.get("asset")))
        refs = body + keep_tail
        for i, r in enumerate(refs):
            r = dict(r)
            r["slot"] = i + 1
            refs[i] = r
    return {"refs": refs, "warnings": warnings}


def build_ref_plan(project: dict, scene_id: str = None) -> dict:
    """整项目（或指定场次）的参考图规划。返回 {"ok", "shots": [{"id","scene","refs","warnings"}], "warnings"}。"""
    want = str(scene_id or "").strip().upper()
    out, all_warn = [], []
    for sc in (project.get("scenes") if isinstance(project, dict) else None) or []:
        if not isinstance(sc, dict):
            continue
        sc_id = str(sc.get("id") or "").strip()
        if want and sc_id.upper() != want:
            continue
        for s in sc.get("shots") or []:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            res = plan_ref_slots(s, project)
            out.append({"id": str(s.get("id")).strip().upper(), "scene": sc_id,
                        "refs": res["refs"], "warnings": res["warnings"]})
            all_warn.extend(["%s: %s" % (s.get("id"), w) for w in res["warnings"]])
    return {"ok": not all_warn, "shots": out, "warnings": all_warn}