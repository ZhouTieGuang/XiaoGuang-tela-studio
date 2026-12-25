# -*- coding: utf-8 -*-
"""镜头生视频预填：按分镜 refs 汇总参考图/上一镜尾帧（硬首帧），并适配 first_frame 提示词。"""
from __future__ import annotations

import os
import re as _re

from ..domain.media import project_video_size
from ..domain.storyboard.normalize import (
    build_asset_map,
    compose_prompt_with_assets,
    is_prev_tail_ref,
)
from .archive import tail_frame_image
from .image_store import image_paths


def find_shot_in_project(proj: dict, sid: str):
    sid = str(sid or "").strip().upper()
    for sc in (proj or {}).get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        for s in sc.get("shots") or []:
            if isinstance(s, dict) and str(s.get("id") or "").upper() == sid:
                return s
    return None


def strip_first_frame_start_facing(prompt: str) -> str:
    """硬首帧镜头的【开头状态】不再重复静态朝向/姿态：只保留“区域：人物名”，其余以首帧为准。
    兼容两种旧稿：规则更新前 LLM 写的“面朝左/退开半步/手扶车把”，以及之前只加了括号说明但没删朝向的稿子。"""
    p = str(prompt or "")
    di = p.find("detailed_description:")
    if di < 0:
        return p
    si = p.find("【开头状态】", di)
    if si < 0:
        return p
    start = si + len("【开头状态】")
    tail = p[start:]
    end_len = len(tail)
    mt = _re.search(r"(?<![\d.])\d+(?:\.\d+)?s", tail)
    if mt:
        end_len = mt.start()
    for stop in ("【物理反馈】", "【结束状态】", "\n"):
        j = tail.find(stop)
        if 0 <= j < end_len:
            end_len = j
    seg = tail[:end_len].strip()
    # 去掉旧版插在【开头状态】后的括号说明（之前只加说明没删朝向留下的）
    while seg.startswith("（") and "）" in seg:
        inner = seg[1:seg.find("）")]
        if any(w in inner for w in ("以首帧为准", "仅列", "人物朝向", "画面区域", "首帧")):
            seg = seg[seg.find("）") + 1:].strip()
        else:
            break
    # 从 subject_definitions 提取角色名（排除硬首帧槽本身）
    names = []
    for m in _re.finditer(r"<Subject\s+\d+>\s*:\s*<Picture\s+\d+>\s*([^\n，,。；;]+)", p[:di]):
        nm = m.group(1).strip()
        if nm and not _re.match(r"^(本镜硬首帧|上一镜|首帧)", nm) and nm not in names:
            names.append(nm)
    seg = seg.strip(" 。\t；;")
    mapping = []
    for c in _re.split(r"[；;。]", seg):
        c = c.strip(" \t。")
        if not c:
            continue
        mc = _re.match(r"^([^：:]{1,16})[：:]\s*(.+)$", c)
        if mc:
            loc, body = mc.group(1).strip(), mc.group(2)
            found = [nm for nm in names if nm in body]
            found.sort(key=lambda nm: body.find(nm))
            if found:
                mapping.append("%s：%s" % (loc, "、".join(found)))
    if mapping:
        new_seg = "【开头状态】" + "；".join(mapping) + "。朝向、姿态与景别以首帧为准。"
    else:
        new_seg = "【开头状态】画面内人物站位、朝向与景别以首帧为准。"
    return p[:si] + new_seg + tail[end_len:]


def adapt_prompt_for_first_frame(prompt: str, slot: int = 0) -> str:
    """把旧版「尾帧仅作参考、不复刻构图」提示词改成适配硬首帧 first_frame 的表述，并加首帧约束。
    prev_tail 槽固定为最后一个 <Picture N>；Tela 会把 first_frame 追加为同一个末尾 <Picture N>。"""
    p = str(prompt or "")
    pic = "<Picture %s>" % slot if slot else "首帧"
    p = _re.sub(
        r"中的上一镜结束帧，仅承接人物姿态、站位朝向、衣饰状态、道具位置与光线时刻；不复刻其景别、构图和虚化背景，场景空间、光色与布局以\s*<Picture 1>\s*为准。",
        "本镜硬首帧（上一镜结束帧）：起始画面严格保持其人物站位/朝向、姿态、衣饰状态、道具位置、景别、构图、场景布局与光线时刻；"
        "场景外观可参考 <Picture 1>，但不得改变首帧构图与人物站位；后续动作从该首帧画面自然延续，如需拉远/推近/移动镜头必须在时间线中写出连续运镜过程。",
        p,
    )
    p = _re.sub(
        r"仅承接上一镜尾帧的姿态、道具位置与光线时刻，不沿用其景别与构图\s+from\s+(<Picture \d+>)\.?",
        r"首帧严格承接上一镜尾帧的构图、景别、人物站位与姿态、道具位置与光线时刻 from \1.",
        p,
    )
    # 精简硬首帧映射/继承句（兼容之前写过的长版）
    p = _re.sub(
        r"(<Subject\s+\d+>\s*:\s*<Picture\s+\d+>\s*)本镜硬首帧（上一镜结束帧）：[^\n]*",
        r"\1本镜硬首帧（上一镜结束帧）：第 0 帧以该首帧为准，保持其景别、构图、人物站位、朝向与场景布局；后续动作从首帧自然延续。",
        p, count=1,
    )
    p = _re.sub(
        r"(<Subject\s+\d+>\s*\(贯穿 \[Shot 1\]\)): 首帧严格承接上一镜尾帧[^\n]*? from (<Picture \d+>)\.?",
        r"\1: 首帧承接上一镜尾帧的构图、景别、站位与朝向 from \2.",
        p, count=1,
    )
    marker = "【首帧约束】第 0 帧与 %s 硬首帧完全一致，保持其景别、构图、人物站位、朝向与场景布局。" % pic
    di = p.find("detailed_description:")
    if "【首帧约束】" not in p and di >= 0:
        si = p.find("[Shot 1]", di)
        if si >= 0:
            end = si + len("[Shot 1]")
            p = p[:end] + " " + marker + p[end:]
    elif di >= 0:
        # 旧版长【首帧约束】统一替换成精简句（保留第一句，去掉后面冗长的全程稳定性描述）
        p = _re.sub(r"【首帧约束】[^【\n]*?(?=【|\n)", marker + " ", p, count=1)
    if di >= 0:
        p = strip_first_frame_start_facing(p)
    return p


