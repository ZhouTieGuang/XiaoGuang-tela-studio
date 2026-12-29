"""分镜领域纯函数：大纲解析、镜号重排、资产/说话人合并、分镜 JSON 清洗（LLM 输出 -> 项目结构）。

只做结构清洗 + 能就地修的小问题（镜号/资产编号/槽位/帧数吸附），其余写成 issues 返回；
不做内容质量评审。资产提示词整理通过 normalize_prompt 回调注入（默认用无风格卡版本）。
"""
import json
import re

from ..assets.normalize import (
    normalize_asset_prompt as _pure_normalize_asset_prompt,
    sanitize_asset_core as _sanitize_asset_core,
)
from ..media import snap_frames, snap_frames_raw
from .schema import ASSET_GROUPS, MAX_SHOT_REFS, PROMPT_SECTIONS


def _default_normalize_prompt(prompt, group, proj=None, code="", name=""):
    return _pure_normalize_asset_prompt(prompt, group, proj=proj, code=code, name=name, cards=None)


def _mock_six_part(sc_name, a1, a2, dialogue=None, speaker=None, tail_from=None):
    """按技能规范拼一段保证能过校验的六段式 mock prompt。"""
    dlg_line = ""
    if dialogue and speaker:
        dlg_line = "1.4s <Subject 1> (%s) %s说道：<d>[Chinese] %s</d> " % (speaker["id"], speaker["name"], dialogue)
    tail_def, tail_ret = "", ""
    if tail_from:
        tail_def = ("<Subject 3>: <Picture 4> 本镜硬首帧（上一镜结束帧）：第 0 帧以该首帧为准，"
                    "保持其景别、构图、人物站位、朝向与场景布局；后续动作从首帧自然延续。\n")
        tail_ret = ("<Subject 3> (贯穿 [Shot 1]): 首帧承接上一镜尾帧的构图、景别、站位与朝向 "
                    "from <Picture 4>.\n")
    summary_prefix = "[keyframe completion + reference generation]" if tail_from else "[reference generation]"
    return ("subject_definitions:\n"
            "<Scene 1>: <Picture 1> %s空镜，低饱和青绿基调，光影方向自画左。\n"
            "<Subject 1>: <Picture 2> %s全身基准，立于%s中。\n"
            "<Subject 2>: <Picture 3> %s特写基准。\n"
            + tail_def +
            "\nsummary:\n"
            + summary_prefix + " %s一场的核心交锋镜头。\n"
            "\nretention_analysis:\n"
            "<Scene 1> (贯穿 [Shot 1]): 场景结构与光影方向全程一致 fully_preserved from <Picture 1>.\n"
            "<Subject 1> (贯穿 [Shot 1]): %s外观特征不变 fully_preserved from <Picture 2>.\n"
            "<Subject 2> (贯穿 [Shot 1]): %s特征不变 fully_preserved from <Picture 3>.\n"
            + tail_ret +
            "\ndetailed_description:\n"
            "[Shot 1] 【开头状态】%s立于%s中段，面朝画右，%s在其手边或身侧。0.5s 镜头低角度缓慢推近。1.0s %s抬手做出动作，衣摆轻扬。"
            + dlg_line +
            "1.8s 对面%s做出回应动作，二人对峙。2.2s 镜头小幅横移保持两人（物）同框。2.7s %s收势站定，尘埃微起。3.2s 画面渐稳，对峙收尾。\n"
            "【物理反馈】衣摆随动作轻摆，地面微尘翻卷，器物反光随移动变化。\n"
            "【结束状态】%s立于原地，与%s对峙收尾，姿态安定。画面无字幕、无水印。\n"
            "\noverall_soundscape:\n"
            "环境风声、地面摩擦与器物轻响，无对白。\n"
            "\nnon_diegetic_music: N/A") % (
        sc_name, a1["name"], sc_name, a2["name"],
        a1["name"],
        a1["name"], a2["name"],
        a1["name"], sc_name, a2["name"], a1["name"], a2["name"], a1["name"],
        a1["name"], a2["name"])


