"""项目 JSON 结构校验（纯函数，刻意收窄）。

只校验：
  1. JSON 结构：字段类型、必填容器（scenes/shots/refs/dialogue/assets/speakers/shot_media）；
  2. 引用存在性：refs.asset 在资产库中、dialogue.speaker 在说话人表、prev_tail.from_shot 是上一镜、
     shot_media 键是已存在的镜号；
  3. 模型硬约束：aspect 取值、frames 必须在 17k+5 网格、refs ≤ 9 且槽位连续、场景资产占第 1 槽、
     prev_tail 只能放最后且只能接同一场紧邻上一镜、资产/镜号编号格式与唯一性。

不做任何内容质量规则（六段式措辞、对白字数、站位描述等都不在这里校验），不限制 LLM 写法。
"""
import re

from .media import FRAME_GRID, PROJECT_ASPECT_INFO
from .storyboard.normalize import is_prev_tail_ref
from .storyboard.schema import ASSET_GROUP_KEYS, ASSET_PREFIX, ASSET_STATUSES, MAX_SHOT_REFS

SHOT_ID_FULL_RE = re.compile(r"^SH\d{2,}$")
SCENE_ID_FULL_RE = re.compile(r"^S\d{1,2}$")
SPEAKER_ID_FULL_RE = re.compile(r"^S\d{1,2}$")
PROJECT_ID_FULL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")


def _is_str(v) -> bool:
    return isinstance(v, str)


def _code_upper(v) -> str:
    return str(v or "").strip().upper()


