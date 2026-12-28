# -*- coding: utf-8 -*-
"""Tela 引擎升级：安装包下载的复用 / 断点续传 / 重试行为（纯本地 HTTP 桩，不出网）。"""
import http.server
import os
import re
import socket
import threading

import pytest

from studio.services import update


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D401
        return

    def do_GET(self):
        srv = self.server
        rng = self.headers.get("Range")
        srv.requests.append(rng)
        action = srv.actions.pop(0) if srv.actions else ("ok",)
        data = srv.payload
        if action[0] == "status":
            self.send_response(int(action[1]))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        m = re.match(r"^bytes=(\d+)-$", rng or "")
        start = int(m.group(1)) if m else 0
        if action[0] == "ignore_range":
            start = 0
        if start > len(data):
            self.send_response(416)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = data[start:]
        partial = (m is not None and action[0] != "ignore_range" and start > 0)
        self.send_response(206 if partial else 200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, len(data) - 1, len(data)))
        self.end_headers()
        if action[0] == "drop":
            self.wfile.write(body[:int(action[1])])
            self.wfile.flush()
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return
        self.wfile.write(body)
        self.wfile.flush()


class _Server:
    def __init__(self, payload: bytes, actions=()):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.payload = payload
        self.httpd.actions = list(actions)
        self.httpd.requests = []
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return "http://127.0.0.1:%d/pkg.zip" % self.httpd.server_address[1]

    @property
    def requests(self):
        return self.httpd.requests

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(update.time, "sleep", lambda *_a, **_k: None)


def _run(payload, actions, dest, **kw):
    srv = _Server(payload, actions)
    try:
        res = update._download_update_file(srv.url, str(dest), kw.pop("on_progress", None),
                                           expected_size=len(payload), **kw)
    finally:
        srv.close()
    return res, srv.requests


def test_download_resumes_after_connection_drop_within_one_call(tmp_path, no_sleep):
    payload = os.urandom(300_000)
    dest = tmp_path / "pkg.zip"
    progress = []
    res, reqs = _run(payload, [("drop", 100_000), ("ok",)], dest,
                     on_progress=lambda d, t: progress.append((d, t)), max_attempts=3)
    assert dest.read_bytes() == payload
    assert not (tmp_path / "pkg.zip.part").exists()
    assert res[0] == len(payload) and res[1] == len(payload) and res[2] is True
    assert reqs[0] is None and reqs[1] == "bytes=100000-"
    assert progress and progress[-1] == (len(payload), len(payload))


def test_download_resumes_existing_part_from_previous_attempt(tmp_path, no_sleep):
    payload = os.urandom(250_000)
    dest = tmp_path / "pkg.zip"
    (tmp_path / "pkg.zip.part").write_bytes(payload[:120_000])
    res, reqs = _run(payload, [], dest, max_attempts=1)
    assert dest.read_bytes() == payload
    assert reqs == ["bytes=120000-"]
    assert res[2] is True


def test_download_restarts_cleanly_when_server_ignores_range(tmp_path, no_sleep):
    payload = os.urandom(80_000)
    dest = tmp_path / "pkg.zip"
    (tmp_path / "pkg.zip.part").write_bytes(b"stale" * 200)
    res, reqs = _run(payload, [("ignore_range",)], dest, max_attempts=1)
    assert dest.read_bytes() == payload
    assert reqs == ["bytes=1000-"]
    assert res[2] is False


def test_download_keeps_partial_when_attempts_exhausted(tmp_path, no_sleep):
    payload = os.urandom(200_000)
    dest = tmp_path / "pkg.zip"
    with pytest.raises(update.UpdateError) as ei:
        _run(payload, [("drop", 50_000), ("drop", 50_000)], dest, max_attempts=2)
    assert "续传" in str(ei.value)
    assert not dest.exists()
    part = tmp_path / "pkg.zip.part"
    assert part.exists() and part.stat().st_size == 100_000


def test_download_retries_transient_http_status(tmp_path, no_sleep):
    payload = os.urandom(90_000)
    dest = tmp_path / "pkg.zip"
    res, reqs = _run(payload, [("status", 503), ("status", 429), ("ok",)], dest, max_attempts=4)
    assert dest.read_bytes() == payload
    assert len(reqs) == 3
    assert res[2] is False


def test_download_honours_complete_part_without_request(tmp_path, no_sleep):
    payload = os.urandom(40_000)
    dest = tmp_path / "pkg.zip"
    (tmp_path / "pkg.zip.part").write_bytes(payload)
    res, reqs = _run(payload, [], dest, max_attempts=1)
    assert dest.read_bytes() == payload
    assert reqs == []
    assert res[0] == len(payload)


def test_parse_content_range():
    assert update._parse_content_range("bytes 100-199/200") == (100, 200)
    assert update._parse_content_range("bytes 0-9/*") == (0, 0)
    assert update._parse_content_range("") == (None, None)


def test_download_paths_stable_and_cleanup_keeps_current_target(tmp_path, monkeypatch):
    monkeypatch.setattr(update.RT, "update_dir", str(tmp_path))
    zip_path, part_path = update._update_download_paths("0.6.1", "tela-windows-x86_64-cu134.zip")
    assert os.path.basename(zip_path) == "update-v0.6.1-tela-windows-x86_64-cu134.zip"
    assert part_path == zip_path + ".part"
    # 旧版遗留临时目录 + 其它版本残留包；当前目标包/半成品；以及 _backup 目录都不能动
    (tmp_path / "run_1798210718").mkdir()
    (tmp_path / "run_1798210718" / "x.part").write_bytes(b"old")
    (tmp_path / "update-v0.6.0-tela-windows-x86_64-cu134.zip").write_bytes(b"old")
    (tmp_path / "update-v0.6.0-tela-windows-x86_64-cu134.zip.part").write_bytes(b"old")
    (tmp_path / "_backup").mkdir()
    (tmp_path / "_backup" / "keep.txt").write_text("keep", encoding="utf-8")
    with open(zip_path, "wb") as fh:
        fh.write(b"zip")
    with open(part_path, "wb") as fh:
        fh.write(b"part")
    update._cleanup_stale_downloads(zip_path, part_path)
    assert not (tmp_path / "run_1798210718").exists()
    assert not (tmp_path / "update-v0.6.0-tela-windows-x86_64-cu134.zip").exists()
    assert not (tmp_path / "update-v0.6.0-tela-windows-x86_64-cu134.zip.part").exists()
    assert os.path.isfile(zip_path) and os.path.isfile(part_path)
    assert (tmp_path / "_backup" / "keep.txt").read_text(encoding="utf-8") == "keep"
    update._cleanup_download_artifacts(zip_path)
    assert not os.path.exists(zip_path) and not os.path.exists(part_path)