def mock_scene_storyboard(scene, assets, speakers):
    """mock：按场生成 2 镜（复用全局资产，保证能过校验）。"""
    s_id = scene.get("id") or "S01"
    idx = 0
    try:
        idx = int(re.sub(r"\D", "", s_id) or 1) - 1
    except ValueError:
        pass
    sc_codes = [a["code"] for a in assets.get("scenes", [])]
    c_codes = [a["code"] for a in assets.get("characters", [])]
    p_codes = [a["code"] for a in assets.get("props", [])]
    amap = {}
    for g in ("characters", "props", "scenes"):
        for a in assets.get(g, []):
            amap[a["code"]] = a
    sc = amap.get(sc_codes[idx % len(sc_codes)] if sc_codes else "SC01",
                  {"code": "SC01", "name": "场景"})
    a1 = amap.get(c_codes[idx % len(c_codes)] if c_codes else "C01",
                  {"code": "C01", "name": "主角"})
    rest_c = [c for c in c_codes if c != a1["code"]]
    a2 = amap.get(rest_c[idx % len(rest_c)], None) if rest_c else None
    if a2 is None:
        a2 = amap.get(p_codes[idx % len(p_codes)] if p_codes else "P01",
                      {"code": "P01", "name": "道具"})
    spk = speakers[0] if speakers else {"id": "S1", "name": "主角"}
    has_dlg = (idx % 2 == 1)
    dlg = "此计，可破曹操。" if has_dlg else ""
    shots = [
        {"id": "SH01", "scene": s_id, "title": (scene.get("title") or "本场") + "·起势",
         "frames": 107,
         "refs": [{"slot": 1, "asset": sc["code"], "name": sc["name"], "reuse": True},
                  {"slot": 2, "asset": a1["code"], "name": a1["name"], "reuse": idx > 0},
                  {"slot": 3, "asset": a2["code"], "name": a2["name"], "reuse": idx > 0}],
         "dialogue": [],
         "prompt": _mock_six_part(sc["name"], a1, a2),
         "start_state": "承接上场结尾" if idx > 0 else "本场开场，%s立于%s中段" % (a1["name"], sc["name"]),
         "end_state": "%s立于原地，与%s对峙收尾" % (a1["name"], a2["name"])},
        {"id": "SH02", "scene": s_id, "title": (scene.get("title") or "本场") + "·收束",
         "frames": 124,
         "refs": [{"slot": 1, "asset": sc["code"], "name": sc["name"], "reuse": True},
                  {"slot": 2, "asset": a1["code"], "name": a1["name"], "reuse": True},
                  {"slot": 3, "asset": a2["code"], "name": a2["name"], "reuse": True},
                  {"slot": 4, "type": "prev_tail", "from_shot": "SH01", "asset": "TAIL_SH01",
                   "name": "上一镜结束帧", "reuse": False}],
         "dialogue": [{"speaker": spk["id"], "text": dlg}] if has_dlg else [],
         "prompt": _mock_six_part(sc["name"], a1, a2,
                                  dialogue=dlg if has_dlg else None,
                                  speaker=spk if has_dlg else None,
                                  tail_from="SH01"),
         "start_state": "承接上镜：" + ("%s立于原地，与%s对峙" % (a1["name"], a2["name"])),
         "end_state": "本场收束，钩子留给下一场"},
    ]
    return shots

def parse_outline(text):
    """解析大纲文本 -> (标题, scenes[])。"""
    title = ""
    scenes = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^《(.+?)》", line)
        if m and not title:
            title = m.group(1).strip()[:80]
            continue
        m = re.match(r"^(S\d{1,2})\s*[｜|]\s*(.+?)\s*[｜|]\s*(.+)$", line)
        if m:
            scenes.append({"id": m.group(1).upper(), "title": m.group(2).strip()[:40],
                           "gist": m.group(3).strip()[:300], "script": "", "confirmed": False,
                           "shots": [], "validation": {}, "generated": False})
    return title, scenes


def global_shot_no(proj):
    mx = 0
    for sc in proj.get("scenes", []) if isinstance(proj.get("scenes"), list) else []:
        for s in sc.get("shots", []) if isinstance(sc, dict) and isinstance(sc.get("shots"), list) else []:
            m = re.match(r"SH(\d+)", str(s.get("id") or ""))
            if m:
                mx = max(mx, int(m.group(1)))
    return mx


def last_end_state(proj):
    for sc in reversed(proj.get("scenes", []) if isinstance(proj.get("scenes"), list) else []):
        if isinstance(sc, dict) and isinstance(sc.get("shots"), list):
            for s in reversed(sc["shots"]):
                if isinstance(s, dict) and s.get("end_state"):
                    return str(s["end_state"])
    return ""


def merge_assets(assets, raw_assets, proj=None, normalize_prompt=None):
    """把 LLM 返回的资产合并进全局资产库（已有编号不动），返回新增编号列表。"""
    norm = normalize_prompt or _default_normalize_prompt
    added = []
    raw = raw_assets if isinstance(raw_assets, dict) else {}
    for g in ("characters", "props", "scenes"):
        arr = assets.get(g) if isinstance(assets.get(g), list) else []
        have = {a.get("code") for a in arr if isinstance(a, dict)}
        for a in raw.get(g) if isinstance(raw.get(g), list) else []:
            if not isinstance(a, dict):
                continue
            code = re.sub(r"\s+", "", str(a.get("code") or "")).upper()
            if not code or code in have:
                continue
            aname = str(a.get("name") or "").strip()[:40] or code
            arr.append({"code": code, "name": aname,
                        "status": _norm_status(a.get("status")), "appears": "",
                        "image_prompt": norm(a.get("image_prompt"), g, proj=proj, code=code, name=aname)[:2000],
                        "negative": str(a.get("negative") or "").strip()[:1000],
                        "notes": str(a.get("notes") or "").strip()[:400],
                        "images": [], "picked": ""})
            have.add(code)
            added.append(code)
        assets[g] = arr
    return added


