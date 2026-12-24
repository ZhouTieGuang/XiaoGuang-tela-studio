"""内容指纹（纯函数）：资产图与视频帧的「输入 → 指纹」，用于判断已出结果是否与当前提示词/参考图一致。

只对语义输入做规范化（refs 顺序、prompt、参数按键排序、提示词模板版本），
不依赖时间/路径；记录与当前的比较由 is_stale 完成。
"""
import hashlib
import json

from .storyboard.templates import PROMPT_REV


def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(obj) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()[:16]


def normalize_refs(refs) -> list:
    """把 refs 归一成只含语义字段的有序列表（槽位顺序即语义，不排序）。"""
    out = []
    for r in refs or []:
        if isinstance(r, str):
            out.append({"asset": r.strip().upper()})
            continue
        if not isinstance(r, dict):
            continue
        asset = str(r.get("asset") or r.get("code") or "").strip().upper()
        if str(r.get("type") or "").strip().lower() == "prev_tail" or asset.startswith("TAIL_"):
            out.append({"type": "prev_tail",
                        "from_shot": str(r.get("from_shot") or asset.replace("TAIL_", "")).strip().upper()})
        else:
            out.append({"asset": asset})
    return out


def frame_fingerprint(refs, prompt: str = "", *, params=None, prompt_rev: str = PROMPT_REV) -> str:
    """视频帧指纹：参考图槽位序列 + prompt + 生成参数 + 提示词模板版本。"""
    return _digest({
        "kind": "frame",
        "prompt_rev": str(prompt_rev),
        "refs": normalize_refs(refs),
        "prompt": str(prompt or ""),
        "params": params if isinstance(params, dict) else {},
    })


def asset_fingerprint(prompt: str, *, negative: str = "", style: str = "", params=None,
                      prompt_rev: str = PROMPT_REV) -> str:
    """资产图指纹：风格 + 最终提示词 + 负面词 + 生成参数 + 提示词模板版本。"""
    return _digest({
        "kind": "asset",
        "prompt_rev": str(prompt_rev),
        "style": str(style or ""),
        "prompt": str(prompt or ""),
        "negative": str(negative or ""),
        "params": params if isinstance(params, dict) else {},
    })


def is_stale(recorded, current) -> bool:
    """已记录指纹与当前指纹不同即视为过期（没有记录指纹的旧数据不算过期）。"""
    if not recorded:
        return False
    return str(recorded) != str(current)