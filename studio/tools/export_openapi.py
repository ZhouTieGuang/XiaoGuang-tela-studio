# -*- coding: utf-8 -*-
"""导出 Studio API v1 的 OpenAPI 3.1 JSON。

用法：
    python -m studio.tools.export_openapi                  # 输出到 stdout
    python -m studio.tools.export_openapi --out docs/openapi.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def build_spec() -> dict:
    from ..api.app import create_app
    app = create_app()
    return app.openapi()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="导出 Tela Studio OpenAPI JSON")
    ap.add_argument("--out", default="", help="输出文件路径（默认打印到 stdout）")
    ap.add_argument("--pretty", action="store_true", help="缩进输出（默认已缩进）")
    args = ap.parse_args(argv)
    spec = build_spec()
    text = json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    if args.out:
        out = Path(args.out)
        if not out.is_absolute():
            from ..core.runtime import RT
            out = Path(RT.root) / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print("wrote %s (%d paths)" % (out, len(spec.get("paths") or {})))
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())