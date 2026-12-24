# -*- coding: utf-8 -*-
"""Tela Studio 启动入口（P5：原 legacy.py 的 main/启动逻辑迁到这里）。

启动流程：
  1. 加载配置、按相对项目根初始化目录与 SQLite；
  2. 注册统一调度器 worker（生图 / 合成 / 批量）与升级忙检查回调，启动调度器；
  3. 启动 FastAPI（/api/v1 + /app 静态前端 + LAN 令牌闸 + Tela 同源代理）；
  4. 按需自动拉起 tela serve，后台跑归档监听与更新检查。
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import threading
import time
import webbrowser

from .core import config as core_config
from .core import db as core_db
from .core import paths as _paths
from .core.constants import APP_ID
from .core.runtime import RT, log
from .runtime import workers as runtime_workers
from .runtime.scheduler import SCHEDULER
from .services import update as update_service
from .services.archive import archive_watcher
from .services.batch import batch_snapshot, ensure_batch_workers
from .services.image_gen import gen_jobs_public
from .services.models import list_checkpoints, preferred_checkpoint
from .services.tela_process import start_serve, tela_health
from .services.update import update_checker_loop


def _studio_upgrade_busy_reason() -> str:
    """升级/安装前的额外“忙”检查（注入 services.update 的回调）：批量生成或生图任务在跑时拒绝。"""
    try:
        batch = batch_snapshot() or {}
        if batch.get("status") == "running":
            return "分场批量生成任务正在进行，等任务结束后再升级"
    except Exception:
        pass
    try:
        if gen_jobs_public(active_only=True):
            return "有生图任务正在进行，等任务结束后再升级"
    except Exception:
        pass
    return ""


def register_busy_checks() -> None:
    """把 “批量/生图任务在跑就拒绝升级” 注入 services.update。"""
    update_service.register_busy_check(_studio_upgrade_busy_reason)


def init_services(cfg: dict | None = None) -> dict:
    """初始化目录 / SQLite / 调度器 worker / 升级忙检查回调；返回当前配置。"""
    cfg = cfg if isinstance(cfg, dict) else core_config.load_config()
    _paths.bootstrap_dirs(cfg.get("paths") or {})
    try:
        core_db.ensure_db()
    except Exception as exc:
        log("  初始化 studio.db 失败：%s" % exc)
    try:
        runtime_workers.ensure_registered()
        ensure_batch_workers()
        SCHEDULER.start()
    except Exception as exc:
        log("  启动任务调度器失败：%s" % exc)
    register_busy_checks()
    return cfg


def resolve_tela_url(cfg: dict, override: str | None = None) -> str:
    if override:
        return str(override).rstrip("/")
    listen = cfg.get("listen") or "127.0.0.1:8765"
    return "http://" + str(listen).rstrip("/")


def port_free(host, port) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def already_running(port) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
        conn.request("GET", "/api/v1/health")
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        if resp.status != 200:
            return False
        data = json.loads(raw.decode("utf-8", "replace") or "{}")
        return data.get("app") == APP_ID
    except Exception:
        return False


def main():
    parser = argparse.ArgumentParser(description="Tela Studio 控制台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--tela", default=None, help="tela serve 地址，默认取配置里的 listen")
    parser.add_argument("--no-autostart", action="store_true", help="不自动拉起 tela serve")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    if not os.path.isfile(os.path.join(str(_paths._CODE_ROOT / "web" / "app"), "index.html")):
        log("  警告：缺少 web/app/index.html（请先在 web/ui 执行 npm run build）")

    cfg = init_services()
    tela_url = resolve_tela_url(cfg, args.tela)
    from .api import context
    context.set_runtime(cfg, tela_url)

    # 单实例：已经有一份在跑就只开浏览器
    if already_running(args.port):
        url = "http://127.0.0.1:%d/" % args.port
        log("  已有一个 Tela Studio 在运行：%s" % url)
        if not args.no_open:
            webbrowser.open(url)
        return

    port = args.port
    for offset in range(20):
        if port_free(args.host, port):
            break
        port += 1
    else:
        raise SystemExit("端口 %d-%d 都被占用了" % (args.port, args.port + 19))

    import uvicorn
    from .api.app import create_app
    from .api.auth import ensure_lan_token

    extra_hosts = []
    raw_extra = str(cfg.get("extra_listen") or "").strip()
    if raw_extra:
        for a in [x.strip() for x in raw_extra.replace(";", ",").split(",") if x.strip()]:
            if a in (args.host, "127.0.0.1", "0.0.0.0", "::", ""):
                continue
            extra_hosts.append(a)
    remote_hosts = list(extra_hosts)
    if args.host not in ("127.0.0.1", "localhost", "::1", ""):
        remote_hosts.insert(0, args.host)
    lan_token, token_generated = ("", False)
    if remote_hosts:
        lan_token, token_generated = ensure_lan_token(cfg)

    fastapi_app = create_app(config=cfg, extra_hosts=extra_hosts)
    url = "http://%s:%d/" % ("127.0.0.1" if args.host in ("0.0.0.0", "") else args.host, port)

    log("")
    log("  Tela Studio")
    log("  " + "-" * 46)
    log("  页面      %s" % url)
    log("  API       %sapi/v1/  (docs: %sapi/v1/docs)" % (url, url))
    log("  后端      %s" % tela_url)
    log("  配置      %s" % core_config.CONFIG_PATH)
    log("  日志      %s" % RT.log_path)
    if remote_hosts:
        log("  LAN 令牌  %s" % ("（本次自动生成并已写入配置）" if token_generated else "（来自 config/studio.json 的 lan_token）"))
    log("  Ctrl+C 退出（不会关掉已启动的 tela 进程）")
    log("")

    if not args.no_autostart:
        h = tela_health(tela_url, 1.0)
        if h:
            log("  检测到已有 tela serve，直接复用")
        else:
            if not cfg.get("checkpoint"):
                ckpts = list_checkpoints(cfg)
                if ckpts:
                    cfg["checkpoint"] = preferred_checkpoint(ckpts)
                    core_config.save_config(cfg)
                    log("  未配置 checkpoint，自动选用 %s" % cfg["checkpoint"])
            log("  正在拉起 tela serve …")
            res = start_serve(cfg, tela_url)
            log("  %s" % ("已启动 pid=%s" % res.get("pid") if res.get("ok") else "启动失败：%s" % res.get("error")))

    threading.Thread(target=archive_watcher, args=(cfg, tela_url), daemon=True).start()
    threading.Thread(target=update_checker_loop, args=(cfg,), daemon=True).start()

    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    extra_servers = []
    for a in extra_hosts:
        try:
            scfg = uvicorn.Config(fastapi_app, host=a, port=port, log_level="warning", access_log=False)
            srv = uvicorn.Server(scfg)
            srv.install_signal_handlers = lambda: None
            extra_servers.append((a, srv))
        except Exception as exc:
            log("  附加监听 %s:%d 失败：%s（该地址远程不可用）" % (a, port, exc))
    for a, srv in extra_servers:
        threading.Thread(target=srv.run, daemon=True).start()
        tip = ("/?token=%s" % lan_token) if lan_token else "/"
        log("  远程      http://%s:%d%s（ZeroTier，需 LAN 令牌）" % (a, port, tip))
    if args.host not in ("127.0.0.1", "localhost", "::1", "") and lan_token:
        log("  远程      http://%s:%d/?token=%s" % (args.host, port, lan_token))

    main_srv = uvicorn.Server(uvicorn.Config(fastapi_app, host=args.host, port=port,
                                             log_level="warning", access_log=False))
    try:
        main_srv.run()
    except KeyboardInterrupt:
        log("\n  已退出（tela serve 仍在后台，可在页面里停止）")
    finally:
        for _a, srv in extra_servers:
            try:
                srv.should_exit = True
            except Exception:
                pass
        # 有序退出：停调度循环、关闭 SSE 订阅，避免任务状态/连接只停在内存里
        try:
            from .runtime.scheduler import SCHEDULER
            SCHEDULER.stop()
        except Exception:
            pass
        try:
            from .runtime.events import HUB
            HUB.close_all()
        except Exception:
            pass


if __name__ == "__main__":
    main()