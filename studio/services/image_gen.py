# -*- coding: utf-8 -*-
"""生图适配器 + 生图任务提交（统一 Job：kind=image.generate）。

- ComfyUI (z-image) 直连与 Tela 本机 (Ideogram 4.6) 两种通道；
- 生图任务统一由 JobScheduler 持有（jobs 表 kind='image.generate'），列表/进度从调度任务投影，
  不再维护第二份 legacy 生图记录；完成后自动回绑资产。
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

from ..core import paths as _paths
from ..core.config import job_cfg_snapshot
from ..runtime.events import HUB as _EVENT_HUB
from ..runtime.scheduler import JobCancelled, JobError, SCHEDULER
from ..core.constants import COMFY_DEFAULTS, IMAGE_MODEL_FILE
from ..core.runtime import RT, upstream_headers
from ..domain.assets.sensitive import GORE_TEXT_RE
from .image_store import image_paths, image_save
from .story import active_project_id, load_story_project, normalize_story_project, find_asset_in, bind_asset_image
from .style import sensitive_asset_proxy_kind, compose_asset_prompt
from .tela_process import served_mode_error
from .translation import TranslationError, translate_image_prompt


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


def tela_http_json(url: str, method: str, path: str, body=None, headers=None, timeout=600):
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
        status, raw = tela_http_json(tela_url, "POST", "/v1/images/generations", payload,
                                      upstream_headers(cfg), timeout=900)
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
                conn.request("GET", u, headers=upstream_headers(cfg))
                r2 = conn.getresponse()
                blob = r2.read() if r2.status == 200 else b""
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        else:
            st2, b2 = tela_http_json(tela_url, "GET", path, None, upstream_headers(cfg), timeout=120)
            blob = b2 if st2 == 200 else b""
    if not blob:
        raise RuntimeError("tela 返回里没有图片数据")
    wh = str(res.get("size") or size or "1024x1024").split("x")
    return {"blob": blob, "w": int(wh[0] or 0) if wh and str(wh[0]).isdigit() else 0,
            "h": int(wh[1] or 0) if len(wh) > 1 and str(wh[1]).isdigit() else 0,
            "size": res.get("size") or size or "1024x1024", "seed": sd if sd is not None else "",
            "model": res.get("model") or model, "steps": payload["steps"], "sampler": "euler",
            "elapsed": round(time.time() - t0, 1)}


# ---------- 生图任务（统一 Job：kind=image.generate，SCHEDULER 为唯一记录） ----------
GEN_REFS_LOCK = threading.Lock()
GEN_JOB_REFS = {}  # legacy_id -> [dataUrl]（参考图 base64 太大，只放内存，不写库）


def _map_sched_status(st: str) -> str:
    st = str(st or "")
    if st in ("queued", "running"):
        return "running"
    if st == "succeeded":
        return "done"
    return "failed"


def image_job_public(job: dict) -> dict:
    """调度任务（image.generate）→ 前端 ImageJob 形状（保留 id=gi_xxx 等旧字段）。"""
    job = job if isinstance(job, dict) else {}
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    result = job.get("result") if isinstance(job.get("result"), dict) else None
    st = str(job.get("status") or "")
    status = _map_sched_status(st)
    created = int(job.get("created_at") or 0)
    started = int(job.get("started_at") or 0)
    finished = int(job.get("finished_at") or 0)
    elapsed = (result or {}).get("elapsed")
    if elapsed in (None, "") and started and finished:
        elapsed = round(max(0.0, float(finished - started)), 1)
    error = ""
    if status == "failed":
        err = job.get("error")
        if isinstance(err, dict):
            error = str(err.get("message") or err.get("code") or "")
        else:
            error = str(err or "")
        if st == "cancelled" and not error:
            error = "任务已取消"
        elif st == "interrupted" and not error:
            error = "服务重启，任务被中断（请重新点击生成）"
    stage = str(job.get("stage") or "")
    if st == "queued":
        stage = stage or "排队中"
    legacy_id = str(payload.get("legacy_id") or job.get("legacy_id") or job.get("id") or "")
    return {
        "id": legacy_id,
        "sched_id": str(job.get("id") or ""),
        "kind": "image",
        "status": status,
        "progress": 100 if status == "done" else int(job.get("progress") or 0),
        "stage": stage,
        "createdAt": created,
        "updatedAt": finished or started or created,
        "owner": payload.get("owner") if isinstance(payload.get("owner"), dict) else {"type": "gen"},
        "prompt": payload.get("prompt_zh") or payload.get("prompt") or "",
        "prompt_en": (payload.get("prompt") or "") if payload.get("prompt_zh") else "",
        "size": payload.get("size") or "",
        "seed": payload.get("seed"),
        "steps": payload.get("steps"),
        "provider": payload.get("provider") or "",
        "model": ((result or {}).get("model") if isinstance(result, dict) else "") or payload.get("model") or "",
        "requested_refs": int(payload.get("requested_refs") or 0),
        "refs_used": int(((result or {}).get("refs_used") if isinstance(result, dict) else 0) or 0),
        "elapsed": elapsed,
        "error": error,
        "result": result,
        "bound": (result or {}).get("bound") if isinstance(result, dict) else None,
    }


def gen_jobs_public(active_only: bool = False) -> list:
    """生图任务列表：从调度器投影（不再有独立的 legacy 生图记录）。"""
    try:
        jobs = SCHEDULER.list_jobs(kind="image.generate", limit=60)
    except Exception:
        jobs = []
    out = [image_job_public(j) for j in jobs if isinstance(j, dict) and j.get("kind") == "image.generate"]
    if active_only:
        out = [j for j in out if j.get("status") == "running"]
    out.sort(key=lambda j: (-int(j.get("createdAt") or 0), str(j.get("sched_id") or "")), reverse=True)
    return out[:40]


def image_job_by_legacy(jid: str):
    """按 legacy 生图 id（gi_xxx）或调度任务 id 查最近的任务投影；找不到返回 None。"""
    jid = str(jid or "").strip()
    if not jid:
        return None
    try:
        jobs = SCHEDULER.list_jobs(kind="image.generate", limit=60)
    except Exception:
        jobs = []
    for j in jobs:
        p = j.get("payload") if isinstance(j.get("payload"), dict) else {}
        if str(j.get("id") or "") == jid or str(p.get("legacy_id") or "") == jid or str(j.get("legacy_id") or "") == jid:
            return image_job_public(j)
    return None


def image_job_by_sched(sched_id: str):
    jid = str(sched_id or "").strip()
    if not jid:
        return None
    j = SCHEDULER.get_job(jid)
    if j is not None and j.get("kind") == "image.generate":
        return image_job_public(j)
    return None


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
        if not c or GORE_TEXT_RE.search(c):
            continue
        keep.append(c)
    out = "，".join(keep).strip("，")
    if out and not re.search(r"画面干净|画面整洁", out):
        out += "，画面整洁干净，无文字无水印"
    return out if out and out != str(prompt or "").strip() else ""


def gen_image_worker(job_payload: dict, cfg: dict, tela_url: str, sched_ctx=None, raise_on_error: bool = True):
    """执行一条生图任务（由 JobScheduler 的 image.generate worker 调用）。

    进度/阶段直接写调度任务（job.updated 事件），不再写第二份 legacy 记录。
    返回产物摘要 dict（iid / media_id / bound / refs_used / elapsed），失败抛异常或返回 None。
    """
    job = dict(job_payload) if isinstance(job_payload, dict) else {}
    jid = str(job.get("legacy_id") or "")
    t0 = time.time()
    last = {"p": -1, "stage": ""}

    def cb(p, stage):
        p = max(0, min(99, int(p)))
        if p <= last["p"] and stage == last["stage"]:
            return
        last["p"] = p
        last["stage"] = stage
        if sched_ctx is not None:
            sched_ctx.update(progress=p, stage=stage)

    def _drop_refs():
        with GEN_REFS_LOCK:
            GEN_JOB_REFS.pop(jid, None)

    try:
        if sched_ctx is not None:
            sched_ctx.check_cancelled()
        provider = job.get("provider") or "comfyui"
        prompt = job.get("prompt") or ""
        prompt_zh = str(job.get("prompt_zh") or "")
        size = job.get("size") or "1024x1024"
        seed = job.get("seed")
        steps = job.get("steps")
        owner = job.get("owner") if isinstance(job.get("owner"), dict) else {}
        refs_data = []
        if provider == "comfyui":
            res = comfy_generate(cfg, prompt, size=size, seed=seed, steps=steps, progress_cb=cb)
        else:
            with GEN_REFS_LOCK:
                refs_data = GEN_JOB_REFS.pop(jid, []) or []
            try:
                res = tela_image_generate(cfg, tela_url, prompt, size=size, seed=seed, steps=steps,
                                          refs_data=refs_data, progress_cb=cb)
            except Exception as exc:
                retry_prompt = ""
                if _is_image_policy_error(str(exc)):
                    retry_prompt = _image_safe_retry_prompt(prompt_zh or prompt, owner, cfg)
                if not retry_prompt or retry_prompt == prompt:
                    raise
                # 内容审核重试产生的中文合规稿也必须先译成英文再发给模型
                try:
                    from ..core.config import load_config
                    retry_cfg = load_config() or cfg
                    retry_en = translate_image_prompt(retry_cfg, retry_prompt, project=None)
                    prompt = str(retry_en.get("prompt_en") or "").strip()
                    if not prompt:
                        raise TranslationError("合规重试提示词翻译为空")
                except Exception as terr:  # noqa: BLE001
                    raise JobError("图片审核重试提示词翻译失败：%s" % terr, code="translation_failed") from exc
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
            "id": iid, "createdAt": int(time.time()), "prompt": prompt, "prompt_zh": prompt_zh,
            "size": res.get("size") or size,
            "w": res.get("w") or 0, "h": res.get("h") or 0, "seed": res.get("seed") if res.get("seed") is not None else "",
            "model": res.get("model") or "", "steps": res.get("steps") or "", "sampler": res.get("sampler") or "",
            "cfg": res.get("cfg", ""), "shift": res.get("shift", ""),
            "refsCount": refs_used, "elapsed": res.get("elapsed") or round(time.time() - t0, 1),
            "provider": provider, "data": data_url,
        }
        saved = image_save(cfg, meta)
        try:
            _EVENT_HUB.publish("media.created", {"id": saved.get("id"), "kind": "image",
                                                 "project_id": owner.get("project") or ""},
                               persist=True)
        except Exception:
            pass
        result = {k: saved.get(k) for k in ("id", "w", "h", "size", "seed", "model", "elapsed", "createdAt")}
        result["iid"] = saved.get("id")
        result["media_id"] = saved.get("id")
        bound = None
        if owner.get("type") == "asset" and owner.get("code"):
            ok, payload = bind_asset_image(cfg, str(owner.get("code")), saved["id"], True, owner.get("project"))
            bound = {"ok": bool(ok), "asset": (payload or {}).get("asset") if ok else None,
                     "status_changed": bool((payload or {}).get("status_changed")),
                     "error": "" if ok else (payload or {}).get("error") or ""}
            if not ok:
                result["bind_error"] = bound["error"]
        result["bound"] = bound
        result["refs_used"] = refs_used
        result["elapsed"] = round(time.time() - t0, 1)
        return result
    except JobCancelled:
        _drop_refs()
        raise
    except Exception:
        _drop_refs()
        if raise_on_error:
            raise
        return None


def gen_image_submit(cfg: dict, tela_url: str, body: dict) -> tuple:
    """校验并提交一个后台生图任务（统一入调度器）；返回 (http_status, payload)。"""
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
    project_ctx = None
    if owner["type"] == "asset" and owner.get("code"):
        try:
            project_ctx = load_story_project(owner.get("project") or active_project_id())
            project_ctx = normalize_story_project(project_ctx)
            prompt = compose_asset_prompt(prompt, project_ctx, owner["code"])
        except Exception:
            project_ctx = None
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
    if provider == "tela":
        err = served_mode_error(cfg, tela_url, "image")
        if err:
            code = "runtime_not_ready" if "未就绪" in err else "model_mismatch"
            return (503 if code == "runtime_not_ready" else 409), {"ok": False, "error": err, "code": code}
    # 中文源稿保留；发给图片模型的是 Ideogram 4.6 自然英文提示词
    prompt_zh = prompt
    try:
        tr = translate_image_prompt(cfg, prompt_zh, project=project_ctx)
        prompt = str(tr.get("prompt_en") or "").strip()
        if not prompt:
            raise TranslationError("图片英文翻译为空")
    except TranslationError as exc:
        return 502, {"ok": False, "error": "英文翻译失败：%s" % exc, "code": "translation_failed"}
    except Exception as exc:  # noqa: BLE001
        return 502, {"ok": False, "error": "英文翻译失败：%s" % exc, "code": "translation_failed"}
    jid = "gi_" + base64.b32encode(os.urandom(6)).decode("ascii").lower().replace("=", "")[:8]
    if refs_data and provider == "tela":
        with GEN_REFS_LOCK:
            GEN_JOB_REFS[jid] = refs_data
    model = (comfy_cfg(cfg)["model"] if provider == "comfyui"
             else (((cfg.get("models") or {}).get("image") or {}).get("checkpoint") or IMAGE_MODEL_FILE))
    cfg_snap = job_cfg_snapshot(cfg)
    # 同一归属资产正在排队/生成时由调度器幂等命中返回已有任务（不再用“同时只允许一个生图任务”的 409 粗拦截）
    idem = ("image:asset:%s:%s" % (owner.get("project") or "", owner.get("code"))
            if owner["type"] == "asset" and owner.get("code") else "")
    try:
        from ..runtime import workers as _runtime_workers
        _runtime_workers.ensure_registered()
        sched_job = SCHEDULER.submit(
            "image.generate",
            payload={"legacy_id": jid, "provider": provider, "owner": owner, "prompt": prompt,
                     "prompt_zh": prompt_zh,
                     "translation": {"cached": tr.get("cached"), "translated": tr.get("translated"),
                                     "mock": bool(tr.get("mock"))},
                     "size": size, "seed": seed, "steps": steps if steps not in ("", None) else None,
                     "model": model, "requested_refs": len(refs_data),
                     "cfg": cfg_snap, "tela_url": tela_url},
            resource=("gpu:comfy:image" if provider == "comfyui" else "gpu:tela:image"),
            priority=10, legacy_id=jid, idempotency_key=idem,
        )
    except Exception as exc:
        with GEN_REFS_LOCK:
            GEN_JOB_REFS.pop(jid, None)
        return 503, {"ok": False, "error": "调度器不可用：%s" % exc, "code": "scheduler_unavailable"}
    reused = bool(sched_job.get("_deduped"))
    if reused:
        with GEN_REFS_LOCK:
            GEN_JOB_REFS.pop(jid, None)
    return 200, {"ok": True, "job": image_job_public(sched_job), "provider": provider, "reused": reused}