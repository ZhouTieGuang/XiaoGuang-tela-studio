"""LLM JSON 文本提取与截断救回（纯函数）。"""
import json
import re


def salvage_truncated_json(t):
    """截断的 JSON 里找回 shots 数组中已完整闭合的对象，返回能解析的 dict 或 None。"""
    m = re.search(r'"shots"\s*:\s*\[', t)
    if not m:
        return None
    arr = m.end()
    depth, in_str, esc, ends = 0, False, False, []
    for i in range(arr, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}" and depth > 0:
                depth -= 1
                if depth == 0:
                    ends.append(i)
    for pos in reversed(ends):
        cand = t[:pos + 1] + "]}"
        try:
            return json.loads(cand)
        except ValueError:
            continue
    return None


def extract_json(text: str):
    """从 LLM 回复里取出第一个 JSON 对象；被 max_tokens 截断时尽量救回完整的 shots。"""
    t = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    s, e = t.find("{"), t.rfind("}")
    if s < 0 or e <= s:
        raise ValueError("输出里没有找到 JSON 对象")
    frag = t[s:e + 1]
    try:
        return json.loads(frag)
    except ValueError:
        # 截断救回：LLM 输出在 max_tokens 处被切断时，尽量保住已完整的前 N 镜
        fixed = salvage_truncated_json(frag)
        if fixed is not None:
            return fixed
        raise