def merge_speakers(speakers, raw_speakers):
    added = []
    have = {s.get("id") for s in speakers if isinstance(s, dict)}
    for s in raw_speakers if isinstance(raw_speakers, list) else []:
        if not isinstance(s, dict):
            continue
        sid = re.sub(r"\s+", "", str(s.get("id") or "")).upper()
        if not re.fullmatch(r"S\d{1,2}", sid) or sid in have:
            continue
        speakers.append({"id": sid, "name": str(s.get("name") or "").strip()[:30] or sid})
        have.add(sid)
        added.append(sid)
    return added


def is_prev_tail_ref(r) -> bool:
    if not isinstance(r, dict):
        return False
    if str(r.get("type") or "").strip().lower() == "prev_tail":
        return True
    return str(r.get("asset") or "").strip().upper().startswith("TAIL_")


_PREV_TAIL_EXCLUDE = ("时间省略", "换景", "转至", "切至", "转场", "反打", "换主体", "另起", "跳切")


def ensure_scene_prev_tails(items):
    """给同一场内明确承接上一镜结束瞬间、但 LLM 漏写 prev_tail 的镜头自动补尾帧槽。

    LLM 常把对话对象/说话人切换误当“换主体/反打”而省略 prev_tail（导致只有第一场
    第一镜附近能看到沿用上一帧）。这里按 start_state 判断：以“承接上一镜/上镜”开头、
    且不是换景/时间跳跃/反打时，自动在 refs 末尾补 prev_tail。已有尾帧或 refs 已满的跳过。
    """
    added = []
    for i in range(1, len(items)):
        s, prev = items[i], items[i - 1]
        if not isinstance(s, dict) or not isinstance(prev, dict):
            continue
        refs = s.get("refs")
        refs = list(refs) if isinstance(refs, list) else []
        if any(is_prev_tail_ref(r) for r in refs):
            s["refs"] = refs
            continue
        if len(refs) >= MAX_SHOT_REFS:
            continue
        ss = str(s.get("start_state") or "").strip()
        if not re.match(r"^承接(?:上一镜|上镜|上一镜头)", ss):
            continue
        if any(k in ss for k in _PREV_TAIL_EXCLUDE):
            continue
        prev_id = re.sub(r"\s+", "", str(prev.get("id") or "")).upper()
        if not prev_id:
            continue
        refs.append({"slot": len(refs) + 1, "type": "prev_tail", "from_shot": prev_id,
                     "asset": "TAIL_" + prev_id, "name": "上一镜结束帧", "reuse": False})
        s["refs"] = refs
        added.append((s.get("id"), prev_id))
    return added


def renumber_scene_shots(raw_shots, start_no):
    items, mapping, n = [], {}, start_no
    for s in raw_shots:
        if not isinstance(s, dict):
            continue
        s = dict(s)
        old = re.sub(r"\s+", "", str(s.get("id") or "")).upper()
        new = "SH%02d" % n
        if old:
            mapping[old] = new
        s["id"] = new
        items.append(s)
        n += 1
    # prev_tail 的 from_shot 是 LLM 写的本场局部镜号，重编号后映射为全局镜号
    for s in items:
        refs = s.get("refs")
        if not isinstance(refs, list):
            continue
        new_refs = []
        for r in refs:
            if not is_prev_tail_ref(r):
                new_refs.append(r)
                continue
            r2 = dict(r)
            r2["type"] = "prev_tail"
            old = re.sub(r"\s+", "", str(r2.get("from_shot") or "")).upper()
            if not old:
                am = re.match(r"^TAIL[_-]?(SH\d+)$", str(r2.get("asset") or "").upper())
                old = am.group(1) if am else ""
            if old in mapping:
                r2["from_shot"] = mapping[old]
            elif old:
                r2["from_shot"] = old
            r2["asset"] = "TAIL_" + (r2.get("from_shot") or "")
            r2["name"] = "上一镜结束帧"
            new_refs.append(r2)
        s["refs"] = new_refs
    ensure_scene_prev_tails(items)
    return items, n

def _norm_status(v):
    v = str(v or "").strip()
    if v in ("existing", "need_image", "optional"):
        return v
    if "需出图" in v or v == "need":
        return "need_image"
    if "可选" in v or v == "optional2":
        return "optional"
    return "existing"


def _han_count(text):
    return len(re.findall(r"[\u4e00-\u9fff]", text or ""))