def validate_project(project, media_ids=None) -> dict:
    """校验项目 JSON 结构。返回 {"ok": bool, "errors": [str], "warnings": [str]}。

    media_ids（可选）：已归档成片 id 集合；给出时校验 shot_media.picked 引用存在。
    """
    errors, warnings = [], []
    err = errors.append

    if not isinstance(project, dict):
        return {"ok": False, "errors": ["项目不是 JSON 对象"], "warnings": []}

    pid = project.get("id")
    if pid not in (None, "") and not PROJECT_ID_FULL_RE.match(str(pid)):
        err("项目 id 格式不对（应为小写字母/数字/-/_，2-40 位）：%r" % (pid,))
    for key in ("name", "title", "theme", "outline", "style"):
        if key in project and project[key] is not None and not _is_str(project[key]):
            err("%s 应为字符串" % key)
    if "aspect" in project and project.get("aspect") not in PROJECT_ASPECT_INFO:
        err("aspect 取值非法：%r（可选 %s）" % (project.get("aspect"), "/".join(PROJECT_ASPECT_INFO)))

    # ---- speakers ----
    speakers = project.get("speakers")
    speaker_ids = set()
    if speakers is not None and not isinstance(speakers, list):
        err("speakers 应为数组")
        speakers = []
    for i, sp in enumerate(speakers or []):
        if not isinstance(sp, dict):
            err("speakers[%d] 应为对象" % i)
            continue
        sid = _code_upper(sp.get("id"))
        if not SPEAKER_ID_FULL_RE.match(sid):
            err("speakers[%d].id 应为 S# 格式：%r" % (i, sp.get("id")))
            continue
        if sid in speaker_ids:
            err("说话人编号重复：%s" % sid)
        speaker_ids.add(sid)

    # ---- assets ----
    assets = project.get("assets")
    asset_codes = {}  # code -> group
    if assets is not None and not isinstance(assets, dict):
        err("assets 应为对象（characters/props/scenes）")
        assets = {}
    for g in ASSET_GROUP_KEYS:
        arr = (assets or {}).get(g)
        if arr is None:
            continue
        if not isinstance(arr, list):
            err("assets.%s 应为数组" % g)
            continue
        prefix = ASSET_PREFIX[g]
        seen = set()
        for i, a in enumerate(arr):
            if not isinstance(a, dict):
                err("assets.%s[%d] 应为对象" % (g, i))
                continue
            code = _code_upper(a.get("code"))
            if not re.fullmatch(prefix + r"\d{2}", code):
                err("资产编号「%s」不符合 %sNN 格式（%s 第 %d 条）" % (code or "空", prefix, g, i + 1))
                continue
            if code in seen or code in asset_codes:
                err("资产编号重复：%s" % code)
                continue
            seen.add(code)
            asset_codes[code] = g
            if not _is_str(a.get("name", "")):
                err("%s.name 应为字符串" % code)
            st = a.get("status")
            if st not in (None, "") and st not in ASSET_STATUSES:
                err("%s.status 取值非法：%r（可选 %s）" % (code, st, "/".join(ASSET_STATUSES)))
            imgs = a.get("images")
            if imgs is not None and not isinstance(imgs, list):
                err("%s.images 应为数组" % code)
            for k in ("image_prompt", "negative", "notes", "appears", "picked"):
                if k in a and a[k] is not None and not _is_str(a[k]):
                    err("%s.%s 应为字符串" % (code, k))

    # ---- scenes / shots ----
    scenes = project.get("scenes")
    shot_ids = set()
    shot_media_keys = set()
    if scenes is not None and not isinstance(scenes, list):
        err("scenes 应为数组")
        scenes = []
    scene_ids = set()
    for si, sc in enumerate(scenes or []):
        if not isinstance(sc, dict):
            err("scenes[%d] 应为对象" % si)
            continue
        sc_id = _code_upper(sc.get("id"))
        if sc_id:
            if not SCENE_ID_FULL_RE.match(sc_id):
                err("场次编号「%s」不符合 S## 格式" % sc_id)
            elif sc_id in scene_ids:
                err("场次编号重复：%s" % sc_id)
            scene_ids.add(sc_id)
        shots = sc.get("shots")
        if shots is None:
            shots = []
        if not isinstance(shots, list):
            err("scenes[%d].shots 应为数组" % si)
            continue
        prev_sid = None
        for k, s in enumerate(shots):
            if not isinstance(s, dict):
                err("%s 第 %d 镜应为对象" % (sc_id or ("scenes[%d]" % si), k + 1))
                continue
            sid = _code_upper(s.get("id"))
            label = sid or ("%s 第 %d 镜" % (sc_id or ("scenes[%d]" % si), k + 1))
            if not SHOT_ID_FULL_RE.match(sid):
                err("%s 镜号「%s」不符合 SHnn 格式" % (label, s.get("id") or "空"))
            elif sid in shot_ids:
                err("镜号重复：%s" % sid)
            if sid:
                shot_ids.add(sid)
                shot_media_keys.add(sid)
            if s.get("scene") not in (None, "") and sc_id and _code_upper(s.get("scene")) != sc_id:
                err("%s 的 scene=%r 与所在场次 %s 不一致" % (label, s.get("scene"), sc_id))
            frames = s.get("frames")
            if not isinstance(frames, int) or isinstance(frames, bool) or frames not in FRAME_GRID:
                err("%s frames=%r 不在 17k+5 网格（5..192）" % (label, frames))

            refs = s.get("refs")
            if not isinstance(refs, list) or not refs:
                err("%s refs 应为非空数组" % label)
                refs = []
            if len(refs) > MAX_SHOT_REFS:
                err("%s refs 共 %d 槽，超过上限 %d 张" % (label, len(refs), MAX_SHOT_REFS))
            seen_assets = set()
            seen_custom_iids = set()
            tail_slot = None
            for j, r in enumerate(refs):
                if not isinstance(r, dict):
                    err("%s refs[%d] 应为对象" % (label, j))
                    continue
                slot = r.get("slot", j + 1)
                if slot != j + 1:
                    err("%s refs[%d].slot=%r 不连续（应为 %d）" % (label, j, slot, j + 1))
                if is_prev_tail_ref(r):
                    if tail_slot is not None:
                        err("%s 只能有一个 prev_tail 尾帧槽位" % label)
                    tail_slot = j + 1
                    if j != len(refs) - 1:
                        err("%s prev_tail 必须放在 refs 最后一个槽位" % label)
                    from_sid = _code_upper(r.get("from_shot"))
                    if not from_sid:
                        m = re.match(r"^TAIL[_-]?(SH\d+)$", _code_upper(r.get("asset")))
                        from_sid = m.group(1) if m else ""
                    if prev_sid is None:
                        err("%s 是本场第一镜，不能引用上一镜尾帧（prev_tail）" % label)
                    elif from_sid != prev_sid:
                        err("%s prev_tail.from_shot=%r 应为本场紧邻上一镜 %s" % (label, from_sid or "空", prev_sid))
                    continue
                code = _code_upper(r.get("asset") or r.get("code"))
                iid = str(r.get("iid") or "").strip()
                is_custom = str(r.get("type") or "").strip().lower() == "custom" or (not code and bool(iid))
                if is_custom:
                    if j == 0:
                        err("%s 第 1 槽必须是场景资产（SC），不能是自定义参考图" % label)
                    if not iid:
                        err("%s refs[%d] 自定义参考图缺少 iid" % (label, j))
                    elif not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", iid):
                        err("%s refs[%d].iid 格式不合法：%r" % (label, j, iid))
                    elif iid in seen_custom_iids:
                        err("%s 同一自定义参考图 %s 占多个槽位（一槽一图）" % (label, iid))
                    seen_custom_iids.add(iid)
                    continue
                if not code:
                    err("%s refs[%d] 缺少 asset 编号" % (label, j))
                    continue
                if code not in asset_codes:
                    err("%s 引用的资产编号「%s」不在资产库中" % (label, code))
                if code in seen_assets:
                    err("%s 同一资产 %s 占多个槽位（一槽一图）" % (label, code))
                seen_assets.add(code)
                if j == 0 and code in asset_codes and asset_codes[code] != "scenes":
                    err("%s 第 1 槽必须是场景资产（SC），实际是 %s" % (label, code))

            dialogue = s.get("dialogue")
            if dialogue is not None and not isinstance(dialogue, list):
                err("%s dialogue 应为数组" % label)
                dialogue = []
            for di, d in enumerate(dialogue or []):
                if not isinstance(d, dict):
                    err("%s dialogue[%d] 应为对象" % (label, di))
                    continue
                sp = _code_upper(d.get("speaker"))
                if not SPEAKER_ID_FULL_RE.match(sp):
                    err("%s dialogue[%d].speaker 应为 S# 格式：%r" % (label, di, d.get("speaker")))
                elif speaker_ids and sp not in speaker_ids:
                    err("%s 说话人 %s 不在全局说话人表中" % (label, sp))
                if not _is_str(d.get("text", "")):
                    err("%s dialogue[%d].text 应为字符串" % (label, di))
            for key in ("title", "prompt", "start_state", "end_state"):
                if key in s and s[key] is not None and not _is_str(s[key]):
                    err("%s.%s 应为字符串" % (label, key))
            prev_sid = sid or prev_sid

    # ---- shot_media（镜头 -> 已选成片绑定） ----
    media = project.get("shot_media")
    if media is not None and not isinstance(media, dict):
        err("shot_media 应为对象")
        media = {}
    for k, v in (media or {}).items():
        key = _code_upper(k)
        if key not in shot_media_keys:
            err("shot_media 引用了不存在的镜号：%s" % k)
        if not isinstance(v, dict):
            err("shot_media[%s] 应为对象" % k)
            continue
        picked = v.get("picked")
        if picked not in (None, "") and not _is_str(picked):
            err("shot_media[%s].picked 应为字符串" % k)
        if media_ids is not None and picked:
            if str(picked) not in set(media_ids):
                err("镜头 %s 绑定的成片 %s 不存在" % (key, picked))
        vids = v.get("videos")
        if media_ids is not None and isinstance(vids, list):
            for vid in vids:
                if isinstance(vid, str) and vid and vid not in set(media_ids):
                    err("镜头 %s 绑定的成片 %s 不存在" % (key, vid))

    return {"ok": not errors, "errors": errors, "warnings": warnings}