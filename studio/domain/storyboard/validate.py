"""分镜文档校验（纯函数）：
- validate_rendered_md(text)：对渲染出的分镜 Markdown 做结构复检（原有 validate_storyboard.py 规则，纯正则）；
- validate_storyboard(project)：对项目 JSON 做结构校验（委托 project_validate.validate_project）。
"""
import re

from .schema import PROMPT_SECTIONS

_MD_SECTION_ORDER = PROMPT_SECTIONS


def parse_md_shots(text: str):
    heading_re = re.compile(r"^(#{2,5})\s*(SH\d{2,3})\s*[｜|:：]?\s*(.*)$", re.M)
    matches = list(heading_re.finditer(text))
    shots = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        shots.append((m.group(2), m.group(0), text[start:end]))
    return shots


def validate_rendered_md(text: str) -> dict:
    """校验渲染后的分镜 Markdown；返回 {ok, errors, warnings, shots, total_frames, total_seconds}。"""
    shots = parse_md_shots(text or "")
    errors, warnings = [], []
    total_frames = 0
    seen_ids = set()
    if not shots:
        return {"ok": False, "errors": ["no shot headings found (expected '### SH01｜标题' or '#### SH01｜标题')"],
                "warnings": [], "shots": 0, "total_frames": 0, "total_seconds": 0.0}

    for sid, _heading, block in shots:
        if sid in seen_ids:
            errors.append(f"{sid}: duplicate shot heading")
        seen_ids.add(sid)

        fm = re.search(r"^\|\s*frames\s*\|\s*(\d+)", block, re.M)
        if not fm:
            errors.append(f"{sid}: missing frames field")
        else:
            frames = int(fm.group(1))
            total_frames += frames
            if frames > 192 or frames < 5:
                errors.append(f"{sid}: frames {frames} out of range 5..192")
            if frames % 17 != 5:
                errors.append(f"{sid}: frames {frames} not on 17k+5 grid")

        refs_line = next((ln for ln in block.splitlines() if re.match(r"^\|\s*refs\s*顺序\s*\|", ln)), None)
        if not refs_line:
            errors.append(f"{sid}: missing refs 顺序 row")
            ref_numbers, ref_codes = [], []
        else:
            parts = re.findall(r"`?<Picture\s*(\d+)>`?\s*([A-Z]{1,3}\d{2}|TAIL[_-]SH\d{2,3})?", refs_line)
            ref_numbers = [int(n) for n, _ in parts]
            ref_codes = [c for _, c in parts if c]
            if ref_numbers != list(range(1, len(ref_numbers) + 1)):
                errors.append(f"{sid}: refs Picture slots not sequential from 1: {ref_numbers}")
            if len(set(ref_numbers)) != len(ref_numbers):
                errors.append(f"{sid}: duplicate Picture slot in refs")
            if ref_codes and len(ref_codes) != len(parts):
                errors.append(f"{sid}: some refs slots missing asset code (C/P/SC)")
            if len(ref_codes) != len(set(ref_codes)):
                dup = sorted({c for c in ref_codes if ref_codes.count(c) > 1})
                warnings.append(f"{sid}: repeated asset code in refs: {dup}")

        prompt = None
        for cb in re.findall(r"```[^\n]*\n(.*?)```", block, re.S):
            if "subject_definitions:" in cb:
                prompt = cb
                break
        if prompt is None:
            errors.append(f"{sid}: no fenced code block with subject_definitions")
            continue

        n_slots = len(ref_numbers)
        if n_slots == 0:
            errors.append(f"{sid}: zero Picture slots")
            continue

        for section in _MD_SECTION_ORDER:
            if not re.search(rf"^{re.escape(section)}", prompt, re.M):
                errors.append(f"{sid}: missing section {section}")

        if not re.search(r"^<Scene 1>:\s*<Picture 1>", prompt, re.M):
            errors.append(f"{sid}: <Scene 1> is not mapped to <Picture 1>")

        used_pics = {int(n) for n in re.findall(r"<Picture\s*(\d+)>", prompt)}
        missing = sorted(used_pics - set(range(1, n_slots + 1)))
        if missing:
            errors.append(f"{sid}: prompt uses undefined <Picture N>: {missing}")
        unused = sorted(set(range(1, n_slots + 1)) - used_pics)
        if unused:
            errors.append(f"{sid}: refs slots not referenced in prompt: {unused}")

        defs = [(int(a), int(b)) for a, b in re.findall(
            r"^<Subject\s+(\d+)>:\s*<Picture\s+(\d+)>", prompt, re.M)]
        if [a for a, _ in defs] != list(range(1, n_slots)):
            errors.append(f"{sid}: subject_definitions Subject numbering is not 1..{n_slots-1}: {[a for a,_ in defs]}")
        for subj, pic in defs:
            if pic != subj + 1:
                errors.append(f"{sid}: <Subject {subj}> mapped to <Picture {pic}> (expected {subj+1})")

        scene_ret = re.search(r"^<Scene 1>\s*\(贯穿[^)]*\):.*?<Picture\s*(\d+)>", prompt, re.M)
        if not scene_ret:
            errors.append(f"{sid}: retention_analysis missing <Scene 1> ... from <Picture 1>")
        elif int(scene_ret.group(1)) != 1:
            errors.append(f"{sid}: <Scene 1> retention points to <Picture {scene_ret.group(1)}>")
        ret = [(int(a), int(b)) for a, b in re.findall(
            r"^<Subject\s+(\d+)>\s*\(贯穿[^)]*\):.*?<Picture\s+(\d+)>", prompt, re.M)]
        if [a for a, _ in ret] != list(range(1, n_slots)):
            errors.append(f"{sid}: retention Subject numbering is not 1..{n_slots-1}: {[a for a,_ in ret]}")
        for subj, pic in ret:
            if pic != subj + 1:
                errors.append(f"{sid}: retention <Subject {subj}> points to <Picture {pic}> (expected {subj+1})")

        if "[Shot 1]" not in prompt:
            errors.append(f"{sid}: missing [Shot 1]")
        for token in ("【开头状态】", "【物理反馈】", "【结束状态】"):
            if token not in prompt:
                errors.append(f"{sid}: detailed_description missing {token}")

    return {"ok": not errors, "errors": errors, "warnings": warnings, "shots": len(shots),
            "total_frames": total_frames, "total_seconds": (total_frames / 24 if total_frames else 0)}


def format_md_report(result: dict, source: str = "") -> str:
    """把 validate_rendered_md 的结果排版成 CLI 风格文本（给日志/接口回显用）。"""
    shots = result.get("shots", 0)
    total_frames = result.get("total_frames", 0)
    lines = []
    if source:
        lines.append(f"File: {source}")
    lines.append(f"Shots: {shots}  Total frames: {total_frames}  Total seconds: {result.get('total_seconds', 0):.2f}")
    if result.get("warnings"):
        lines.append("\nWARNINGS:")
        for w in result["warnings"]:
            lines.append(" - " + w)
    if result.get("errors"):
        lines.append(f"\nERRORS ({len(result['errors'])}):")
        for e in result["errors"]:
            lines.append(" - " + e)
    else:
        lines.append("\nOK: no structural errors found.")
    return "\n".join(lines)


def validate_storyboard(project, media_ids=None) -> dict:
    """项目 JSON 结构校验（只做结构 + 引用存在性，见 project_validate.validate_project）。"""
    from ..project_validate import validate_project
    return validate_project(project, media_ids=media_ids)