def _clean_assets(assets, issues, proj=None, normalize_prompt=None):
    norm = normalize_prompt or _default_normalize_prompt
    out = {"characters": [], "props": [], "scenes": []}
    codes = set()
    if not isinstance(assets, dict):
        issues.append("assets 缺失或格式不对（应为 characters/props/scenes 三组）")
        return out, codes
    for g, prefix, _label in ASSET_GROUPS:
        arr = assets.get(g) if isinstance(assets.get(g), list) else []
        seen = set()
        for i, a in enumerate(arr[:80]):
            if not isinstance(a, dict):
                continue
            code = re.sub(r"\s+", "", str(a.get("code") or "")).upper()
            if not re.fullmatch(prefix + r"\d{2}", code):
                issues.append("资产编号「%s」不符合 %sNN 格式（%s 第 %d 条）" % (code or "空", prefix, g, i + 1))
                continue
            if code in seen:
                issues.append("资产编号重复：%s" % code)
                continue
            seen.add(code)
            aname = str(a.get("name") or "").strip()[:40] or code
            out[g].append({
                "code": code,
                "name": aname,
                "status": _norm_status(a.get("status")),
                "appears": str(a.get("appears") or "").strip()[:200],
                "image_prompt": norm(a.get("image_prompt"), g, proj=proj, code=code, name=aname)[:2000],
                "negative": str(a.get("negative") or "").strip()[:1000],
                "notes": str(a.get("notes") or "").strip()[:400],
            })
        codes.update(seen)
    if not any(out[g] for g, _p, _l in ASSET_GROUPS):
        issues.append("资产库为空：每个 <Picture N> 都必须对应资产库中的一张图")
    return out, codes


def build_asset_map(assets):
    """asset code -> (group, asset)，供分镜从资产库统一提取外观描述。"""
    amap = {}
    if not isinstance(assets, dict):
        return amap
    for g, _prefix, _label in ASSET_GROUPS:
        for a in assets.get(g) or []:
            if isinstance(a, dict) and a.get("code"):
                amap[str(a["code"]).strip().upper()] = (g, a)
    return amap


def _asset_appearance(asset, group):
    """从资产库提取纯外观描述：优先用资产 image_prompt 清洗后的核心内容，空则退回 notes。"""
    if not isinstance(asset, dict):
        return ""
    core = _sanitize_asset_core(str(asset.get("image_prompt") or ""), group)
    if core:
        return core.strip("。")
    return str(asset.get("notes") or "").strip().strip("。")


def _speaker_voice_identity(asset):
    """从角色资产外观派生简短声音身份（角色类型、年龄、性别），供本镜首次发声时锚定音色。

    只取资产 image_prompt 清洗后的核心描述，不拿 notes 充当声音特征；资产有显式 voice 时优先。
    """
    if not isinstance(asset, dict):
        return ""
    explicit = str(asset.get("voice") or "").strip()
    if explicit:
        return explicit.strip("。")
    core = _sanitize_asset_core(str(asset.get("image_prompt") or ""), "characters")
    if not core:
        return ""
    clauses = [c.strip() for c in re.split(r"[，,。；;]", core) if c.strip()]
    kept = []
    for c in clauses[:4]:
        if kept and len("，".join(kept)) >= 22:
            break
        kept.append(c)
        if re.search(r"[一二三四五六七八九十百\d]+岁", c) or len(kept) >= 2:
            break
    if not kept:
        return ""
    voice = "男声"
    if re.search(r"女|妇|娘|姐|母|婆|嫂|妹|姑", core):
        voice = "女声"
    if re.search(r"童|幼|孩|婴儿|少年|少女", core) and not re.search(r"青年|壮|中年|老年", core):
        voice = "童声"
    return "，".join(kept + [voice])


def _subject_sections(refs, asset_map):
    """按 refs 槽位与资产库生成 subject_definitions / retention_analysis。"""
    defs, rets = [], []
    for r in refs:
        slot = int(r.get("slot") or 0)
        if slot <= 0:
            continue
        if r.get("type") == "prev_tail":
            subj = slot - 1
            defs.append(
                "<Subject %d>: <Picture %d> 本镜硬首帧（上一镜结束帧）：第 0 帧以该首帧为准，"
                "保持其景别、构图、人物站位、朝向与场景布局；后续动作从首帧自然延续。"
                % (subj, slot)
            )
            rets.append(
                "<Subject %d> (贯穿 [Shot 1]): 首帧承接上一镜尾帧的构图、景别、站位与朝向 "
                "from <Picture %d>." % (subj, slot)
            )
            continue
        code = str(r.get("asset") or "").strip().upper()
        is_custom = str(r.get("type") or "").strip().lower() == "custom" or not code
        group, asset = asset_map.get(code, ("", {}))
        name = str((asset or {}).get("name") or r.get("name") or code or ("参考图" if is_custom else "主体")).strip()
        appearance = "" if is_custom else _asset_appearance(asset, group)
        if slot == 1:
            body = appearance if (appearance and name in appearance) else (
                "%s，%s" % (name, appearance) if appearance else name)
            defs.append("<Scene 1>: <Picture 1> %s。" % body)
            rets.append(
                "<Scene 1> (贯穿 [Shot 1]): 场景布局、陈设与光影 fully_preserved from <Picture 1>."
            )
            continue
        subj = slot - 1
        if is_custom:
            defs.append("<Subject %d>: <Picture %d> %s。" % (subj, slot, name))
            rets.append(
                "<Subject %d> (贯穿 [Shot 1]): %s的外观与关键特征 fully_preserved from <Picture %d>."
                % (subj, name, slot)
            )
            continue
        body = appearance if (appearance and name in appearance) else (
            "%s，%s" % (name, appearance) if appearance else name)
        defs.append("<Subject %d>: <Picture %d> %s。" % (subj, slot, body))
        kind = "外观、服饰与配色" if group == "characters" else (
            "外观、材质与结构" if group == "props" else "外观与布局")
        rets.append(
            "<Subject %d> (贯穿 [Shot 1]): %s的%s fully_preserved from <Picture %d>."
            % (subj, name, kind, slot)
        )
    return "\n".join(defs), "\n".join(rets)