def shot_prefill_payload(cfg: dict, proj: dict, sid: str):
    """镜头生视频预填（独立函数，供 /story/prefill 与批量 worker 共用）。返回 (ok, payload_or_error)。"""
    sid = str(sid or "").strip().upper()
    found = find_shot_in_project(proj, sid)
    if found is None:
        return False, "镜头 %s 不存在" % sid
    refs, missing = [], []
    tail_iid, tail_slot = "", 0
    for r in found.get("refs") or []:
        if not isinstance(r, dict):
            continue
        if is_prev_tail_ref(r):
            from_sid = _re.sub(r"\s+", "", str(r.get("from_shot") or "")).upper()
            if not from_sid:
                am = _re.match(r"^TAIL[_-]?(SH\d+)$", str(r.get("asset") or "").upper())
                from_sid = am.group(1) if am else ""
            media = (proj.get("shot_media") or {}).get(from_sid) or {}
            vid = str(media.get("picked") or "").strip()
            if not vid and isinstance(media.get("videos"), list) and media["videos"]:
                vid = str(media["videos"][-1] or "").strip()
            iid = tail_frame_image(cfg, vid, from_sid) if vid else ""
            if iid and not tail_iid:
                tail_iid = iid
                try:
                    tail_slot = int(r.get("slot") or 0)
                except (TypeError, ValueError):
                    tail_slot = 0
            refs.append({"slot": r.get("slot"), "type": "prev_tail", "from_shot": from_sid,
                         "asset": "TAIL_" + from_sid, "name": "上一镜结束帧（%s）" % (from_sid or "?"),
                         "iid": iid, "vid": vid, "first_frame": bool(iid)})
            if not iid:
                missing.append("上一镜尾帧 %s（需先生成并绑定 %s 成片）" % (from_sid or "?", from_sid or "上一镜"))
            continue
        code = str(r.get("asset") or "").strip().upper()
        iid = str(r.get("iid") or "").strip()
        is_custom = str(r.get("type") or "").strip().lower() == "custom" or (not code and bool(iid))
        if is_custom:
            name = str(r.get("name") or "").strip()[:80] or "参考图"
            png, _meta, _part = image_paths(cfg, iid) if iid else ("", "", "")
            if not iid or not os.path.isfile(png):
                missing.append(name)
            refs.append({"slot": r.get("slot"), "type": "custom", "asset": "", "name": name, "iid": iid})
            continue
        a = None
        for g in ("characters", "props", "scenes"):
            for x in ((proj.get("assets") or {}).get(g) or []):
                if isinstance(x, dict) and str(x.get("code") or "").upper() == code:
                    a = x
                    break
            if a:
                break
        iid = (a or {}).get("picked") or ""
        refs.append({"slot": r.get("slot"), "asset": r.get("asset"),
                     "name": (a or {}).get("name") or r.get("name") or "", "iid": iid})
        if not iid:
            missing.append(str(r.get("asset") or ""))
    prompt = compose_prompt_with_assets(
        found.get("prompt") or "", found.get("refs") or [], build_asset_map(proj.get("assets")),
        speakers=proj.get("speakers") or [], dialogue=found.get("dialogue") or [],
    )
    if tail_iid:
        prompt = adapt_prompt_for_first_frame(prompt, tail_slot)
    return True, {"ok": True, "type": "shot", "id": sid, "prompt": prompt,
                  "frames": found.get("frames") or 107, "refs": refs, "missing": missing,
                  "size": project_video_size(proj),
                  "first_frame_iid": tail_iid, "first_frame_slot": tail_slot,
                  "first_frame_mode": bool(tail_iid)}
