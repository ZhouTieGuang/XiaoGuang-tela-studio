# -*- coding: utf-8 -*-
"""Tela Studio 启动入口：``python -m studio``（统一控制台编码后交给 studio.main.main）。"""
import sys


def run() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    from .main import main

    main()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())