# -*- coding: utf-8 -*-
"""tela serve 子进程管理：健康检查、启动/停止、LoRA 路径解析、serve 状态推断。"""
from __future__ import annotations

import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit

from ..core import paths as _paths
from ..core.config import (active_serve_params, _read_serve_state, _write_serve_state,
                           _clear_serve_state, mode_for_checkpoint)
from ..core.runtime import RT, log
from .models import model_roots, video_stack_status, video_missing_error


STATE = {
    "proc": None,
    "pid": None,
    "started_at": None,
    "phase": "idle",      # idle | starting | ready | failed | stopped
    "error": "",
    "external": False,
    "checkpoint": "",     # 本控制台拉起的 tela serve 用的 checkpoint
    "mode": "",           # video | image
}
LOCK = threading.Lock()


def tela_health(url: str, timeout: float = 1.5):
    """直接问 tela 的 /health（不走代理）。"""
    try:
        parts = urlsplit(url)
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        if resp.status == 200:
            return json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return None
    return None


def read_log_tail(lines: int = 60) -> str:
    try:
        with open(RT.log_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            chunk = min(size, 64 * 1024)
            fh.seek(size - chunk)
            data = fh.read().decode("utf-8", "replace")
        return "\n".join(data.splitlines()[-lines:])
    except OSError:
        return ""


def _wait_ready(url: str, proc, timeout: float = 600.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if STATE.get("proc") is not proc:
            return  # 已被 stop/restart 换掉，别再改状态
        if proc is not None and proc.poll() is not None:
            with LOCK:
                STATE["phase"] = "failed"
                STATE["error"] = "tela serve 已退出（code %s），看日志" % proc.returncode
            return
        h = tela_health(url, 2.0)
        if h:
            with LOCK:
                STATE["phase"] = "ready" if h.get("ready") else "starting"
            if h.get("ready"):
                return
        else:
            with LOCK:
                if STATE["phase"] == "ready":
                    STATE["phase"] = "starting"
        time.sleep(1.0)
    with LOCK:
        if STATE["phase"] != "ready":
            STATE["phase"] = "failed"
            STATE["error"] = "等待模型加载超时（%.0fs）" % timeout


def _run_native(args, timeout: int = 15) -> str:
    """运行原生 Windows 工具（netstat/tasklist/taskkill 等），返回容错解码后的 stdout。
    控制台 Python 可能处于 UTF-8 模式，而原生工具在中文系统输出 GBK，
    text=True 会触发 UnicodeDecodeError 令读取线程崩溃（表现为拿不到 PID），这里统一用字节模式解码。"""
    try:
        raw = subprocess.run(args, capture_output=True, timeout=timeout).stdout or b""
    except Exception:
        return ""
    if os.name == "nt":
        try:
            return raw.decode("mbcs", errors="replace")
        except Exception:
            pass
    return raw.decode("utf-8", errors="replace")


def _port_listeners(port: int):
    """所有监听 port 的进程 PID（Windows: netstat -ano）"""
    pids = set()
    if os.name != "nt":
        return pids
    out = _run_native(["netstat", "-ano", "-p", "TCP"])
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING" \
                and parts[1].rsplit(":", 1)[-1] == str(port) and parts[4].isdigit():
            pids.add(int(parts[4]))
    return pids


def _listen_port(cfg: dict) -> int:
    listen = cfg.get("listen") or "127.0.0.1:8765"
    try:
        return int(str(listen).rsplit(":", 1)[-1])
    except ValueError:
        return 8765


def served_info(cfg: dict, url: str):
    """当前 tela serve 实际加载的是哪个模型（无法确定时按配置推断）"""
    h = tela_health(url)
    if not h:
        return None
    with LOCK:
        proc = STATE.get("proc")
        alive = bool(proc is not None and proc.poll() is None)
        pid = STATE.get("pid")
        ckpt = STATE.get("checkpoint") or ""
        mode = STATE.get("mode") or ""
    if alive and ckpt:
        return {"checkpoint": ckpt, "mode": mode or mode_for_checkpoint(ckpt), "pid": pid,
                "managed": True, "inferred": False}
    st = _read_serve_state()
    if st.get("checkpoint"):
        pids = _port_listeners(_listen_port(cfg))
        if not pids or st.get("pid") in pids:
            return {"checkpoint": st.get("checkpoint"),
                    "mode": st.get("mode") or mode_for_checkpoint(st.get("checkpoint")),
                    "pid": st.get("pid"), "managed": alive, "inferred": False}
    # 外部进程（例如手动 tela serve 拉起）：按当前 active_mode 的配置推断
    mode = cfg.get("active_mode") if cfg.get("active_mode") in ("video", "image") else "video"
    ckpt = ((cfg.get("models") or {}).get(mode) or {}).get("checkpoint") or cfg.get("checkpoint") or ""
    return {"checkpoint": ckpt, "mode": mode, "pid": None, "managed": alive, "inferred": True}


def served_mode_error(cfg: dict, url: str, want: str) -> str:
    """提交任务前的模型准入检查：Tela 未就绪或当前加载的模型类型与目标任务不符时返回中文原因。"""
    try:
        info = served_info(cfg, url)
    except Exception:
        info = None
    if not info:
        return "Tela 服务未就绪，请先启动 tela serve"
    mode = str(info.get("mode") or "").strip().lower() or mode_for_checkpoint(str(info.get("checkpoint") or ""))
    want = "image" if want == "image" else "video"
    if mode != want:
        return "当前加载的是%s模型，请先切换到%s模型" % ("图片" if mode == "image" else "视频",
                                                "图片" if want == "image" else "视频")
    return ""


def _kill_external_serve(cfg: dict, url: str, wait: float = 10.0):
    """前端绝对控制：强制结束占用服务端口的 tela 进程（无论由谁拉起），返回被结束的 PID 列表"""
    listen = cfg.get("listen") or "127.0.0.1:8765"
    try:
        port = int(str(listen).rsplit(":", 1)[-1])
    except ValueError:
        port = 8765
    killed = []
    for pid in sorted(_port_listeners(port)):
        out = _run_native(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"])
        if "tela" not in out.lower():
            continue  # 端口被其他程序占用，不碰
        _run_native(["taskkill", "/PID", str(pid), "/F", "/T"])
        killed.append(pid)
    if killed:
        deadline = time.time() + wait
        while time.time() < deadline and tela_health(url, 1.5):
            time.sleep(0.4)
    return killed


# ---------- tela serve 启动参数修正：把 --lora 的相对文件名补全为绝对路径 ----------
# tela 0.5.21 的图片模型（Ideogram 4.6）懒加载读 --lora 时不会自动去模型库 loras/ 目录找文件，
# 裸文件名会报 "xxx.safetensors: no such file or directory"；启动前解析成绝对路径即可。
def _split_lora_spec(spec: str):
    """把 'file[:scale[:mode]]' 拆成 (file, suffix)，兼容 Windows 盘符里的冒号。"""
    s = str(spec or "").strip().strip('"').strip("'")
    if not s or s.lower() == "none":
        return s, ""
    file_part, suffix = s, ""
    m = re.match(r"^(.*):(fold|branch|ref)$", file_part, re.I)
    if m:
        file_part = m.group(1)
        suffix = ":" + m.group(2) + suffix
    m = re.match(r"^(.*):([0-9]*\.?[0-9]+)$", file_part)
    if m:
        file_part = m.group(1)
        suffix = ":" + m.group(2) + suffix
    return file_part.strip(), suffix


def resolve_lora_spec(spec: str, cfg: dict = None, models_dir: str = "") -> str:
    """把 --lora 的 file[:scale[:mode]] 解析为绝对路径（保留 scale/mode 后缀）。"""
    file_part, suffix = _split_lora_spec(spec)
    if not file_part or file_part.lower() == "none":
        return file_part or str(spec or "").strip()
    if os.path.isabs(file_part):
        return os.path.abspath(file_part) + suffix
    roots = []
    if models_dir:
        roots.append(os.path.abspath(os.path.expanduser(models_dir)))
    try:
        for r in model_roots(cfg or {}):
            if r not in roots:
                roots.append(r)
    except Exception:
        pass
    cands = []
    for root in roots:
        cands.append(os.path.join(root, "loras", file_part))
        cands.append(os.path.join(root, file_part))
    cands.append(os.path.abspath(file_part))
    for c in cands:
        if os.path.isfile(c):
            return os.path.abspath(c) + suffix
    return file_part + suffix


def prepare_tela_extra_args(extras: str, cfg: dict = None) -> list:
    """拆分 extra_args，并把其中 --lora 的文件名解析为绝对路径。"""
    if not extras or not str(extras).strip():
        return []
    try:
        tokens = shlex.split(extras, posix=False)
    except ValueError:
        tokens = extras.split()
    models_dir = ""
    for i, tok in enumerate(tokens):
        t = tok.strip().strip('"').strip("'")
        if t == "--models" and i + 1 < len(tokens):
            models_dir = tokens[i + 1].strip().strip('"').strip("'")
        elif t.startswith("--models="):
            models_dir = t.split("=", 1)[1].strip().strip('"').strip("'")
    out = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        bare = tok.strip('"').strip("'")
        if bare == "--lora" and i + 1 < len(tokens):
            out.append(tok)
            out.append(resolve_lora_spec(tokens[i + 1], cfg, models_dir))
            i += 2
            continue
        if bare.startswith("--lora="):
            out.append("--lora=" + resolve_lora_spec(bare.split("=", 1)[1], cfg, models_dir))
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


def start_serve(cfg: dict, url: str, takeover: bool = True):
    with LOCK:
        proc = STATE["proc"]
        if proc is not None and proc.poll() is None:
            return {"ok": True, "pid": proc.pid, "reused": True, "note": "服务已在运行（本启动器管理）"}

    if tela_health(url):
        if not takeover:
            h = tela_health(url)
            with LOCK:
                STATE.update(phase="ready" if (h or {}).get("ready") else "starting", external=True)
            return {"ok": False, "error": "端口上已有 tela serve 在跑（外部进程）", "external": True}
        # 前端绝对控制：结束占用端口的外部 tela 进程，再由本启动器重新拉起
        _kill_external_serve(cfg, url)
        if tela_health(url, 2.0):
            return {"ok": False, "error": "已强制结束 tela 进程，但端口仍被占用（可能是其他程序监听该端口）"}

    with LOCK:
        exe = cfg.get("tela_exe") or "tela"
        exe_resolved = exe if os.path.isabs(os.path.expanduser(exe)) else (shutil.which(exe) or exe)
        if not os.path.isfile(os.path.expanduser(exe_resolved)):
            err = "未检测到 Tela 引擎（%s）。请到「设置 → Tela 升级」点击「安装 Tela 引擎」，安装完成后会自动下载并启动。" % exe
            STATE.update(phase="failed", error=err)
            return {"ok": False, "error": err, "code": "missing_engine"}
        listen = cfg.get("listen") or "127.0.0.1:8765"
        mode, ckpt, extras = active_serve_params(cfg)
        if mode == "video":
            vst = video_stack_status(cfg)
            if not vst.get("ready"):
                err = video_missing_error(vst)
                STATE.update(phase="failed", error=err)
                return {"ok": False, "error": err, "missing_model": vst, "code": "missing_model"}
            ckpt = ckpt or vst.get("checkpoint") or ""
        args = [exe, "serve", "--listen", listen]
        if ckpt:
            args += ["--checkpoint", ckpt]
        if cfg.get("api_key"):
            args += ["--api-key", cfg["api_key"]]
        if extras:
            args += prepare_tela_extra_args(extras, cfg)

        env = os.environ.copy()
        # 没设 TELA_MODELS 时把 tela serve 的模型根指到 paths.models（默认 RT.root/models，可用目录联接挂模型）
        if not (env.get("TELA_MODELS") or "").strip():
            try:
                env["TELA_MODELS"] = str(_paths.resolve_paths(cfg.get("paths") or {})["models"])
            except Exception:
                pass
        if cfg.get("output_dir"):
            try:
                env["TELA_OUTPUT_DIR"] = str(_paths.resolve(cfg["output_dir"], ""))
            except ValueError:
                env["TELA_OUTPUT_DIR"] = cfg["output_dir"]

        os.makedirs(os.path.dirname(RT.log_path), exist_ok=True)
        logf = open(RT.log_path, "ab", buffering=0)
        logf.write(("\n\n===== %s  %s =====\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(args))).encode("utf-8"))

        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(
                args,
                cwd=os.path.dirname(exe) or None,
                stdout=logf,
                stderr=logf,
                stdin=subprocess.DEVNULL,
                env=env,
                **kwargs,
            )
        except FileNotFoundError:
            return {"ok": False, "error": "找不到 tela 可执行文件：%s" % exe}
        except OSError as exc:
            return {"ok": False, "error": "启动失败：%s" % exc}

        STATE.update(proc=proc, pid=proc.pid, started_at=time.time(), phase="starting", error="", external=False,
                     checkpoint=ckpt, mode=mode)
        _write_serve_state({"pid": proc.pid, "mode": mode, "checkpoint": ckpt, "extra_args": extras,
                            "started_at": STATE["started_at"], "args": args})
        threading.Thread(target=_wait_ready, args=(url, proc), daemon=True).start()
        return {"ok": True, "pid": proc.pid, "mode": mode, "checkpoint": ckpt}


def stop_serve(cfg: dict = None, url: str = None):
    """前端绝对控制：停掉托管进程 + 强制结束端口上所有 tela 服务进程（无论由谁拉起）"""
    cfg = cfg or {}
    url = url or "http://127.0.0.1:8765"
    notes = []
    with LOCK:
        proc = STATE["proc"]
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                notes.append("已停止托管进程 (pid %s)" % proc.pid)
            except OSError as exc:
                notes.append("停止托管进程失败：%s" % exc)
        STATE.update(proc=None, pid=None, phase="stopped", started_at=None, error="", external=False,
                     checkpoint="", mode="")
        _clear_serve_state()
    killed = _kill_external_serve(cfg, url)
    if killed:
        notes.append("已强制结束端口上的 tela 进程：%s" % ", ".join(map(str, killed)))
    deadline = time.time() + 8.0
    while time.time() < deadline and tela_health(url, 1.5):
        time.sleep(0.4)
    if tela_health(url, 1.5):
        return {"ok": False, "error": "；".join(notes) or "端口仍有服务响应（可能被其他程序占用）"}
    notes.append("服务已停止")
    return {"ok": True, "note": "；".join(notes), "killed": killed}
