# -*- coding: utf-8 -*-
"""Tela Studio 隔离冒烟（P5）：临时 STUDIO_ROOT 真起一个服务进程，走主题 → 分镜主链路。

覆盖：启动/静态页/健康检查/兼容层 404 → Mock LLM 大纲 → 分场剧本 → 分镜 →
资产/视频/批量/合成接口的可达性与错误包络 → 旧 JSON 状态未产生。

用法（在项目根，用项目 venv 的 python）：
    .venv\\Scripts\\python.exe qa/smoke.py

说明：不连接真实模型（临时配置把 tela / comfyui 指向关闭端口），因此出图/出视频/合成
步骤只验证“接口可达 + 未就绪时返回结构化错误、进程不崩”；真实出片用页面走查。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _call(method: str, path: str, body=None, timeout: float = 20.0, raw: bool = False):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            blob = resp.read()
            if raw:
                return resp.status, blob, dict(resp.headers)
            try:
                return resp.status, json.loads(blob.decode("utf-8", "replace")), dict(resp.headers)
            except ValueError:
                return resp.status, blob.decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        blob = exc.read()
        text = blob.decode("utf-8", "replace")
        try:
            return exc.code, json.loads(text), dict(exc.headers)
        except ValueError:
            return exc.code, text, dict(exc.headers)


def _sse_post(path: str, body=None, timeout: float = 30.0):
    code, text, headers = _call("POST", path, body or {}, timeout=timeout)
    assert code == 200, (path, code, str(text)[:400])
    ct = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
    assert "text/event-stream" in ct, headers
    events = []
    for line in str(text).splitlines():
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if raw == "[DONE]":
            events.append("[DONE]")
        elif raw:
            events.append(json.loads(raw))
    assert events and events[-1] == "[DONE]", (path, events[-3:])
    return events


def _kill(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            proc.terminate()
            proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main() -> int:
    global BASE
    tmp = Path(tempfile.mkdtemp(prefix="tela_smoke_"))
    cfg_dir = tmp / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    # 临时配置：把上游 Tela/ComfyUI 指到关闭端口，避免误触真实模型；其余配置启动时自动补默认值
    (cfg_dir / "studio.json").write_text(json.dumps({
        "listen": "127.0.0.1:9",
        "image_provider": "comfyui",
        "comfyui": {"base_url": "http://127.0.0.1:9"},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    port = _free_port()
    BASE = "http://127.0.0.1:%d" % port
    env = dict(os.environ, STUDIO_ROOT=str(tmp), PYTHONIOENCODING="utf-8")
    log_path = tmp / "studio_smoke.log"
    logfh = open(log_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "studio", "--port", str(port), "--no-autostart", "--no-open"],
        cwd=str(ROOT), env=env, stdout=logfh, stderr=subprocess.STDOUT,
    )
    passed: list[str] = []

    def step(name: str, fn):
        t0 = time.time()
        fn()
        passed.append(name)
        print("[PASS] %s（%.1fs）" % (name, time.time() - t0), flush=True)

    try:
        # 1 启动就绪
        ready = False
        for _ in range(80):
            try:
                code, data, _ = _call("GET", "/api/v1/health", timeout=4)
                if code == 200 and isinstance(data, dict) and data.get("app") == "tela-studio":
                    ready = True
                    break
            except Exception:
                pass
            if proc.poll() is not None:
                break
            time.sleep(0.25)
        if not ready:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-2500:] if log_path.exists() else ""
            print("[FAIL] 服务未就绪：\n" + tail, flush=True)
            return 1
        passed.append("启动 /api/v1/health")

        def s_basic():
            code, raw, _ = _call("GET", "/", raw=True)
            assert code == 200 and len(raw) > 100, (code, len(raw or b""))
            code, d, _ = _call("GET", "/__studio/config")
            assert code == 404 and isinstance(d, dict) and d["error"]["code"] == "not_found", (code, d)
            code, d, _ = _call("GET", "/api/v1/settings")
            assert code == 200 and isinstance(d, dict), (code, d)
        step("静态页 + 健康检查 + 旧兼容层 404", s_basic)

        # 2 切 Mock LLM + 新建项目
        box = {}

        def s_create():
            code, d, _ = _call("POST", "/api/v1/llm", {"provider": "mock", "model": "mock"})
            assert code == 200 and d.get("provider") == "mock", (code, d)
            code, d, _ = _call("POST", "/api/v1/projects", {"name": "冒烟测试项目", "theme": "荆轲刺秦"})
            assert code == 201 and d.get("active"), (code, d)
            box["pid"] = d["active"]
        step("Mock LLM + 新建项目", s_create)

        # 3 大纲流
        def s_outline():
            evs = _sse_post("/api/v1/projects/%s/outline:stream" % box["pid"], {"theme": "荆轲刺秦"})
            final = [x for x in evs if isinstance(x, dict) and "outline" in x][-1]
            assert final["scenes"] and final["revision"] >= 1 and final["updated_at"], final
            box["sid"] = final["scenes"][0]["id"]
            box["rev"] = final["revision"]
        step("大纲 SSE 流（Mock）", s_outline)

        # 4 分场剧本流
        def s_script():
            evs = _sse_post("/api/v1/projects/%s/scenes/%s/script:stream" % (box["pid"], box["sid"]), {})
            final = [x for x in evs if isinstance(x, dict) and "script" in x][-1]
            assert final["script"].strip() and final["revision"] > box["rev"], final
            box["rev"] = final["revision"]
        step("分场剧本 SSE 流（Mock）", s_script)

        # 5 分镜流（自动补资产/说话人并校验）
        def s_storyboard():
            evs = _sse_post("/api/v1/projects/%s/scenes/%s/storyboard:stream" % (box["pid"], box["sid"]), {})
            final = [x for x in evs if isinstance(x, dict) and "shots" in x][-1]
            assert final["shots"] and final["validation"], final
            assert final["revision"] > box["rev"], (final.get("revision"), box["rev"])
            box["rev"] = final["revision"]
            code, d, _ = _call("GET", "/api/v1/projects/%s/story" % box["pid"])
            assert code == 200 and d["revision"] == box["rev"], (code, d.get("revision"))
            proj = d["project"]
            assets = (proj.get("assets") or {}).get("characters") or []
            box["asset_code"] = (assets[0].get("code") if assets else "")
        step("分场分镜 SSE 流 + 写回 revision（Mock）", s_storyboard)

        # 6 资产一键生图：未起 ComfyUI/Tela 时接口应干净拒绝（结构化错误），不 500 崩溃
        def s_asset():
            if box.get("asset_code"):
                code, d, _ = _call("POST", "/api/v1/projects/%s/assets/%s/generate" % (box["pid"], box["asset_code"]),
                                   {"prompt": "冒烟测试提示词"}, timeout=15)
                # 正常应为 202 入队（后台 worker 连不上临时 ComfyUI 会自行失败，不影响主流程）
                assert (code == 202 and d.get("job_id")) or (
                    code in (409, 502, 503, 504) and isinstance(d, dict) and d.get("error")), (code, d)
            code, d, _ = _call("POST", "/api/v1/projects/%s/batches" % box["pid"],
                               {"kind": "asset_image"}, timeout=15)
            assert code in (400, 409) and isinstance(d, dict) and d.get("error"), (code, d)
            code, d, _ = _call("GET", "/api/v1/image-jobs")
            assert code == 200 and isinstance(d, dict), (code, d)
        step("资产一键生图（接口可达 + 模型未就绪时结构化拒绝）", s_asset)

        # 7 分镜一键生视频（同样验证接口与拒绝语义）
        def s_video():
            code, d, _ = _call("GET", "/api/v1/video-jobs")
            assert code == 200 and isinstance(d, dict), (code, d)
            code, d, _ = _call("POST", "/api/v1/projects/%s/batches" % box["pid"],
                               {"kind": "shot_video"}, timeout=15)
            assert code in (400, 409) and isinstance(d, dict) and d.get("error"), (code, d)
            code, d, _ = _call("GET", "/api/v1/jobs?limit=20")
            assert code == 200 and isinstance(d, dict), (code, d)
        step("分镜一键生视频（接口可达 + 模型未就绪时结构化拒绝）", s_video)

        # 8 合成：快照可读 + 没有绑定成片时提交给出结构化错误
        def s_compose():
            code, d, _ = _call("GET", "/api/v1/projects/%s/compose" % box["pid"])
            assert code == 200 and isinstance(d, dict), (code, d)
            code, d, _ = _call("POST", "/api/v1/projects/%s/compose" % box["pid"], {}, timeout=15)
            assert code in (400, 409) and isinstance(d, dict) and d.get("error"), (code, d)
            code, d, _ = _call("GET", "/api/v1/archive")
            assert code == 200 and isinstance(d, dict), (code, d)
        step("合成快照 + 空成片拒绝 + 归档区", s_compose)

        # 9 旧 JSON 状态不再产生
        def s_state():
            ws = tmp / "workspace"
            for name in ("jobs.json", "gen_jobs.json", "batch.json"):
                assert not (ws / "state" / name).exists(), name
            assert not (ws / "story" / "project.json").exists()
            assert (ws / "studio.db").exists(), "缺少 studio.db"
        step("SQLite 状态建立、旧 JSON 状态未产生", s_state)

        print("\n=== 隔离冒烟全部通过（%d 步，临时目录 %s）===" % (len(passed), tmp), flush=True)
        return 0
    except Exception as exc:
        print("\n[FAIL] %s: %s" % (type(exc).__name__, exc), flush=True)
        if log_path.exists():
            print("--- server log tail ---", flush=True)
            print(log_path.read_text(encoding="utf-8", errors="replace")[-2500:], flush=True)
        return 1
    finally:
        _kill(proc)
        try:
            logfh.close()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())