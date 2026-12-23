#!/usr/bin/env python3
"""Validate a Tela / MiniMax H3 structured storyboard markdown document.

Usage:
    python validate_storyboard.py <path-to-storyboard.md>

Checks per shot (heading `### SH01｜...` or `#### SH01｜...`):
  - frames present, in the 17k+5 grid, <= 192
  - refs row present, `<Picture N>` slots sequential from 1
  - six prompt sections present
  - `<Scene 1>` maps to `<Picture 1>`
  - `<Subject N>` maps to `<Picture N+1>` in both definitions and retention
    (an optional final `prev_tail` slot renders as `TAIL_SHxx 上一镜结束帧`)
  - all `<Picture N>` used in the prompt exist in the refs row
  - `[Shot 1]`, 开头状态 / 物理反馈 / 结束状态 present
"""

from __future__ import annotations

import re
import sys
from pathlib import Path


def parse_shots(text: str):
    heading_re = re.compile(r"^(#{2,5})\s*(SH\d{2,3})\s*[｜|:：]?\s*(.*)$", re.M)
    matches = list(heading_re.finditer(text))
    shots = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        shots.append((m.group(2), m.group(0), text[start:end]))
    return shots


def validate(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    shots = parse_shots(text)
    if not shots:
        print("ERROR: no shot headings found (expected '### SH01｜标题' or '#### SH01｜标题')")
        return 1

    errors: list[str] = []
    warnings: list[str] = []
    total_frames = 0
    seen_ids: set[str] = set()

    for sid, heading, block in shots:
        if sid in seen_ids:
            errors.append(f"{sid}: duplicate shot heading")
        seen_ids.add(sid)

        # fields
        fm = re.search(r"^\|\s*frames\s*\|\s*(\d+)", block, re.M)
        if not fm:
            errors.append(f"{sid}: missing frames field")
            frames = None
        else:
            frames = int(fm.group(1))
            total_frames += frames
            if frames > 192 or frames < 5:
                errors.append(f"{sid}: frames {frames} out of range 5..192")
            if frames % 17 != 5:
                errors.append(f"{sid}: frames {frames} not on 17k+5 grid")

        refs_line = next(
            (ln for ln in block.splitlines() if re.match(r"^\|\s*refs\s*顺序\s*\|", ln)),
            None,
        )
        if not refs_line:
            errors.append(f"{sid}: missing refs 顺序 row")
            ref_numbers = []
            ref_codes = []
        else:
            # split on <Picture N> occurrences, capture optional asset code or tail ref after it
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

        # code block with subject_definitions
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

        for section in (
            "subject_definitions:",
            "summary:",
            "retention_analysis:",
            "detailed_description:",
            "overall_soundscape:",
            "non_diegetic_music:",
        ):
            if not re.search(rf"^{re.escape(section)}", prompt, re.M):
                errors.append(f"{sid}: missing section {section}")

        # Scene 1 definition
        if not re.search(r"^<Scene 1>:\s*<Picture 1>", prompt, re.M):
            errors.append(f"{sid}: <Scene 1> is not mapped to <Picture 1>")

        # all Picture refs in prompt defined
        used_pics = {int(n) for n in re.findall(r"<Picture\s*(\d+)>", prompt)}
        missing = sorted(used_pics - set(range(1, n_slots + 1)))
        if missing:
            errors.append(f"{sid}: prompt uses undefined <Picture N>: {missing}")
        unused = sorted(set(range(1, n_slots + 1)) - used_pics)
        if unused:
            errors.append(f"{sid}: refs slots not referenced in prompt: {unused}")

        # Subject definitions mapping
        defs = [(int(a), int(b)) for a, b in re.findall(
            r"^<Subject\s+(\d+)>:\s*<Picture\s+(\d+)>", prompt, re.M
        )]
        if [a for a, _ in defs] != list(range(1, n_slots)):
            errors.append(f"{sid}: subject_definitions Subject numbering is not 1..{n_slots-1}: {[a for a,_ in defs]}")
        for subj, pic in defs:
            if pic != subj + 1:
                errors.append(f"{sid}: <Subject {subj}> mapped to <Picture {pic}> (expected {subj+1})")

        # retention mapping
        scene_ret = re.search(r"^<Scene 1>\s*\(贯穿[^)]*\):.*?<Picture\s*(\d+)>", prompt, re.M)
        if not scene_ret:
            errors.append(f"{sid}: retention_analysis missing <Scene 1> ... from <Picture 1>")
        elif int(scene_ret.group(1)) != 1:
            errors.append(f"{sid}: <Scene 1> retention points to <Picture {scene_ret.group(1)}>")
        ret = [(int(a), int(b)) for a, b in re.findall(
            r"^<Subject\s+(\d+)>\s*\(贯穿[^)]*\):.*?<Picture\s+(\d+)>", prompt, re.M
        )]
        if [a for a, _ in ret] != list(range(1, n_slots)):
            errors.append(f"{sid}: retention Subject numbering is not 1..{n_slots-1}: {[a for a,_ in ret]}")
        for subj, pic in ret:
            if pic != subj + 1:
                errors.append(f"{sid}: retention <Subject {subj}> points to <Picture {pic}> (expected {subj+1})")

        # detailed description requirements
        if "[Shot 1]" not in prompt:
            errors.append(f"{sid}: missing [Shot 1]")
        for token in ("【开头状态】", "【物理反馈】", "【结束状态】"):
            if token not in prompt:
                errors.append(f"{sid}: detailed_description missing {token}")

    total_seconds = total_frames / 24 if total_frames else 0
    print(f"File: {path}")
    print(f"Shots: {len(shots)}  Total frames: {total_frames}  Total seconds: {total_seconds:.2f}")
    per_shot = []
    for sid, _, b in shots:
        first = b.split("subject_definitions:", 1)[0]
        nums = re.findall(r"<Picture\s*(\d+)>", first)
        per_shot.append(f"{sid}={len(nums)}")
    print("Per-shot slots:", ", ".join(per_shot))
    if warnings:
        print("\nWARNINGS:")
        for w in warnings:
            print(" -", w)
    if errors:
        print(f"\nERRORS ({len(errors)}):")
        for e in errors:
            print(" -", e)
        return 1
    print("\nOK: no structural errors found.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python validate_storyboard.py <storyboard.md>")
        sys.exit(2)
    p = Path(sys.argv[1])
    if not p.exists():
        print(f"ERROR: file not found: {p}")
        sys.exit(2)
    sys.exit(validate(p))