def _split_prompt_sections(prompt):
    found = []
    for sec in PROMPT_SECTIONS:
        m = re.search(r"(?m)^\s*%s" % re.escape(sec), prompt or "")
        if m:
            found.append((m.start(), m.end(), sec))
    found.sort()
    bodies = {}
    for i, (_st, en, sec) in enumerate(found):
        end = found[i + 1][0] if i + 1 < len(found) else len(prompt or "")
        bodies[sec] = (prompt or "")[en:end].strip()
    return bodies


def _speaker_name_map(speakers):
    out = {}
    if isinstance(speakers, dict):
        for sid, name in speakers.items():
            k = re.sub(r"\s+", "", str(sid or "")).upper()
            if k:
                out[k] = str(name or "").strip()
    elif isinstance(speakers, list):
        for sp in speakers:
            if not isinstance(sp, dict):
                continue
            k = re.sub(r"\s+", "", str(sp.get("id") or "")).upper()
            if k:
                out[k] = str(sp.get("name") or "").strip()
    return out


def _timeline_segment_start(prompt, tag_start):
    """台词标签之前最近一个时间码/镜头标记之后的位置，用于把可见主体锚点放到该句开头。"""
    pre = (prompt or "")[:tag_start]
    matches = list(re.finditer(r"(?:^|[\s。；;：:])(\d+(?:\.\d+)?s)\s*", pre))
    if matches:
        return matches[-1].end()
    matches = list(re.finditer(r"\[Shot\s*1\]\s*", pre))
    if matches:
        return matches[-1].end()
    nl = pre.rfind("\n")
    return nl + 1 if nl >= 0 else 0


def _bind_speaker_lines(prompt, refs, asset_map, speakers, dialogue):
    """把台词行确定性改写成 `<Subject N> (S#)`：Subject 指向本镜参考图，S# 保留全局音色编号。

    H3 Ref2VA 要求参考主体发声时同时保留视觉参考标签和说话人 ID；首次发声补资产派生的声音身份。
    """
    if not prompt or not isinstance(dialogue, list) or not dialogue:
        return prompt
    names = _speaker_name_map(speakers)
    if not names:
        return prompt
    char_by_name = {}
    for code, (g, a) in (asset_map or {}).items():
        if g == "characters" and isinstance(a, dict):
            nm = str(a.get("name") or "").strip()
            if nm:
                char_by_name[nm] = code
    by_sid = {}
    for sid, name in names.items():
        code = char_by_name.get(name)
        if not code:
            continue
        for r in refs or []:
            if not isinstance(r, dict) or is_prev_tail_ref(r):
                continue
            if str(r.get("asset") or "").strip().upper() != code:
                continue
            try:
                slot = int(r.get("slot") or 0)
            except (TypeError, ValueError):
                slot = 0
            if slot > 1:
                _g, asset = (asset_map or {}).get(code, ("characters", {}))
                by_sid[sid] = {"subject": slot - 1, "name": name,
                               "voice": _speaker_voice_identity(asset)}
            break
    used = set()
    infos = []
    for m in re.finditer(r"<d>(.*?)</d>", prompt, flags=re.S):
        inner = re.sub(r"^\[[^\]]+\]\s*", "", m.group(1).strip()).strip()
        di = next((i for i, d in enumerate(dialogue)
                   if i not in used and isinstance(d, dict)
                   and str(d.get("text") or "").strip() == inner), None)
        if di is None:
            continue
        used.add(di)
        sid = re.sub(r"\s+", "", str(dialogue[di].get("speaker") or "")).upper()
        if sid not in names:
            continue
        info = by_sid.get(sid) or {"subject": None, "name": names[sid], "voice": ""}
        infos.append({"start": m.start(), "end": m.end(), "sid": sid, "info": info,
                      "seg_start": _timeline_segment_start(prompt, m.start())})
    seen_sid = set()
    for info in infos:
        info["first"] = info["sid"] not in seen_sid
        seen_sid.add(info["sid"])
    for info in reversed(infos):
        sid = info["sid"]
        meta = info["info"]
        seg_start = info["seg_start"]
        seg = prompt[seg_start:info["start"]]
        voice = str(meta.get("voice") or "").strip()
        seg = re.sub(r"<Subject\s+\d+>\s*[（(]S\d+[）)]\s*", "", seg)
        seg = re.sub(r"^\s*[^\s（(\n]{1,30}\s*[（(]S\d+[）)]（画外[^）]*）\s*", "", seg)
        seg = re.sub(r"\s*[（(]%s[）)]\s*" % re.escape(sid), "", seg).lstrip()
        # 去掉上次组装写入的声音身份，保证重复预填/重算幂等
        if voice and seg.startswith(voice + "，"):
            seg = seg[len(voice) + 1:]
        else:
            seg = re.sub(r"^(?:[^，。\n]{1,30}，){0,3}(?:男声|女声|童声)，", "", seg)
        subject = meta.get("subject")
        if subject:
            anchor = "<Subject %d> (%s) " % (subject, sid)
            if info["first"] and voice:
                anchor += voice + "，"
        else:
            anchor = "%s (%s)" % (meta.get("name") or sid, sid)
            if info["first"] and voice:
                anchor += "（画外，%s） " % voice
            else:
                anchor += "（画外） "
        prompt = prompt[:seg_start] + anchor + seg + prompt[info["start"]:]
    return prompt


