#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
兼容薄壳：保留 `python web/tela-studio.py` 这种旧启动方式。
真正的控制台已经搬到 <项目根>/studio/（入口 ``python -m studio``）；
本文件只负责把项目根加进 sys.path 后转调，旧快捷方式 / 旧命令行不用改。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from studio.__main__ import run  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(run())