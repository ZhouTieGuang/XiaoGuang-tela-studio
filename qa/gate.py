# -*- coding: utf-8 -*-
"""Tela Studio 单一质量门（P5）：一行命令跑完静态检查 → 前端 → 契约漂移 → 分层测试。

用法：
    python qa/gate.py                # 全量：编译 → 前端 typecheck/build → OpenAPI/TS 漂移 → fast + integration
    python qa/gate.py --fast-only    # 只跑编译 + pytest fast（<10s 预算）
    python qa/gate.py --skip-frontend  # 临时跳过 npm typecheck/build（仍做契约漂移检查）

约定：顺序执行、失败即停、子进程输出直接继承终端（不截断）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "web" / "ui"
OPENAPI = ROOT / "docs" / "openapi.json"
SCHEMA_TS = UI / "src" / "api" / "schema.d.ts"


def _npm(name: str) -> str:
    if os.name == "nt":
        found = shutil.which(name + ".cmd") or shutil.which(name + ".exe") or shutil.which(name)
    else:
        found = shutil.which(name)
    if not found:
        raise RuntimeError("找不到 %s，请先安装 Node.js 并在 web/ui 执行 npm install" % name)
    return found


def _run(label: str, cmd: list[str], cwd: Path = ROOT) -> None:
    print("\n==> %s" % label, flush=True)
    print("    " + " ".join(str(x) for x in cmd), flush=True)
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=str(cwd))
    if proc.returncode != 0:
        print("\n[FAIL] %s（exit=%s，%.1fs）" % (label, proc.returncode, time.time() - t0), flush=True)
        raise SystemExit(proc.returncode)
    print("[OK] %s（%.1fs）" % (label, time.time() - t0), flush=True)


def _check_openapi_drift() -> None:
    print("\n==> 契约漂移：docs/openapi.json", flush=True)
    t0 = time.time()
    proc = subprocess.run(
        [sys.executable, "-m", "studio.tools.export_openapi"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr, file=sys.stderr)
        print("[FAIL] 导出 OpenAPI 失败", flush=True)
        raise SystemExit(proc.returncode or 1)
    if not OPENAPI.exists():
        print("[FAIL] 缺少 docs/openapi.json（运行 python -m studio.tools.export_openapi --out docs/openapi.json）", flush=True)
        raise SystemExit(1)
    current = OPENAPI.read_text(encoding="utf-8")
    if proc.stdout.replace("\r\n", "\n") != current.replace("\r\n", "\n"):
        print("[FAIL] docs/openapi.json 与代码不一致。请重新执行：", flush=True)
        print("    python -m studio.tools.export_openapi --out docs/openapi.json", flush=True)
        raise SystemExit(1)
    print("[OK] OpenAPI 无漂移（%.1fs）" % (time.time() - t0), flush=True)


def _check_ts_drift() -> None:
    print("\n==> 契约漂移：web/ui/src/api/schema.d.ts", flush=True)
    t0 = time.time()
    if not SCHEMA_TS.exists():
        print("[FAIL] 缺少 %s" % SCHEMA_TS, flush=True)
        raise SystemExit(1)
    npx = _npm("npx")
    with tempfile.TemporaryDirectory(prefix="tela_typegen_") as td:
        out = Path(td) / "schema.d.ts"
        proc = subprocess.run(
            [npx, "openapi-typescript", str(OPENAPI), "-o", str(out)],
            cwd=str(UI), capture_output=True, text=True, encoding="utf-8",
        )
        if proc.returncode != 0:
            print(proc.stdout)
            print(proc.stderr, file=sys.stderr)
            print("[FAIL] openapi-typescript 生成失败", flush=True)
            raise SystemExit(proc.returncode or 1)
        fresh = out.read_text(encoding="utf-8").replace("\r\n", "\n")
    current = SCHEMA_TS.read_text(encoding="utf-8").replace("\r\n", "\n")
    if fresh != current:
        print("[FAIL] schema.d.ts 与 docs/openapi.json 不一致。请重新执行：", flush=True)
        print("    cd web/ui && npm run typegen", flush=True)
        raise SystemExit(1)
    print("[OK] TS 类型无漂移（%.1fs）" % (time.time() - t0), flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Tela Studio 质量门")
    ap.add_argument("--fast-only", action="store_true", help="只跑编译 + pytest fast")
    ap.add_argument("--skip-frontend", action="store_true", help="跳过 npm typecheck/build")
    args = ap.parse_args(argv)

    t_all = time.time()
    steps: list[tuple[str, float]] = []

    def timed(label: str, fn):
        t0 = time.time()
        fn()
        steps.append((label, time.time() - t0))

    timed("编译检查 studio", lambda: _run("Python compileall", [sys.executable, "-m", "compileall", "-q", "studio"]))

    if args.fast_only:
        timed("pytest fast", lambda: _run("pytest fast", [sys.executable, "-m", "pytest", "-m", "fast", "-q"]))
    else:
        if not args.skip_frontend:
            if not (UI / "node_modules").exists():
                print("[FAIL] 缺少 web/ui/node_modules，请先在 web/ui 执行 npm install", flush=True)
                return 1
            npm = _npm("npm")
            timed("前端 typecheck", lambda: _run("前端 vue-tsc --noEmit", [npm, "run", "typecheck"], cwd=UI))
            timed("前端 build", lambda: _run("前端 vite build", [npm, "run", "build"], cwd=UI))
        timed("OpenAPI 漂移", _check_openapi_drift)
        timed("TS 类型漂移", _check_ts_drift)
        timed("pytest fast", lambda: _run("pytest fast", [sys.executable, "-m", "pytest", "-m", "fast", "-q"]))
        timed("pytest integration", lambda: _run("pytest integration", [sys.executable, "-m", "pytest", "-m", "integration", "-q"]))

    print("\n=== 质量门通过（总耗时 %.1fs）===" % (time.time() - t_all), flush=True)
    for label, sec in steps:
        print("  %-18s %5.1fs" % (label, sec), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())