def _normalize_summary_prefix(prompt, has_tail):
    """含 prev_tail 硬首帧的镜头，summary 任务前缀统一为 keyframe completion + reference generation。"""
    text = str(prompt or "")
    if not has_tail or not text:
        return text
    return re.sub(
        r"(?m)^(summary:[ \t]*\n[ \t]*)\[reference generation\]",
        r"\1[keyframe completion + reference generation]",
        text,
        count=1,
    )


def compose_prompt_with_assets(prompt, refs, asset_map, speakers=None, dialogue=None):
    """分镜提示词只保留 LLM/用户写的正文四段，角色外观段统一由资产库生成并覆盖旧内容。"""
    defs, rets = _subject_sections(refs or [], asset_map or {})
    bodies = _split_prompt_sections(prompt)
    parts = ["subject_definitions:\n" + defs]
    if "summary:" in bodies:
        parts.append("summary:\n" + bodies["summary:"])
    parts.append("retention_analysis:\n" + rets)
    for sec in ("detailed_description:", "overall_soundscape:"):
        if sec in bodies:
            parts.append(sec + "\n" + bodies[sec])
    if "non_diegetic_music:" in bodies:
        body = bodies["non_diegetic_music:"]
        parts.append("non_diegetic_music:" + (" " + body if body else " N/A"))
    text = "\n\n".join(parts)
    text = _normalize_summary_prefix(text, any(is_prev_tail_ref(r) for r in (refs or [])))
    return _bind_speaker_lines(text, refs or [], asset_map or {}, speakers, dialogue)


def refresh_project_shot_prompts(proj):
    """按当前资产库与说话人表重算项目内所有分镜的外观段/台词锚点，返回改动镜数。"""
    asset_map = build_asset_map(proj.get("assets") if isinstance(proj, dict) else {})
    speaker_table = proj.get("speakers") if isinstance(proj, dict) else []
    changed = 0
    for sc in proj.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        for s in sc.get("shots") or []:
            if not isinstance(s, dict):
                continue
            old = str(s.get("prompt") or "")
            new = compose_prompt_with_assets(old, s.get("refs") or [], asset_map,
                                              speakers=speaker_table,
                                              dialogue=s.get("dialogue") or [])
            if new != old:
                s["prompt"] = new
                changed += 1
    return changed


