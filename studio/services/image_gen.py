# -*- coding: utf-8 -*-
"""生图适配器 + 后台生图任务队列。

- ComfyUI (z-image) 直连与 Tela 本机 (Ideogram 4.6) 两种通道；
- gen_jobs 持久化在 SQLite workspace/studio.db（jobs 表 kind='image'；服务端线程跑，刷新页面不中断，完成后自动回绑资产）。
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import re as _re
import threading
import time
from urllib.parse import urlsplit, urlencode

from ..adapters.repos.job_repo import IMAGE_JOBS
from ..core import paths as _paths
from ..core.config import job_cfg_snapshot
from ..runtime.events import HUB as _EVENT_HUB
from ..runtime.scheduler import JobCancelled, SCHEDULER
from ..core.constants import COMFY_DEFAULTS, IMAGE_MODEL_FILE
from ..core.runtime import RT, _upstream_headers
from ..domain.assets.sensitive import _GORE_TEXT_RE
from .image_store import image_paths, image_save
from .story import active_project_id, load_story_project, normalize_story_project, find_asset_in, bind_asset_image
from .style import sensitive_asset_proxy_kind, compose_asset_prompt


def comfy_cfg(cfg: dict) -> dict:
    cc = dict(COMFY_DEFAULTS)
    cur = cfg.get("comfyui") if isinstance(cfg.get("comfyui"), dict) else {}
    for k, v in cur.items():
        if k in cc and v is not None and v != "":
            cc[k] = v
    addr = str(cc.get("base_url") or "").strip()
    if not addr.startswith("http"):
        addr = "http://" + addr
    cc["base_url"] = addr.rstrip("/")
    return cc


class _ComfyHttp:
    """直连本机 ComfyUI 的极简 HTTP 客户端（不走系统代理）。"""

    def __init__(self, base_url, timeout=30):
        u = urlsplit(base_url)
        self.host = u.hostname or "127.0.0.1"
        self.port = u.port or 80
        self.timeout = timeout

    def request(self, method, path, body=None, timeout=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
        try:
            headers, data = {}, None
            if body is not None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, raw
        finally:
            try:
                conn.close()
            except Exception:
                pass


def _comfy_error_text(raw) -> str:
    try:
        d = json.loads((raw or b"").decode("utf-8", "replace"))
    except Exception:
        return ""
    if not isinstance(d, dict):
        return ""
    msg = ""
    err = d.get("error")
    if isinstance(err, dict):
        msg = "；".join(x for x in [str(err.get("message") or ""), str(err.get("details") or "")] if x)
    elif err:
        msg = str(err)
    ne = d.get("node_errors") or {}
    if isinstance(ne, dict):
        for nid, info in list(ne.items())[:2]:
            if not isinstance(info, dict):
                continue
            for e in (info.get("errors") or [])[:2]:
                if isinstance(e, dict):
                    t = str(e.get("message") or "") + (("：" + str(e.get("details"))) if e.get("details") else "")
                    if t.strip():
                        msg = (msg + "；" if msg else "") + "节点%s %s" % (nid, t.strip())
    return msg or (raw or b"").decode("utf-8", "replace")[:300]


def _comfy_history_error(entry: dict) -> str:
    st = entry.get("status") or {}
    for m in reversed(st.get("messages") or []):
        if isinstance(m, (list, tuple)) and len(m) == 2 and m[0] == "execution_error":
            info = m[1] if isinstance(m[1], dict) else {}
            node = info.get("node_type") or info.get("node_id") or ""
            msg = info.get("exception_message") or str(info)
            return ("%s: %s" % (node, str(msg).strip())) if node else str(msg).strip()
    return str(st.get("status_str") or "未知错误")


def comfy_ping(cfg: dict) -> dict:
    cc = comfy_cfg(cfg)
    cli = _ComfyHttp(cc["base_url"], timeout=4)
    try:
        status, raw = cli.request("GET", "/system_stats")
    except Exception as exc:
        return {"ok": False, "url": cc["base_url"],
                "error": "连不上 ComfyUI（%s）：%s" % (cc["base_url"], exc)}
    if status != 200:
        return {"ok": False, "url": cc["base_url"], "error": "ComfyUI HTTP %d" % status}
    info = {}
    try:
        d = json.loads(raw.decode("utf-8", "replace")) or {}
        si = d.get("system") or {}
        devs = d.get("devices") or []
        dev = devs[0] if devs and isinstance(devs[0], dict) else {}
        info = {"version": si.get("comfyui_version") or "", "python": si.get("python_version") or "",
                "device": dev.get("name") or "", "vram_total": dev.get("vram_total") or 0,
                "vram_free": dev.get("vram_free") or 0}
    except Exception:
        pass
    return {"ok": True, "url": cc["base_url"], **info}


def _pick_seed(seed):
    if seed not in (None, ""):
        try:
            return abs(int(float(seed))) % (2 ** 48)
        except (TypeError, ValueError):
            pass
    return (int(time.time() * 1000) ^ int.from_bytes(os.urandom(4), "big")) % (2 ** 48)


def size_to_wh(size, default=(1024, 1024)):
    m = _re.match(r"^\s*(\d{2,5})\s*[x×*]\s*(\d{2,5})\s*$", str(size or ""))
    if not m:
        return default
    w = max(256, min(2048, int(m.group(1))))
    h = max(256, min(2048, int(m.group(2))))
    w = max(16, int(round(w / 16.0)) * 16)
    h = max(16, int(round(h / 16.0)) * 16)
    return w, h


def comfy_zimage_graph(cc: dict, prompt: str, width: int, height: int, seed: int, steps=None, cfg_scale=None) -> dict:
    """z-image-turbo 文生图 API 版工作流（对应 ComfyUI 工作流 image_z_image_turbo_int8.json）。"""
    try:
        steps_i = int(steps or cc.get("steps") or 8)
    except (TypeError, ValueError):
        steps_i = 8
    steps_i = max(1, min(60, steps_i))
    try:
        cfgv = float(cfg_scale if cfg_scale not in (None, "") else (cc.get("cfg") if cc.get("cfg") not in (None, "") else 1.0))
    except (TypeError, ValueError):
        cfgv = 1.0
    try:
        shift = float(cc.get("shift") or 3.0)
    except (TypeError, ValueError):
        shift = 3.0
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": cc["model"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": cc["text_encoder"], "type": "lumina2", "weight_dtype": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": cc["vae"]}},
        "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": shift}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "6": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["5", 0]}},
        "7": {"class_type": "EmptySD3LatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
        "8": {"class_type": "KSampler", "inputs": {
            "model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0], "latent_image": ["7", 0],
            "seed": int(seed), "control_after_generate": "fixed", "steps": steps_i, "cfg": cfgv,
            "sampler_name": cc.get("sampler") or "res_multistep", "scheduler": cc.get("scheduler") or "simple",
            "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": "tela_studio"}},
    }


def comfy_generate(cfg: dict, prompt: str, size: str = "1024x1024", seed=None, steps=None,
                   progress_cb=None, timeout=None) -> dict:
    """调 ComfyUI 的 z-image 工作流出图（文生图）。返回 {blob, w, h, size, seed, model, steps, elapsed}。"""
    cc = comfy_cfg(cfg)
    try:
        tmo = float(timeout or cc.get("timeout") or 300)
    except (TypeError, ValueError):
        tmo = 300.0
    w, h = size_to_wh(size)
    sd = _pick_seed(seed)
    graph = comfy_zimage_graph(cc, prompt, w, h, sd, steps=steps)
    cli = _ComfyHttp(cc["base_url"], timeout=20)
    t0 = time.time()
    try:
        status, raw = cli.request("POST", "/prompt", {"prompt": graph, "client_id": "tela-studio"})
    except Exception as exc:
        raise RuntimeError("连不上 ComfyUI（%s）。请先启动 ComfyUI（端口 8001），或到设置里把生图引擎切回 Tela(Ideogram)：%s"
                           % (cc["base_url"], exc))
    if status != 200:
        msg = _comfy_error_text(raw) or ("HTTP %d" % status)
        raise RuntimeError("ComfyUI 拒绝了任务：%s" % msg)
    try:
        res = json.loads(raw.decode("utf-8", "replace")) or {}
    except Exception:
        raise RuntimeError("ComfyUI 返回无法解析")
    pid = str(res.get("prompt_id") or "")
    if not pid:
        raise RuntimeError("ComfyUI 没有返回 prompt_id：%s" % (_comfy_error_text(raw) or raw[:200]))
    if progress_cb:
        progress_cb(6, "ComfyUI 已接收，排队/加载模型中…")
    deadline = time.time() + tmo
    est = max(10.0, float(steps or cc.get("steps") or 8) * 2.5 + 8)
    last_p = -1
    while time.time() < deadline:
        time.sleep(1.0)
        try:
            st, rb = cli.request("GET", "/history/" + pid, timeout=15)
        except Exception:
            continue
        if st != 200:
            continue
        try:
            hist = json.loads(rb.decode("utf-8", "replace")) or {}
        except Exception:
            continue
        entry = hist.get(pid)
        if entry:
            status_str = str((entry.get("status") or {}).get("status_str") or "")
            if status_str == "error":
                raise RuntimeError("ComfyUI 执行失败：%s" % _comfy_history_error(entry))
            outputs = entry.get("outputs") or {}
            for node in outputs.values():
                if not isinstance(node, dict):
                    continue
                for im in (node.get("images") or []):
                    if not isinstance(im, dict) or not im.get("filename"):
                        continue
                    path = "/view?" + urlencode({"filename": im.get("filename"),
                                                 "subfolder": im.get("subfolder") or "",
                                                 "type": im.get("type") or "output"})
                    try:
                        st2, blob = cli.request("GET", path, timeout=60)
                    except Exception as exc:
                        raise RuntimeError("取回 ComfyUI 图片失败：%s" % exc)
                    if st2 != 200 or not blob:
                        raise RuntimeError("取回 ComfyUI 图片失败 HTTP %d" % st2)
                    return {"blob": blob, "w": w, "h": h, "size": "%dx%d" % (w, h), "seed": sd,
                            "model": cc["model"], "steps": int(steps or cc.get("steps") or 8),
                            "sampler": cc.get("sampler") or "", "cfg": cc.get("cfg") or "",
                            "shift": cc.get("shift") or "", "elapsed": round(time.time() - t0, 1)}
            # 完成但没有图片输出
            raise RuntimeError("ComfyUI 跑完了但没有返回图片")
        if progress_cb:
            p = min(92, int(6 + (time.time() - t0) / est * 86))
            if p != last_p:
                last_p = p
                progress_cb(p, "ComfyUI · z-image 生成中…")
    try:
        cli.request("POST", "/interrupt", {})
    except Exception:
        pass
    raise RuntimeError("ComfyUI 生成超时（%d 秒）" % int(tmo))


def _tela_http_json(url: str, method: str, path: str, body=None, headers=None, timeout=600):
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    try:
        hd = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hd["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hd)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, raw
    finally:
        try:
            conn.close()
        except Exception:
            pass


def tela_image_generate(cfg: dict, tela_url: str, prompt: str, size: str = "1024x1024", seed=None,
                        steps=None, refs_data=None, progress_cb=None) -> dict:
    """走 tela serve 的 Ideogram 4.6 出图（保留原通道，支持参考图/LoRA 启动参数）。"""
    t0 = time.time()
    model = ((cfg.get("models") or {}).get("image") or {}).get("checkpoint") or IMAGE_MODEL_FILE
    refs = [str(x) for x in (refs_data or [])[:4] if isinstance(x, str) and x.startswith("data:image/")]
    sd = _pick_seed(seed) if seed not in (None, "") else None
    payload = {"prompt": prompt, "refs": refs, "model": model, "size": size or "1024x1024",
               "steps": int(steps or 12), "sampler": "euler", "response_format": "url", "output_format": "png"}
    if sd is not None:
        payload["seed"] = sd
    options = []
    if len(refs) >= 2:
        options.append("snapback=off")
    if options:
        payload["options"] = options
    if progress_cb:
        progress_cb(8, "Tela · Ideogram 出图中…")
    try:
        status, raw = _tela_http_json(tela_url, "POST", "/v1/images/generations", payload,
                                      _upstream_headers(cfg), timeout=900)
    except Exception as exc:
        raise RuntimeError("连不上 tela serve（%s）：%s" % (tela_url, exc))
    if status != 200:
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
            msg = (d.get("error") or {}).get("message") if isinstance(d.get("error"), dict) else d.get("error")
        except Exception:
            msg = ""
        msg_txt = msg or raw[:200].decode("utf-8", "replace")
        hint = ""
        if "no such file or directory" in str(msg_txt).lower():
            hint = "（LoRA 等模型文件未找到；请用「启动 Tela Studio.cmd」重启服务，会自动把 --lora 文件名解析成模型库绝对路径）"
        raise RuntimeError("Tela 生图失败 HTTP %d：%s%s" % (status, msg_txt, hint))
    try:
        res = json.loads(raw.decode("utf-8", "replace")) or {}
    except Exception:
        raise RuntimeError("tela 返回无法解析")
    item = (res.get("data") or [{}])[0] if isinstance(res.get("data"), list) and res.get("data") else {}
    blob = b""
    if item.get("b64_json"):
        try:
            blob = base64.b64decode(item["b64_json"])
        except Exception:
            blob = b""
    elif item.get("url"):
        u = str(item["url"])
        up = urlsplit(u)
        path = up.path + (("?" + up.query) if up.query else "")
        if up.scheme in ("http", "https") and up.hostname not in ("127.0.0.1", "localhost"):
            parts = urlsplit(tela_url)
            conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=120)
            try:
                conn.request("GET", u, headers=_upstream_headers(cfg))
                r2 = conn.getresponse()
                blob = r2.read() if r2.status == 200 else b""
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        else:
            st2, b2 = _tela_http_json(tela_url, "GET", path, None, _upstream_headers(cfg), timeout=120)
            blob = b2 if st2 == 200 else b""
    if not blob:
        raise RuntimeError("tela 返回里没有图片数据")
    wh = str(res.get("size") or size or "1024x1024").split("x")
    return {"blob": blob, "w": int(wh[0] or 0) if wh and str(wh[0]).isdigit() else 0,
            "h": int(wh[1] or 0) if len(wh) > 1 and str(wh[1]).isdigit() else 0,
            "size": res.get("size") or size or "1024x1024", "seed": sd if sd is not None else "",
            "model": res.get("model") or model, "steps": payload["steps"], "sampler": "euler",
            "elapsed": round(time.time() - t0, 1)}


# ---------- 生图后台任务（持久化，页面刷新/断开都不中断） ----------
GEN_JOBS_LOCK = threading.Lock()
GEN_JOBS_CACHE = {"loaded": False, "jobs": []}
GEN_JOB_REFS = {}  # jid -> [dataUrl]（参考图 base64 太大，只放内存，不写进 gen_jobs.json）
GEN_JOB_FIELDS_PUBLIC = ("id", "kind", "status", "progress", "stage", "createdAt", "updatedAt",
                         "owner", "prompt", "size", "model", "provider", "elapsed", "error", "result",
                         "requested_refs", "refs_used", "bound")


def _gen_jobs_load() -> list:
    if GEN_JOBS_CACHE["loaded"]:
        return GEN_JOBS_CACHE["jobs"]
    try:
        rows = IMAGE_JOBS.list()
    except Exception:
        rows = []
    jobs = [j for j in rows[:60] if isinstance(j, dict) and j.get("id")]
    # 上次进程退出时还在 running 的任务：已中断，标失败（线程已不在）
    changed = False
    for j in jobs:
        if j.get("status") == "running":
            j["status"] = "failed"
            j["error"] = "服务重启，任务被中断（请重新点击生成）"
            j["updatedAt"] = int(time.time())
            changed = True
    GEN_JOBS_CACHE["jobs"] = jobs
    GEN_JOBS_CACHE["loaded"] = True
    if changed:
        _gen_jobs_write()
    return jobs


def _gen_jobs_write() -> None:
    """整册写回 SQLite（studio.db jobs 表 kind='image'），最多保留最近 60 条。"""
    try:
        jobs = GEN_JOBS_CACHE["jobs"][:60]
        GEN_JOBS_CACHE["jobs"] = jobs
        IMAGE_JOBS.replace_all(jobs)
    except Exception:
        pass


def _gen_job_persist(j: dict) -> None:
    try:
        IMAGE_JOBS.upsert(j)
    except Exception:
        pass


def _gen_job_find(jid: str):
    for j in GEN_JOBS_CACHE["jobs"]:
        if j.get("id") == jid:
            return j
    return None


def _gen_job_public(j: dict) -> dict:
    return {k: j.get(k) for k in GEN_JOB_FIELDS_PUBLIC}


def gen_jobs_public(active_only: bool = False) -> list:
    with GEN_JOBS_LOCK:
        jobs = _gen_jobs_load()
        out = [_gen_job_public(j) for j in jobs if (not active_only or j.get("status") == "running")]
    return out[:40]


def _gen_job_update(jid: str, **patch) -> None:
    pub = None
    with GEN_JOBS_LOCK:
        j = _gen_job_find(jid)
        if not j:
            return
        j.update(patch)
        j["updatedAt"] = int(time.time())
        _gen_job_persist(j)
        pub = _gen_job_public(j)
    if pub:
        try:
            _EVENT_HUB.publish("image.updated", {"job": pub}, persist=True)
        except Exception:
            pass


def cancel_legacy_job(jid: str) -> None:
    """调度层取消排队的生图任务时，把 legacy 生图记录标成已取消（避免前端一直看到 running）。"""
    pub = None
    with GEN_JOBS_LOCK:
        _gen_jobs_load()
        j = _gen_job_find(jid)
        if not j or j.get("status") != "running":
            return
        j.update(status="failed", stage="已取消", error="任务已取消", updatedAt=int(time.time()))
        _gen_job_persist(j)
        pub = _gen_job_public(j)
    if pub:
        try:
            _EVENT_HUB.publish("image.updated", {"job": pub}, persist=True)
        except Exception:
            pass


_IMAGE_POLICY_ERR_RE = re.compile(
    r"content[_ -]?policy|safety|sensitive|moderation|nsfw|violat|blocked|not allowed|refus|reject|"
    r"unacceptable|prohibited|审核|敏感|违规|拒绝|违法|禁止", re.I)


def _is_image_policy_error(msg) -> bool:
    return bool(_IMAGE_POLICY_ERR_RE.search(str(msg or "")))


def _image_safe_retry_prompt(prompt: str, owner: dict, cfg: dict) -> str:
    """生图被内容审核拒绝时，尝试用合规替代描述重试一次。"""
    owner = owner if isinstance(owner, dict) else {}
    code = str(owner.get("code") or "").strip().upper()
    pid = owner.get("project") or active_project_id()
    if owner.get("type") == "asset" and code:
        try:
            proj = normalize_story_project(load_story_project(pid))
            asset = find_asset_in(proj.get("assets") or {}, code) or {}
            name = str(asset.get("name") or "")
            kind = sensitive_asset_proxy_kind(name, prompt)
            if kind:
                return compose_asset_prompt("", proj, code)
        except Exception:
            pass
    # 通用兜底：剔除含血腥/尸体/伤口字眼的分句，再补干净画面说明
    keep = []
    for c in re.split(r"[，,；;。\n]+", str(prompt or "")):
        c = c.strip()
        if not c or _GORE_TEXT_RE.search(c):
            continue
        keep.append(c)
    out = "，".join(keep).strip("，")
    if out and not re.search(r"画面干净|画面整洁", out):
        out += "，画面整洁干净，无文字无水印"
    return out if out and out != str(prompt or "").strip() else ""


def _gen_image_worker(jid: str, cfg: dict, tela_url: str, sched_ctx=None, raise_on_error: bool = False):
    """执行一条生图任务并更新服务端生图任务记录（供 SSE image.updated / 列表查询）。

    sched_ctx：JobScheduler 上下文（同步汇报进度/阶段，失败时按 raise_on_error 抛给调度器）。
    返回产物摘要 dict（media_id / iid 等），失败返回 None 或向上抛。
    """
    with GEN_JOBS_LOCK:
        j = _gen_job_find(jid)
        job = dict(j) if j else None
    if not job:
        return None
    t0 = time.time()
    last = {"p": 0}

    def cb(p, stage):
        p = max(0, min(99, int(p)))
        if p <= last["p"] and stage == last.get("stage"):
            return
        last["p"] = p
        last["stage"] = stage
        _gen_job_update(jid, progress=p, stage=stage, elapsed=round(time.time() - t0, 1))
        if sched_ctx is not None:
            sched_ctx.update(progress=p, stage=stage)

    try:
        if sched_ctx is not None:
            sched_ctx.check_cancelled()
        provider = job.get("provider") or "comfyui"
        prompt = job.get("prompt") or ""
        size = job.get("size") or "1024x1024"
        seed = job.get("seed")
        steps = job.get("steps")
        if provider == "comfyui":
            res = comfy_generate(cfg, prompt, size=size, seed=seed, steps=steps, progress_cb=cb)
            refs_used = 0
        else:
            refs_data = GEN_JOB_REFS.pop(jid, []) or []
            try:
                res = tela_image_generate(cfg, tela_url, prompt, size=size, seed=seed, steps=steps,
                                          refs_data=refs_data, progress_cb=cb)
            except Exception as exc:
                retry_prompt = ""
                if _is_image_policy_error(str(exc)):
                    retry_prompt = _image_safe_retry_prompt(prompt, job.get("owner") or {}, cfg)
                if not retry_prompt or retry_prompt == prompt:
                    raise
                prompt = retry_prompt
                _gen_job_update(jid, prompt=prompt, stage="触发内容审核，改用合规描述重试…")
                cb(15, "触发内容审核，改用合规描述重试…")
                res = tela_image_generate(cfg, tela_url, prompt, size=size, seed=seed, steps=steps,
                                          refs_data=refs_data, progress_cb=cb)
            refs_used = len(refs_data)
        if sched_ctx is not None:
            sched_ctx.check_cancelled()
        cb(96, "保存图片并回填…")
        iid = "img_" + base64.b32encode(os.urandom(6)).decode("ascii").lower().replace("=", "")[:8] + "_" + \
              format(int(time.time() * 1000) % 0xFFFFFF, "x")
        data_url = "data:image/png;base64," + base64.b64encode(res["blob"]).decode("ascii")
        meta = {
            "id": iid, "createdAt": int(time.time()), "prompt": prompt, "size": res.get("size") or size,
            "w": res.get("w") or 0, "h": res.get("h") or 0, "seed": res.get("seed") if res.get("seed") is not None else "",
            "model": res.get("model") or "", "steps": res.get("steps") or "", "sampler": res.get("sampler") or "",
            "cfg": res.get("cfg", ""), "shift": res.get("shift", ""),
            "refsCount": refs_used, "elapsed": res.get("elapsed") or round(time.time() - t0, 1),
            "provider": provider, "data": data_url,
        }
        saved = image_save(cfg, meta)
        try:
            _EVENT_HUB.publish("media.created", {"id": saved.get("id"), "kind": "image",
                                                 "project_id": (job.get("owner") or {}).get("project") or ""},
                               persist=True)
        except Exception:
            pass
        result = {k: saved.get(k) for k in ("id", "w", "h", "size", "seed", "model", "elapsed", "createdAt")}
        result["iid"] = saved.get("id")
        bound = None
        owner = job.get("owner") if isinstance(job.get("owner"), dict) else {}
        if owner.get("type") == "asset" and owner.get("code"):
            ok, payload = bind_asset_image(cfg, str(owner.get("code")), saved["id"], True, owner.get("project"))
            bound = {"ok": bool(ok), "asset": (payload or {}).get("asset") if ok else None,
                     "status_changed": bool((payload or {}).get("status_changed")),
                     "error": "" if ok else (payload or {}).get("error") or ""}
            if not ok:
                result["bind_error"] = bound["error"]
        _gen_job_update(jid, status="done", progress=100, stage="完成", result=result, bound=bound,
                        refs_used=refs_used, elapsed=round(time.time() - t0, 1))
        result["bound"] = bound
        result["refs_used"] = refs_used
        result["elapsed"] = round(time.time() - t0, 1)
        return result
    except JobCancelled:
        GEN_JOB_REFS.pop(jid, None)
        _gen_job_update(jid, status="failed", stage="已取消", error="任务已取消", elapsed=round(time.time() - t0, 1))
        raise
    except Exception as exc:
        GEN_JOB_REFS.pop(jid, None)
        _gen_job_update(jid, status="failed", stage="失败", error=str(exc), elapsed=round(time.time() - t0, 1))
        if raise_on_error:
            raise
        return None


def gen_image_submit(cfg: dict, tela_url: str, body: dict) -> tuple:
    """校验并提交一个后台生图任务；返回 (http_status, payload)。"""
    body = body if isinstance(body, dict) else {}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return 400, {"ok": False, "error": "生图提示词为空"}
    provider = str(cfg.get("image_provider") or "comfyui").strip().lower()
    if provider not in ("comfyui", "tela"):
        provider = "comfyui"
    owner = body.get("owner") if isinstance(body.get("owner"), dict) else {"type": "gen"}
    o = {"type": str(owner.get("type") or "gen")}
    if o["type"] == "asset" and owner.get("code"):
        o["code"] = str(owner.get("code")).strip().upper()
    if owner.get("project"):
        o["project"] = str(owner.get("project"))
    owner = o
    # 资产生图：按资产类型套风格锚句（场景/道具去掉人物相关词），清理冲突画幅并统一追加正确画幅
    if owner["type"] == "asset" and owner.get("code"):
        try:
            prompt = compose_asset_prompt(prompt, load_story_project(owner.get("project") or active_project_id()), owner["code"])
        except Exception:
            pass
    # 参考图：ref_iids 从图片库读文件转 dataURL；refs_data 直接是前端给的 dataURL（工作台参考素材用）
    refs_data = []
    for iid in [str(x) for x in (body.get("ref_iids") or []) if x][:4]:
        png, _jp, _part = image_paths(cfg, iid)
        try:
            with open(png, "rb") as fh:
                refs_data.append("data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii"))
        except OSError:
            continue
    for x in (body.get("refs_data") or [])[:4]:
        if isinstance(x, str) and x.startswith("data:image/") and len(x) <= 12 * 1024 * 1024:
            refs_data.append(x)
    refs_data = refs_data[:4]
    size = str(body.get("size") or "1024x1024").strip()
    steps = body.get("steps")
    seed = body.get("seed")
    with GEN_JOBS_LOCK:
        jobs = _gen_jobs_load()
        # 已有同一归属资产在跑的生图：直接返回那一条，避免重复提交
        for j in jobs:
            if j.get("status") == "running" and owner["type"] == "asset" and \
                    (j.get("owner") or {}).get("type") == "asset" and (j.get("owner") or {}).get("code") == owner.get("code"):
                return 200, {"ok": True, "job": _gen_job_public(j), "reused": True,
                             "provider": j.get("provider")}
        # 同时只允许一个生图任务（GPU 一次一个）；若已有别的在跑则排队拒绝
        running = [j for j in jobs if j.get("status") == "running"]
        if running:
            return 409, {"ok": False, "error": "已有图片正在生成（%s），等它跑完再点" %
                         ((running[0].get("owner") or {}).get("code") or "工作台"),
                         "job": _gen_job_public(running[0])}
        jid = "gi_" + base64.b32encode(os.urandom(6)).decode("ascii").lower().replace("=", "")[:8]
        job = {
            "id": jid, "kind": "image", "status": "running", "progress": 2, "stage": "已提交",
            "createdAt": int(time.time()), "updatedAt": int(time.time()),
            "owner": owner, "prompt": prompt, "size": size, "seed": seed,
            "steps": steps if steps not in ("", None) else None,
            "provider": provider,
            "requested_refs": len(refs_data),
            "model": (comfy_cfg(cfg)["model"] if provider == "comfyui"
                      else (((cfg.get("models") or {}).get("image") or {}).get("checkpoint") or IMAGE_MODEL_FILE)),
            "error": "", "result": None,
        }
        jobs.insert(0, job)
        GEN_JOBS_CACHE["jobs"] = jobs[:60]
        _gen_jobs_write()
    if refs_data and provider == "tela":
        GEN_JOB_REFS[jid] = refs_data
    cfg_snap = job_cfg_snapshot(cfg)
    # P3：统一走 JobScheduler（image.generate，GPU 车道 + GpuArbiter 租约 + SSE job.updated）；
    # 调度器不可用（例如单元测试直接调用未启动调度器）时退回旧后台线程，任务不丢。
    try:
        from ..runtime import workers as _runtime_workers
        _runtime_workers.ensure_registered()
        sched_job = SCHEDULER.submit(
            "image.generate",
            payload={"legacy_id": jid, "provider": provider, "owner": owner, "prompt": prompt,
                     "size": size, "cfg": cfg_snap, "tela_url": tela_url},
            resource=("gpu:comfy:image" if provider == "comfyui" else "gpu:tela:image"),
            priority=10, legacy_id=jid,
            idempotency_key=(("image:asset:%s:%s" % (owner.get("project") or "", owner.get("code")))
                             if owner.get("type") == "asset" and owner.get("code") else ""),
        )
        _gen_job_update(jid, sched_id=str(sched_job.get("id") or ""))
    except Exception:
        threading.Thread(target=_gen_image_worker, args=(jid, cfg_snap, tela_url), daemon=True).start()
    return 200, {"ok": True, "job": _gen_job_public(job), "provider": provider}
