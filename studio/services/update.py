# -*- coding: utf-8 -*-
"""Tela 引擎安装 / 一键升级：检查 GitHub Release、下载校验、直接解压进引擎目录、失败回滚、重启 serve。

与旧代码的两处差异（为了不反向依赖 legacy 的 batch/gen_jobs 模块）：
- 升级前“是否有批量任务/生图任务在跑”的检查改为回调注册（register_busy_check），由 legacy 在启动时注入；
- 保存配置/布局变化统一走 core.config（RT 刷新 + layout listener 同步旧全局）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile

from ..core import paths as _paths
from ..core.config import save_config
from ..core.constants import TELA_REPO, TELA_UPDATE_API_BASE, TELA_UPDATE_ALLOWED_ENTRIES
from ..core.runtime import RT, log
from . import tela_process as _tela_process
from .models import video_stack_status, video_missing_error
from .tela_process import start_serve, stop_serve, tela_health, _run_native

# 升级前的“忙”检查回调：返回空串=空闲，非空=拒绝原因（legacy 注册 batch / 活跃生图任务检查）
BUSY_CHECKERS = []


def register_busy_check(fn) -> None:
    if fn not in BUSY_CHECKERS:
        BUSY_CHECKERS.append(fn)


UPDATE_ACTIVE_PHASES = ("queued", "downloading", "verifying", "extracting", "backing_up", "replacing", "restarting")
UPDATE_JOB_INIT = {
    "phase": "idle", "kind": "", "message": "", "progress": 0, "downloaded": 0, "total": 0,
    "asset_name": "", "target_version": "", "installed_version": "",
    "error": "", "backup_path": "", "started_at": 0, "finished_at": 0, "output": "",
    "warning": "",
}
_UPDATE_LOCK = threading.RLock()
_UPDATE_FETCH_LOCK = threading.Lock()
_UPDATE_CHECK = {"checked_at": 0.0, "data": None, "error": "", "checking": False}
_UPDATE_JOB = dict(UPDATE_JOB_INIT)
_TELA_VERSION_CACHE = {"key": "", "version": ""}


class UpdateError(Exception):
    pass


def _http_get_bytes(url: str, timeout: float = 30.0, max_bytes: int = 4 * 1024 * 1024) -> bytes:
    import urllib.request
    import urllib.error
    headers = {"User-Agent": "TelaStudio/2.0", "Accept": "application/vnd.github+json"}
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if token and "api.github.com" in url:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise UpdateError("远程文件过大（超过 %d MB）" % (max_bytes // (1024 * 1024)))
            return data
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        try:
            msg = (json.loads(body) or {}).get("message") or ""
        except Exception:
            msg = body[:180]
        if exc.code == 403 and "rate limit" in (msg or "").lower():
            raise UpdateError("GitHub API 访问频率受限，请稍后再试（可在环境变量 GITHUB_TOKEN 配置 Token）")
        if exc.code == 404:
            raise UpdateError("没有找到 GitHub Release：%s" % url)
        raise UpdateError("请求 GitHub 失败（HTTP %s）：%s" % (exc.code, msg or exc.reason))
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError("连接 GitHub 失败：%s" % exc)


def _semver_tuple(version: str):
    s = str(version or "").strip().lstrip("vV")
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$", s)
    if not m:
        return None
    return tuple(int(x) for x in m.groups())


def version_is_newer(latest: str, current: str) -> bool:
    a, b = _semver_tuple(latest), _semver_tuple(current)
    if a is None or b is None:
        return bool(latest and current and str(latest).strip().lstrip("vV") != str(current).strip().lstrip("vV"))
    return a > b


def _run_exe_version(exe: str, timeout: int = 20) -> str:
    """运行 exe --version 并解析 `sfumato tela 0.5.26 (abi v5)`。"""
    if not exe:
        return ""
    path = exe if os.path.isabs(exe) else (shutil.which(exe) or exe)
    if not os.path.isfile(path):
        return ""
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        raw = subprocess.run([path, "--version"], capture_output=True, timeout=timeout, **kwargs).stdout or b""
    except Exception:
        return ""
    try:
        text = raw.decode("utf-8", "replace")
    except Exception:
        text = ""
    m = re.search(r"\btela\s+v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)", text, re.I)
    if not m:
        m = re.search(r"\b(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)", text)
    return m.group(1) if m else ""


def tela_installed_version(cfg: dict, refresh: bool = False) -> str:
    exe = str((cfg or {}).get("tela_exe") or "").strip()
    if not exe:
        return ""
    path = exe if os.path.isabs(exe) else (shutil.which(exe) or exe)
    try:
        st = os.stat(path)
        key = "%s|%s|%s" % (os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return ""
    if not refresh and _TELA_VERSION_CACHE.get("key") == key and _TELA_VERSION_CACHE.get("version"):
        return _TELA_VERSION_CACHE["version"]
    ver = _run_exe_version(path)
    if ver:
        _TELA_VERSION_CACHE.update(key=key, version=ver)
    return ver


def _tela_install_dir(cfg: dict) -> str:
    exe = str((cfg or {}).get("tela_exe") or "").strip()
    if not exe:
        return ""
    path = exe if os.path.isabs(exe) else (shutil.which(exe) or "")
    if not path:
        return ""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        return ""
    d = os.path.dirname(path)
    if os.path.basename(d).lower() in ("bin", "bin64"):
        root = os.path.dirname(d)
    else:
        root = d
    if os.path.isdir(os.path.join(root, "assets")) or os.path.isdir(os.path.join(root, "bin")):
        return root
    return ""


def _tela_target_dir(cfg: dict) -> str:
    """一键安装/升级的目标根目录：已安装则用现有安装目录，否则用 paths.engine（默认 runtime/tela）。"""
    existing = _tela_install_dir(cfg)
    if existing:
        return existing
    engine = RT.layout.get("engine")
    if engine:
        return str(engine)
    exe = str((cfg or {}).get("tela_exe") or "").strip()
    if exe and os.path.isabs(os.path.expanduser(exe)):
        d = os.path.dirname(os.path.abspath(os.path.expanduser(exe)))
        if os.path.basename(d).lower() in ("bin", "bin64"):
            return os.path.dirname(d)
        return d
    return str(_paths.ROOT / "runtime" / "tela")


def _driver_cuda_version():
    """读取 nvidia-smi 驱动支持的最高 CUDA 版本，用于全新安装时选择 cu134 / cu128。"""
    try:
        raw = _run_native(["nvidia-smi"], timeout=8)
    except Exception:
        return None
    m = re.search(r"CUDA(?:\s+UMD)?\s+Version:\s*(\d+)\.(\d+)", raw or "", re.I)
    if not m:
        return None
    try:
        return (int(m.group(1)), int(m.group(2)))
    except Exception:
        return None


def detect_tela_cuda_variant(cfg: dict) -> str:
    env = (os.environ.get("TELA_CUDA") or "").strip().lower()
    if env in ("cu128", "cu134"):
        return env
    cfg_var = str((cfg or {}).get("cuda_variant") or "").strip().lower()
    if cfg_var in ("cu128", "cu134"):
        return cfg_var
    root = _tela_install_dir(cfg)
    if root:
        bin_dir = os.path.join(root, "bin")
        names = set()
        try:
            names = {n.lower() for n in os.listdir(bin_dir)}
        except OSError:
            pass
        if "cudart64_13.dll" in names or "cublaslt64_13.dll" in names:
            return "cu134"
        if "cudart64_12.dll" in names or "cublaslt64_12.dll" in names:
            return "cu128"
        try:
            for n in os.listdir(root):
                m = re.search(r"tela-windows-x86_64-(cu\d+)\.zip$", n, re.I)
                if m:
                    return m.group(1).lower()
        except OSError:
            pass
    drv = _driver_cuda_version()
    if drv:
        return "cu134" if drv >= (13, 0) else "cu128"
    return "cu128"


def fetch_latest_tela_release() -> dict:
    url = "%s/repos/%s/releases/latest" % (TELA_UPDATE_API_BASE, TELA_REPO)
    raw = _http_get_bytes(url, timeout=25.0)
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise UpdateError("GitHub Release 返回不是合法 JSON：%s" % exc)
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise UpdateError("GitHub Release 返回缺少 tag_name")
    return data


def _pick_release_asset(release: dict, variant: str):
    if not sys.platform.startswith("win"):
        return None, "当前一键升级仅支持 Windows x86_64 安装包"
    want = ("tela-windows-x86_64-%s.zip" % variant).lower()
    assets = release.get("assets") if isinstance(release.get("assets"), list) else []
    picked = None
    sums = None
    candidates = []
    for a in assets:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "")
        low = name.lower()
        if low == want:
            picked = a
        if low.startswith("tela-windows-x86_64-cu") and low.endswith(".zip"):
            candidates.append(a)
        if low == "sha256sums.txt":
            sums = a
    if not picked and candidates:
        # 期望通道缺包时回退到 Release 中另一个可用的 Windows 包
        other = "cu128" if variant == "cu134" else "cu134"
        want_other = ("tela-windows-x86_64-%s.zip" % other).lower()
        for a in candidates:
            if str(a.get("name") or "").lower() == want_other:
                picked = a
                break
        if not picked:
            picked = candidates[0]
    if not picked:
        return None, "Release %s 中没有找到安装包 %s" % (release.get("tag_name") or "", want)
    url = picked.get("browser_download_url") or picked.get("url") or ""
    if not url:
        return None, "Release 资产 %s 缺少下载地址" % want
    return {
        "name": str(picked.get("name") or ""),
        "size": int(picked.get("size") or 0),
        "url": str(url),
        "checksum_url": str((sums or {}).get("browser_download_url") or ""),
        "checksum_name": str((sums or {}).get("name") or ""),
    }, ""


def build_update_info(release: dict, cfg: dict) -> dict:
    variant = detect_tela_cuda_variant(cfg)
    asset, asset_err = _pick_release_asset(release, variant)
    if asset and asset.get("name"):
        m = re.search(r"tela-windows-x86_64-(cu\d+)\.zip$", asset["name"], re.I)
        if m:
            variant = m.group(1).lower()
    current = tela_installed_version(cfg, refresh=True)
    installed = bool(current)
    latest = str(release.get("tag_name") or "").strip().lstrip("vV")
    has_update = bool(installed and latest and version_is_newer(latest, current))
    needs_install = bool(latest and not installed)
    return {
        "repo": TELA_REPO,
        "installed": installed,
        "needs_install": needs_install,
        "current_version": current,
        "latest_version": latest,
        "has_update": has_update,
        "tag_name": str(release.get("tag_name") or ""),
        "release_name": str(release.get("name") or ""),
        "release_url": str(release.get("html_url") or ""),
        "published_at": str(release.get("published_at") or ""),
        "release_notes": str(release.get("body") or ""),
        "prerelease": bool(release.get("prerelease")),
        "cuda_variant": variant,
        "install_dir": _tela_target_dir(cfg),
        "asset": asset,
        "asset_error": asset_err,
        "checked_at": int(time.time()),
    }


def update_check(cfg: dict, force: bool = False) -> dict:
    now = time.time()
    with _UPDATE_LOCK:
        if not force and _UPDATE_CHECK["data"] and now - float(_UPDATE_CHECK.get("checked_at") or 0) < 600:
            return dict(_UPDATE_CHECK["data"])
    with _UPDATE_FETCH_LOCK:
        # 双检查：等待网络锁期间可能已有其它线程完成刷新
        with _UPDATE_LOCK:
            if not force and _UPDATE_CHECK["data"] and time.time() - float(_UPDATE_CHECK.get("checked_at") or 0) < 600:
                return dict(_UPDATE_CHECK["data"])
            _UPDATE_CHECK["checking"] = True
        try:
            release = fetch_latest_tela_release()
            info = build_update_info(release, cfg)
            with _UPDATE_LOCK:
                _UPDATE_CHECK["data"] = info
                _UPDATE_CHECK["checked_at"] = time.time()
                _UPDATE_CHECK["error"] = ""
            return dict(info)
        except UpdateError as exc:
            with _UPDATE_LOCK:
                _UPDATE_CHECK["error"] = str(exc)
            raise
        except Exception as exc:
            msg = "检查更新失败：%s" % exc
            with _UPDATE_LOCK:
                _UPDATE_CHECK["error"] = msg
            raise UpdateError(msg)
        finally:
            with _UPDATE_LOCK:
                _UPDATE_CHECK["checking"] = False


def _job_snapshot() -> dict:
    with _UPDATE_LOCK:
        d = dict(_UPDATE_JOB)
    d["active"] = d.get("phase") in UPDATE_ACTIVE_PHASES
    return d


def _job_set(**kw):
    with _UPDATE_LOCK:
        _UPDATE_JOB.update(kw)


def update_status_payload(cfg: dict) -> dict:
    current = tela_installed_version(cfg, refresh=False)
    installed = bool(current)
    with _UPDATE_LOCK:
        data = dict(_UPDATE_CHECK["data"]) if isinstance(_UPDATE_CHECK.get("data"), dict) else {}
        error = _UPDATE_CHECK.get("error") or ""
        checking = bool(_UPDATE_CHECK.get("checking"))
        checked_at = _UPDATE_CHECK.get("checked_at") or 0
    if data:
        data["current_version"] = current or data.get("current_version") or ""
        latest = data.get("latest_version") or ""
        data["installed"] = installed
        data["has_update"] = bool(installed and current and latest and version_is_newer(latest, current))
        data["needs_install"] = bool(latest and not installed)
    job = _job_snapshot()
    latest_val = data.get("latest_version") or ""
    install_dir = data.get("install_dir") or _tela_target_dir(cfg)
    return {
        "ok": True,
        "checked": bool(data),
        "checked_at": int(checked_at or 0),
        "checking": checking,
        "check_error": error,
        "installed": installed,
        "needs_install": bool(latest_val and not installed),
        "current_version": current,
        "latest_version": latest_val,
        "has_update": bool(data.get("has_update")),
        "release": {
            "tag_name": data.get("tag_name") or "",
            "name": data.get("release_name") or "",
            "url": data.get("release_url") or "",
            "published_at": data.get("published_at") or "",
            "notes": data.get("release_notes") or "",
            "prerelease": bool(data.get("prerelease")),
        } if data else None,
        "asset": data.get("asset"),
        "asset_error": data.get("asset_error") or "",
        "cuda_variant": data.get("cuda_variant") or detect_tela_cuda_variant(cfg),
        "install_dir": install_dir,
        "repo": TELA_REPO,
        "job": job,
    }


def _parse_sha256sums(text: str, asset_name: str) -> str:
    want = os.path.basename(asset_name).strip().lower()
    for line in text.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if not m:
            continue
        name = m.group(2).strip().lstrip("*").replace("\\", "/")
        if os.path.basename(name).lower() == want:
            return m.group(1).lower()
    return ""


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _download_update_file(url: str, dest: str, on_progress=None) -> tuple:
    import urllib.request
    headers = {"User-Agent": "TelaStudio/2.0", "Accept": "application/octet-stream"}
    req = urllib.request.Request(url, headers=headers)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    downloaded = 0
    last_cb = 0.0
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as fh:
            total = int(resp.headers.get("Content-Length") or 0)
            if on_progress:
                on_progress(0, total)
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                downloaded += len(chunk)
                now = time.time()
                if on_progress and (now - last_cb >= 0.35):
                    on_progress(downloaded, total)
                    last_cb = now
        os.replace(part, dest)
        if on_progress:
            on_progress(downloaded, total or downloaded)
        return downloaded, total
    except Exception as exc:
        try:
            if os.path.isfile(part):
                os.remove(part)
        except OSError:
            pass
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError("下载安装包失败：%s" % exc)


def _zip_safe_entries(zip_path: str) -> list:
    import zipfile
    with zipfile.ZipFile(zip_path, "r") as zf:
        tops = set()
        for info in zf.infolist():
            raw = info.filename
            if not raw:
                continue
            name = raw.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise UpdateError("升级包包含非法绝对路径：%s" % raw)
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if any(p == ".." for p in parts):
                raise UpdateError("升级包包含路径穿越条目：%s" % raw)
            if parts:
                tops.add(parts[0])
    unknown = sorted(t for t in tops if t not in TELA_UPDATE_ALLOWED_ENTRIES)
    if unknown:
        raise UpdateError("升级包包含未允许的顶层条目：%s" % "、".join(unknown))
    if "bin" not in tops:
        raise UpdateError("升级包缺少 bin 目录")
    return sorted(tops)


def _extract_zip_safely(zip_path: str, dest: str) -> list:
    import zipfile
    tops = _zip_safe_entries(zip_path)
    dest_abs = os.path.abspath(dest)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if not parts:
                continue
            target = os.path.abspath(os.path.join(dest_abs, *parts))
            if not (target == dest_abs or target.startswith(dest_abs + os.sep)):
                raise UpdateError("升级包条目越界：%s" % info.filename)
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
    return tops


def _remove_path(path: str):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.exists(path) or os.path.islink(path):
        os.remove(path)


def _install_package(zip_path: str, install_dir: str, entries: list, backup_dir: str) -> None:
    """把旧条目标条目移到 backup_dir 后，将安装包**直接解压进** install_dir。
    同盘 shutil.move 只是改名，没有 stage→目标目录的整目录复制；失败则删掉新文件、旧条目移回原位。"""
    os.makedirs(install_dir, exist_ok=True)
    os.makedirs(backup_dir, exist_ok=True)
    moved = []
    try:
        for entry in entries:
            dst = os.path.join(install_dir, entry)
            if not os.path.exists(dst):
                continue
            bak = os.path.join(backup_dir, entry)
            os.makedirs(os.path.dirname(bak), exist_ok=True)
            if os.path.exists(bak):
                _remove_path(bak)
            shutil.move(dst, bak)
            moved.append(entry)
        # 直接解压到引擎目录（bin/ lib/ assets/ presets/ include/ 原样落位）
        _extract_zip_safely(zip_path, install_dir)
    except Exception as exc:
        rb_errors = []
        for entry in entries:
            dst = os.path.join(install_dir, entry)
            try:
                if os.path.exists(dst):
                    _remove_path(dst)
            except Exception:
                pass
        for entry in reversed(moved):
            dst = os.path.join(install_dir, entry)
            bak = os.path.join(backup_dir, entry)
            try:
                if os.path.exists(bak):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(bak, dst)
            except Exception as e2:
                rb_errors.append("%s: %s" % (entry, e2))
        tail = "；回滚异常：" + "；".join(rb_errors) if rb_errors else "；已回滚旧文件"
        raise UpdateError("解压 Tela 运行时失败：%s%s" % (exc, tail))


def _restore_backup(backup_dir: str, install_dir: str, entries: list):
    errors = []
    for entry in entries:
        dst = os.path.join(install_dir, entry)
        bak = os.path.join(backup_dir, entry)
        try:
            if os.path.exists(dst):
                _remove_path(dst)
            if os.path.exists(bak):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(bak, dst)
        except Exception as exc:
            errors.append("%s: %s" % (entry, exc))
    if errors:
        raise UpdateError("回滚失败：" + "；".join(errors))


def _wait_new_serve(url: str, timeout: float = 300.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        h = tela_health(url, 2.0)
        if h and h.get("ready"):
            return True
        with _tela_process.LOCK:
            phase = _tela_process.STATE.get("phase")
            err = _tela_process.STATE.get("error") or ""
            proc = _tela_process.STATE.get("proc")
        if phase == "failed" or (proc is not None and proc.poll() is not None):
            raise UpdateError("新版 tela serve 启动失败：%s" % (err or "进程退出，详见服务日志"))
        time.sleep(1.0)
    raise UpdateError("等待新版 tela serve 就绪超时（%.0fs）" % timeout)


def _cleanup_update_dir(path: str):
    try:
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


def _cache_installed_version(version: str):
    with _UPDATE_LOCK:
        if isinstance(_UPDATE_CHECK.get("data"), dict):
            _UPDATE_CHECK["data"]["installed"] = True
            _UPDATE_CHECK["data"]["needs_install"] = False
            _UPDATE_CHECK["data"]["current_version"] = version
            _UPDATE_CHECK["data"]["has_update"] = False


def _update_worker(cfg: dict, url: str, info: dict, install_dir: str):
    asset = info.get("asset") or {}
    target = str(info.get("latest_version") or "").lstrip("vV")
    current = str(info.get("current_version") or "")
    inst_flag = info.get("installed")
    is_install = (inst_flag is False) or (inst_flag is None and not current)
    kind = "install" if is_install else "upgrade"
    action = "安装" if is_install else "升级"
    run_dir = os.path.join(RT.update_dir, "run_%d" % int(time.time()))
    zip_path = os.path.join(run_dir, asset.get("name") or "tela-update.zip")
    backup_dir = ""
    entries = []
    swapped = False
    serve_stopped = False
    started_at = time.time()
    _job_set(phase="downloading", kind=kind, message="正在下载 %s …" % (asset.get("name") or ""),
             progress=0, downloaded=0, total=int(asset.get("size") or 0), error="", warning="",
             backup_path="", asset_name=asset.get("name") or "", target_version=target,
             installed_version=current, started_at=started_at, finished_at=0, output="")
    try:
        os.makedirs(run_dir, exist_ok=True)
        def on_dl(done, total):
            pct = 0
            if total and total > 0:
                pct = 5 + int(min(1.0, done / float(total)) * 55)
            _job_set(phase="downloading", downloaded=int(done), total=int(total or asset.get("size") or 0),
                     progress=pct, message="正在下载 %s（%s）" % (asset.get("name") or "", _fmt_bytes(done)))
        _download_update_file(asset.get("url") or "", zip_path, on_dl)

        _job_set(phase="verifying", progress=58, message="正在校验安装包 SHA256 …")
        sums_url = asset.get("checksum_url") or ""
        if not sums_url:
            raise UpdateError("Release 缺少 SHA256SUMS.txt，无法校验安装包完整性")
        sums_raw = _http_get_bytes(sums_url, timeout=20.0, max_bytes=1024 * 1024)
        expected = _parse_sha256sums(sums_raw.decode("utf-8", "replace"), asset.get("name") or "")
        if not expected:
            raise UpdateError("SHA256SUMS.txt 中没有 %s 的校验值" % (asset.get("name") or ""))
        actual = sha256_file(zip_path)
        if actual.lower() != expected:
            raise UpdateError("安装包 SHA256 校验失败（期望 %s…，实际 %s…）" % (expected[:12], actual[:12]))
        # 只校验压缩包条目（路径穿越 / 未允许的顶层条目），此时还不解压
        entries = _zip_safe_entries(zip_path)
        _job_set(progress=68, message="安装包校验通过，准备直接解压到引擎目录 …")

        _job_set(phase="backing_up", progress=80, message=("正在准备安装目录 …" if is_install else "正在停止 tela serve 并备份旧版本 …"))
        res = stop_serve(cfg, url)
        serve_stopped = True
        if not res.get("ok"):
            raise UpdateError("停止 tela serve 失败：%s" % (res.get("error") or res.get("note") or "未知错误"))
        time.sleep(0.6)

        # 旧条目移到 runtime/downloads/_backup/…（同盘只是改名），随后 zip 直接解压进引擎目录
        backup_dir = os.path.join(RT.update_dir, "_backup",
                                  "update-v%s-%s" % (current or "new", time.strftime("%Y%m%d-%H%M%S")))
        _job_set(phase="replacing", progress=84,
                 message=("正在直接解压安装包到引擎目录 …" if is_install else "正在备份旧版并直接解压新版到引擎目录 …"),
                 backup_path=("" if is_install else backup_dir))
        _install_package(zip_path, install_dir, entries, backup_dir)
        swapped = True
        _job_set(progress=88, message="已解压到 %s，正在校验版本 …" % _paths.display(install_dir))

        # 解压完成后再验 exe 版本；不匹配会走下面的自动回滚
        exe_path = os.path.join(install_dir, "bin", "tela.exe")
        if not os.path.isfile(exe_path):
            raise UpdateError("升级包缺少 bin/tela.exe")
        new_ver = _run_exe_version(exe_path)
        if not new_ver:
            raise UpdateError("无法验证安装包内的 tela.exe --version（可能包损坏或缺少运行库）")
        if target and new_ver.lstrip("vV") != target:
            raise UpdateError("升级包版本不匹配：包内为 v%s，期望 v%s" % (new_ver, target))
        _TELA_VERSION_CACHE.update(key="", version="")
        cfg["tela_exe"] = exe_path

        if is_install:
            save_config(cfg)
            for d in (backup_dir, os.path.dirname(backup_dir)):
                try:
                    os.rmdir(d)  # 仅空目录可删
                except OSError:
                    pass
            vst = video_stack_status(cfg)
            if not vst.get("ready"):
                warn = video_missing_error(vst)
                _cache_installed_version(new_ver)
                _job_set(phase="done", progress=100, kind=kind,
                         message="Tela 引擎已安装（v%s）；缺少视频模型，服务尚未启动" % new_ver,
                         installed_version=new_ver, finished_at=time.time(), warning=warn)
                _cleanup_update_dir(run_dir)
                return
            start_res = start_serve(cfg, url)
            if not start_res.get("ok"):
                warn = "Tela 引擎已安装，但 tela serve 启动失败：%s" % (start_res.get("error") or "未知错误")
                _cache_installed_version(new_ver)
                _job_set(phase="done", progress=100, kind=kind,
                         message="Tela 引擎已安装（v%s）；服务尚未启动" % new_ver,
                         installed_version=new_ver, finished_at=time.time(), warning=warn)
                _cleanup_update_dir(run_dir)
                return
            try:
                _wait_new_serve(url, timeout=300.0)
            except UpdateError as exc:
                warn = "Tela 引擎已安装，但服务启动验证失败：%s" % exc
                _cache_installed_version(new_ver)
                _job_set(phase="done", progress=100, kind=kind,
                         message="Tela 引擎已安装（v%s）；服务尚未就绪" % new_ver,
                         installed_version=new_ver, finished_at=time.time(), warning=warn)
                _cleanup_update_dir(run_dir)
                return
            _cache_installed_version(new_ver)
            _job_set(phase="done", progress=100, kind=kind, message="安装完成：Tela v%s，服务已启动" % new_ver,
                     installed_version=new_ver, finished_at=time.time())
            _cleanup_update_dir(run_dir)
            return

        _job_set(phase="restarting", progress=92, message="正在重启 tela serve 并加载权重 …")
        start_res = start_serve(cfg, url)
        if not start_res.get("ok"):
            raise UpdateError("重启 tela serve 失败：%s" % (start_res.get("error") or "未知错误"))
        _wait_new_serve(url, timeout=300.0)
        _cache_installed_version(new_ver)
        _job_set(phase="done", progress=100, kind=kind, message="升级完成：Tela v%s" % new_ver,
                 installed_version=new_ver, finished_at=time.time())
        _cleanup_update_dir(run_dir)
        return
    except Exception as exc:
        err_msg = str(exc) or exc.__class__.__name__
        rolled_back = False
        if swapped and backup_dir:
            try:
                if is_install:
                    _job_set(phase="replacing", message="安装失败，正在清理本次写入的文件 …")
                    stop_serve(cfg, url)
                    _restore_backup(backup_dir, install_dir, entries)
                    for d in (backup_dir, os.path.dirname(backup_dir)):
                        try:
                            os.rmdir(d)
                        except OSError:
                            pass
                    rolled_back = True
                    err_msg += "（已清理本次安装文件）"
                else:
                    _job_set(phase="replacing", message="新版启动失败，正在回滚到 v%s …" % (current or "旧版本"))
                    stop_serve(cfg, url)
                    _restore_backup(backup_dir, install_dir, entries)
                    rolled_back = True
                    _TELA_VERSION_CACHE.update(key="", version="")
                    try:
                        start_serve(cfg, url)
                    except Exception:
                        pass
                    err_msg += "（已自动回滚到 v%s）" % (current or "旧版本")
            except Exception as rb_exc:
                err_msg += "；自动回滚失败：%s（备份：%s）" % (rb_exc, backup_dir)
        elif serve_stopped and not is_install:
            # 替换前失败或 _apply_package 内部已回滚：尽量把旧版服务重新拉起
            try:
                start_serve(cfg, url)
                err_msg += "（已恢复启动旧版 tela serve）"
            except Exception:
                pass
        _job_set(phase="failed", kind=kind, error=err_msg, message=action + "失败：" + err_msg,
                 finished_at=time.time())
        _cleanup_update_dir(run_dir)


def _fmt_bytes(n) -> str:
    try:
        v = float(n or 0)
    except Exception:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return ("%.1f %s" % (v, unit)) if unit != "B" else ("%d B" % int(v))
        v /= 1024.0
    return "—"


def begin_tela_update(cfg: dict, url: str):
    with _UPDATE_LOCK:
        if _UPDATE_JOB.get("phase") in UPDATE_ACTIVE_PHASES:
            return 409, {"ok": False, "busy": True, "error": "已有升级任务正在进行中"}
    try:
        info = update_check(cfg, force=True)
    except UpdateError as exc:
        return 502, {"ok": False, "error": str(exc)}
    is_install = (info.get("installed") is False) or (info.get("installed") is None and not info.get("current_version"))
    if not is_install and not info.get("has_update"):
        return 409, {"ok": False, "error": "当前已是最新版本（v%s）" % (info.get("current_version") or "?")}
    asset = info.get("asset")
    if not asset or not asset.get("url"):
        return 409, {"ok": False, "error": info.get("asset_error") or "Release 中没有可用安装包"}
    install_dir = info.get("install_dir") or _tela_target_dir(cfg)
    if not install_dir:
        return 409, {"ok": False, "error": "无法确定 Tela 安装目录（请检查 设置 → 路径与接口 → 引擎目录 paths.engine）"}
    if not is_install and not os.path.isfile(os.path.join(install_dir, "bin", "tela.exe")):
        return 409, {"ok": False, "error": "安装目录缺少 bin/tela.exe：%s" % install_dir}
    if is_install:
        try:
            os.makedirs(install_dir, exist_ok=True)
        except OSError as exc:
            return 409, {"ok": False, "error": "无法创建安装目录 %s：%s" % (install_dir, exc)}
    h = tela_health(url)
    if h and (int(h.get("jobs_in_progress") or 0) > 0 or int(h.get("jobs_queued") or 0) > 0):
        return 409, {"ok": False, "busy": True,
                     "error": "当前有生成任务在运行（队列 %s / 进行中 %s），等任务结束后再%s"
                              % (h.get("jobs_queued", 0), h.get("jobs_in_progress", 0), "安装" if is_install else "升级")}
    try:
        from ..runtime.gpu import GPU_ARBITER
        gst = GPU_ARBITER.status()
        if gst.get("busy"):
            return 409, {"ok": False, "busy": True,
                         "error": "当前有任务正在使用 GPU（%s），等任务结束后再%s"
                                  % (gst.get("kind") or gst.get("holder") or "", "安装" if is_install else "升级")}
    except Exception:
        pass
    try:
        from ..runtime.scheduler import SCHEDULER
        active_gpu = [j for j in SCHEDULER.list_jobs(active_only=True, limit=200)
                      if str(j.get("resource") or "").startswith("gpu:")]
        if active_gpu:
            return 409, {"ok": False, "busy": True,
                         "error": "当前有 %d 个 GPU 任务在排队/运行，等任务结束后再%s"
                                  % (len(active_gpu), "安装" if is_install else "升级")}
    except Exception:
        pass
    for _chk in list(BUSY_CHECKERS):
        try:
            _reason = str(_chk() or "")
        except Exception:
            _reason = ""
        if _reason:
            return 409, {"ok": False, "busy": True, "error": _reason}
    with _UPDATE_LOCK:
        if _UPDATE_JOB.get("phase") in UPDATE_ACTIVE_PHASES:
            return 409, {"ok": False, "busy": True, "error": "已有升级任务正在进行中"}
        _UPDATE_JOB.clear()
        _UPDATE_JOB.update(UPDATE_JOB_INIT)
        _UPDATE_JOB.update(phase="queued", kind=("install" if is_install else "upgrade"),
                           message=("安装任务已创建" if is_install else "升级任务已创建"), started_at=time.time(),
                           target_version=info.get("latest_version") or "",
                           installed_version=info.get("current_version") or "",
                           asset_name=asset.get("name") or "",
                           total=int(asset.get("size") or 0))
    threading.Thread(target=_update_worker, args=(cfg, url, info, install_dir), daemon=True).start()
    return 200, {"ok": True, "job": _job_snapshot(), "target_version": info.get("latest_version") or "",
                 "kind": "install" if is_install else "upgrade"}


def update_checker_loop(cfg: dict):
    """启动后台检查一次，之后每 6 小时检查 GitHub Release，供前端提醒。"""
    time.sleep(2.0)
    while True:
        try:
            update_check(cfg, force=True)
        except Exception as exc:
            with _UPDATE_LOCK:
                _UPDATE_CHECK["error"] = str(exc)
        time.sleep(6 * 3600)