def _clean_shot(s, idx, asset_codes, speaker_ids, issues, prev_sid=None, asset_map=None,
                speaker_table=None):
    sid = re.sub(r"\s+", "", str(s.get("id") or "")).upper()
    if not re.fullmatch(r"SH\d{2,}", sid):
        issues.append("第 %d 镜 id「%s」不符合 SHnn 格式，已按顺序改为 SH%02d" % (idx + 1, sid or "空", idx + 1))
        sid = "SH%02d" % (idx + 1)
    raw_frames = s.get("frames")
    if raw_frames in (None, ""):
        raw_frames = snap_frames(s.get("seconds")) or 107
    frames = snap_frames_raw(raw_frames)
    if frames != raw_frames:
        issues.append("%s frames=%s 不在 17k+5 网格，已吸附为 %d" % (sid, raw_frames, frames))
    refs, seen_slot_assets, tail_seen = [], set(), False
    raw_refs = s.get("refs") if isinstance(s.get("refs"), list) else []
    if not raw_refs:
        issues.append("%s 缺少 refs（场景空镜 + 每个主体各占一槽）" % sid)
    if len(raw_refs) > MAX_SHOT_REFS:
        issues.append("%s refs 共 %d 槽，超过工作台图片参考上限 %d 张，已截断"
                      % (sid, len(raw_refs), MAX_SHOT_REFS))
    for i, r in enumerate(raw_refs[:MAX_SHOT_REFS]):
        if not isinstance(r, dict):
            continue
        if is_prev_tail_ref(r):
            if tail_seen:
                issues.append("%s 只能有一个 prev_tail 尾帧槽位" % sid)
                continue
            tail_seen = True
            if prev_sid is None:
                issues.append("%s 是本场第一镜，不能引用上一镜尾帧（prev_tail 仅用于同场相邻镜承接）" % sid)
                continue
            if i != len(raw_refs) - 1 and len(raw_refs) <= MAX_SHOT_REFS:
                issues.append("%s prev_tail 必须放在 refs 最后一个槽位" % sid)
            from_sid = re.sub(r"\s+", "", str(r.get("from_shot") or "")).upper()
            if not from_sid:
                am = re.match(r"^TAIL[_-]?(SH\d+)$", str(r.get("asset") or "").upper())
                from_sid = am.group(1) if am else prev_sid
            if from_sid != prev_sid:
                issues.append("%s prev_tail 只能承接紧邻的上一镜 %s，已修正（原写 %s）"
                              % (sid, prev_sid, from_sid or "空"))
                from_sid = prev_sid
            refs.append({"slot": len(refs) + 1, "type": "prev_tail", "asset": "TAIL_" + from_sid,
                         "from_shot": from_sid, "name": "上一镜结束帧（%s）" % from_sid,
                         "reuse": False})
            continue
        code = re.sub(r"\s+", "", str(r.get("asset") or r.get("code") or "")).upper()
        if code not in asset_codes:
            issues.append("%s 引用的资产编号「%s」不在资产库中" % (sid, code or "空"))
        if code in seen_slot_assets:
            issues.append("%s 同一资产 %s 占多个槽位（一槽一图，禁止多物合图）" % (sid, code))
        seen_slot_assets.add(code)
        _group, asset = (asset_map or {}).get(code, ("", {}))
        refs.append({"slot": len(refs) + 1, "asset": code,
                     "name": str((asset or {}).get("name") or r.get("name") or "").strip()[:40],
                     "reuse": bool(r.get("reuse"))})
    tail = next((r for r in refs if r.get("type") == "prev_tail"), None)
    if tail and prev_sid is not None:
        if tail["slot"] != len(refs):
            issues.append("%s prev_tail 尾帧槽必须在 refs 最后一个槽位" % sid)
    slots = [r["slot"] for r in refs]
    if slots and slots != list(range(1, len(refs) + 1)):
        issues.append("%s refs 槽位不连续（应为 1..%d），已按顺序重排" % (sid, len(refs)))
        for i, r in enumerate(refs):
            r["slot"] = i + 1
    speakers = []
    for d in (s.get("dialogue") if isinstance(s.get("dialogue"), list) else [])[:8]:
        if not isinstance(d, dict):
            continue
        sp = re.sub(r"\s+", "", str(d.get("speaker") or "")).upper()
        if not re.fullmatch(r"S\d{1,2}", sp):
            issues.append("%s 台词说话人「%s」不符合 S# 格式" % (sid, sp or "空"))
        elif speaker_ids and sp not in speaker_ids:
            issues.append("%s 说话人 %s 不在全局说话人表中" % (sid, sp))
        speakers.append({"speaker": sp, "text": str(d.get("text") or "").strip()[:120]})
    raw_prompt = str(s.get("prompt") or "").strip()
    prompt = compose_prompt_with_assets(raw_prompt, refs, asset_map or {},
                                         speakers=speaker_table, dialogue=speakers)
    pos = -1
    for sec in PROMPT_SECTIONS:
        cur = prompt.find(sec)
        if cur < 0:
            issues.append("%s prompt 缺少 %s 段" % (sid, sec.rstrip(":")))
        elif cur < pos:
            issues.append("%s prompt 六段顺序不对：%s 应在其前" % (sid, sec.rstrip(":")))
        else:
            pos = cur
    if prompt:
        if "[Shot 1]" not in prompt:
            issues.append("%s detailed_description 缺少 [Shot 1] 开头" % sid)
        for mark in ("【开头状态】", "【物理反馈】", "【结束状态】"):
            if mark not in prompt:
                issues.append("%s prompt 缺少 %s 标记" % (sid, mark))
        if "画面无字幕" not in prompt:
            issues.append("%s 结束状态未写「画面无字幕、无水印」" % sid)
        m = re.search(r"<Scene\s*1>:\s*<Picture\s*(\d+)>", prompt)
        if not m or m.group(1) != "1":
            issues.append("%s 缺少「<Scene 1>: <Picture 1>」映射（场景空镜永远占第 1 槽）" % sid)
        elif len(refs) < 2:
            pass
        subj_defs = re.findall(r"^<Subject\s+(\d+)>:\s*<Picture\s+(\d+)>", prompt, re.M)
        for n, p in subj_defs:
            if int(p) != int(n) + 1:
                issues.append("%s subject_definitions 中 <Subject %s> 应对应 <Picture %d>，实际是 <Picture %s>"
                              % (sid, n, int(n) + 1, p))
        subj_ret = re.findall(r"^<Subject\s+(\d+)>\s*\(贯穿[^)]*\):[^.]*<Picture\s+(\d+)>", prompt, re.M)
        for n, p in subj_ret:
            if int(p) != int(n) + 1:
                issues.append("%s retention_analysis 中 <Subject %s> 应对应 <Picture %d>，实际是 <Picture %s>"
                              % (sid, n, int(n) + 1, p))
        scene_ret = re.findall(r"^<Scene\s*1>\s*\(贯穿[^)]*\):[^.]*<Picture\s*(\d+)>", prompt, re.M)
        for p in scene_ret:
            if p != "1":
                issues.append("%s retention_analysis 中 <Scene 1> 应对应 <Picture 1>，实际是 <Picture %s>" % (sid, p))
        used = set(re.findall(r"<Picture\s*(\d+)>", prompt))
        want = set(str(r["slot"]) for r in refs)
        if used != want:
            issues.append("%s prompt 用到的槽位 %s 与 refs 槽位 %s 不一致"
                          % (sid, "、".join(sorted(used, key=int)) or "无", "、".join(sorted(want, key=int)) or "无"))
        if tail:
            k = tail["slot"]
            m_subj = k - 1
            if not re.search(r"^<Subject\s+%d>:\s*<Picture\s+%d>[^\n]*上一镜结束帧" % (m_subj, k), prompt, re.M):
                issues.append("%s prev_tail 槽位应在 subject_definitions 写「<Subject %d>: <Picture %d> 中的上一镜结束帧…（仅承接状态，场景以 <Picture 1> 为准）」"
                              % (sid, m_subj, k))
        m_det = re.search(r"detailed_description:(.*?)(?:\n\s*overall_soundscape:|$)", prompt, re.S)
        m_over = re.search(r"overall_soundscape:(.*?)(?:\n\s*non_diegetic_music:|$)", prompt, re.S)
        if speakers and "<d>" not in prompt:
            issues.append("%s 有台词但 prompt 中没有 <d>…</d> 台词格式（应写在 detailed_description 时间线内）" % sid)
        elif speakers and m_det and "<d>" not in m_det.group(1):
            issues.append("%s 有台词但 detailed_description 时间线内没有 <d>…</d> 台词" % sid)
        if m_over and ("<d>" in m_over.group(1) or re.search(r"S\d+\s*[）)]\s*说道", m_over.group(1))):
            issues.append("%s 台词不能写在 overall_soundscape 段，应放在 detailed_description 时间线内" % sid)
        total_han = sum(_han_count(d["text"]) for d in speakers)
        max_han = int(frames / 24 * 4) + 2
        if total_han > max_han:
            issues.append("%s 对白共 %d 字，%0.2f 秒内念不完（最多约 %d 字），建议删词或加帧" % (sid, total_han, frames / 24.0, max_han))
    return {
        "id": sid,
        "scene": re.sub(r"\s+", "", str(s.get("scene") or "")).upper() or None,
        "title": str(s.get("title") or "").strip()[:40],
        "frames": frames,
        "refs": refs,
        "dialogue": speakers,
        "prompt": prompt,
        "start_state": str(s.get("start_state") or "").strip()[:200],
        "end_state": str(s.get("end_state") or "").strip()[:200],
    }


