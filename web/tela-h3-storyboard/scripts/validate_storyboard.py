#!/usr/bin/env python3
"""Validate a Tela / MiniMax H3 structured storyboard markdown document.

Thin CLI wrapper: the validation logic lives in
``studio.domain.storyboard.validate`` (pure function, also used in-process by Tela Studio).

Usage:
    python validate_storyboard.py <path-to-storyboard.md>
"""
from __future__ import annotations

import sys
from pathlib import Path

# 项目根：<root>/web/tela-h3-storyboard/scripts/validate_storyboard.py -> parents[3]
_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from studio.domain.storyboard.validate import format_md_report, validate_rendered_md  # noqa: E402


def validate(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    result = validate_rendered_md(text)
    print(format_md_report(result, source=str(path)))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python validate_storyboard.py <storyboard.md>")
        sys.exit(2)
    p = Path(sys.argv[1])
    if not p.exists():
        print(f"ERROR: file not found: {p}")
        sys.exit(2)
    sys.exit(validate(p))