def build_storyboard_project(raw, proj=None, normalize_prompt=None):
    """LLM 原始 JSON -> 清洗后的项目结构（就地修复能修的，其余记为 issue）。"""
    if not isinstance(raw, dict):
        raise ValueError("输出不是 JSON 对象")
    issues = []
    shots_raw = raw.get("shots")
    if not isinstance(shots_raw, list) or not shots_raw:
        raise ValueError("shots 缺失或为空")
    speakers, speaker_ids, seen_s = [], set(), set()
    for sp in (raw.get("speakers") if isinstance(raw.get("speakers"), list) else [])[:20]:
        if not isinstance(sp, dict):
            continue
        sid = re.sub(r"\s+", "", str(sp.get("id") or "")).upper()
        if not re.fullmatch(r"S\d{1,2}", sid) or sid in seen_s:
            continue
        seen_s.add(sid)
        speakers.append({"id": sid, "name": str(sp.get("name") or "").strip()[:30]})
    speaker_ids = {s["id"] for s in speakers}
    if not speaker_ids:
        issues.append("speakers 全局说话人表为空（有台词时会校验不过）")
    assets, codes = _clean_assets(raw.get("assets"), issues, proj, normalize_prompt=normalize_prompt)
    asset_map = build_asset_map(assets)
    shots, seen_ids, prev_sid = [], set(), None
    for i, s in enumerate(shots_raw[:60]):
        if not isinstance(s, dict):
            continue
        shot = _clean_shot(s, len(shots), codes, speaker_ids, issues, prev_sid=prev_sid,
                           asset_map=asset_map, speaker_table=speakers)
        if shot["id"] in seen_ids:
            issues.append("镜号重复：%s" % shot["id"])
        seen_ids.add(shot["id"])
        shots.append(shot)
        prev_sid = shot["id"]
    if not shots:
        raise ValueError("分镜内容为空")
    if raw.get("_salvaged"):
        issues.insert(0, "上次输出在长度上限被截断，已自动救回 %d 个完整镜头；可能缺后面的镜，建议点「重新生成分镜」拿全量" % len(shots))
    if not issues:
        issues = []
    total_frames = sum(s["frames"] for s in shots)
    return {
        "title": str(raw.get("title") or "").strip()[:60] or "未命名项目",
        "speakers": speakers,
        "assets": assets,
        "shots": shots,
    }, {"issues": issues,
        "total_shots": len(shots),
        "total_frames": total_frames,
        "total_seconds": round(total_frames / 24.0, 2)}
