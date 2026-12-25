"""分镜 Markdown 渲染（纯函数）：分镜提示词文档、镜头表、资产库文档。"""
from .schema import ASSET_FORM, ASSET_GROUPS, ASSET_STATUS_CN
from .templates import ASSET_GENERIC_RULES


def render_storyboard_md(proj, only_scene=None):
    lines = ["# %s 分镜提示词 V3" % (proj.get("title") or "未命名"), ""]
    lines.append("> 由 Tela Studio 创作间生成 · tela-h3-storyboard 规范 · 每镜 = 一次 H3 Ref2VA 独立生成")
    lines.append("")
    scenes = proj.get("scenes") if isinstance(proj.get("scenes"), list) else None
    total = 0
    count = 0
    if scenes:
        blocks = []
        for sc in scenes:
            if not isinstance(sc, dict):
                continue
            if only_scene and sc.get("id") != only_scene:
                continue
            shots = sc.get("shots") if isinstance(sc.get("shots"), list) else []
            if not shots:
                continue
            t = sum(s.get("frames", 0) for s in shots if isinstance(s, dict))
            total += t
            count += len(shots)
            blocks.append("## %s｜%s（%d 镜 · %d 帧 · %.2f 秒）" % (sc.get("id"), sc.get("title") or "", len(shots), t, t / 24.0))
            blocks.append("")
            blocks.extend(render_shot_blocks(shots))
            blocks.append("")
        if only_scene:
            lines = lines  # 保持文档头
        lines.append("- 场次：%d ｜ 总镜数：%d ｜ 总帧数：%d ｜ 约合 %.2f 秒" % (
            len([b for b in blocks if b.startswith("## ")]), count, total, total / 24.0))
        if proj.get("speakers"):
            lines.append("- 说话人：" + "、".join("%s=%s" % (s.get("id"), s.get("name")) for s in proj["speakers"] if isinstance(s, dict)))
        lines.append("")
        lines.extend(blocks)
    else:
        shots = proj.get("shots") if isinstance(proj.get("shots"), list) else []
        if not shots:
            return "\n".join(lines)
        total = sum(s.get("frames", 0) for s in shots if isinstance(s, dict))
        lines.append("- 镜数：%d ｜ 总帧数：%d ｜ 约合 %.2f 秒" % (len(shots), total, total / 24.0))
        if proj.get("speakers"):
            lines.append("- 说话人：" + "、".join("%s=%s" % (s.get("id"), s.get("name")) for s in proj["speakers"] if isinstance(s, dict)))
        lines.append("")
        lines.extend(render_shot_blocks(shots))
        lines.append("")
    return "\n".join(lines)


def render_shot_blocks(shots):
    lines = []
    for s in shots:
        if not isinstance(s, dict):
            continue
        lines.append("### %s｜%s" % (s.get("id") or "SH??", s.get("title") or ""))
        lines.append("")
        lines.append("| Tela shot 字段 | 值 |")
        lines.append("| --- | --- |")
        ref_parts = []
        for r in (s.get("refs") or []):
            if not isinstance(r, dict):
                continue
            if r.get("type") == "prev_tail":
                from_sid = r.get("from_shot") or ""
                code = r.get("asset") or ("TAIL_" + from_sid)
                ref_parts.append("`<Picture %d>` %s 上一镜结束帧（承接 %s）" % (r["slot"], code, from_sid))
            elif r.get("type") == "custom" or (not r.get("asset") and r.get("iid")):
                ref_parts.append("`<Picture %d>` 自定义参考图 %s" % (r["slot"], r.get("name") or r.get("iid") or ""))
            else:
                ref_parts.append("`<Picture %d>` %s %s%s" % (r["slot"], r.get("asset"), r.get("name") or "",
                                                             "（复用）" if r.get("reuse") else ""))
        refs = "；".join(ref_parts)
        lines.append("| refs 顺序 | %s |" % (refs or "—"))
        frames = s.get("frames") or 107
        lines.append("| frames | %d |" % frames)
        lines.append("| seconds | %.2f |" % (frames / 24.0))
        dlg = "、".join("%s：%s" % (d.get("speaker"), d.get("text")) for d in (s.get("dialogue") or []) if isinstance(d, dict))
        lines.append("| 台词 | %s |" % (dlg or "无"))
        if s.get("scene"):
            lines.append("| 所属场 | %s |" % s["scene"])
        lines.append("")
        lines.append("```")
        lines.append(s.get("prompt") or "")
        lines.append("```")
        lines.append("")
    return lines


def render_assets_md(proj, style_info=None):
    st = style_info or {}
    lines = ["# %s 资产库 V3" % (proj.get("title") or "未命名"), ""]
    if st.get("label"):
        lines += ["- 画面风格：**%s**（%s）" % (st.get("label"), st.get("id")), ""]
    assets = proj.get("assets") or {}
    usage = {}
    scenes = proj.get("scenes") if isinstance(proj.get("scenes"), list) else []
    for sc in scenes:
        if not isinstance(sc, dict):
            continue
        for s in sc.get("shots") or []:
            if not isinstance(s, dict):
                continue
            for r in s.get("refs") or []:
                if isinstance(r, dict) and r.get("type") != "prev_tail" and r.get("asset"):
                    usage.setdefault(r.get("asset"), []).append("%s P%s" % (s.get("id"), r.get("slot")))
    lines.append(ASSET_GENERIC_RULES)
    lines.append("")
    for g, _prefix, label in ASSET_GROUPS:
        arr = assets.get(g) if isinstance(assets.get(g), list) else []
        lines.append("## %s" % label)
        lines.append("")
        lines.append("| 编号 | 名称 | 形式 | 状态 | 已绑参考图 | 使用镜号与槽位 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for a in arr:
            if not isinstance(a, dict):
                continue
            form = "已有参考图" if a.get("status") == "existing" else ASSET_FORM[g]
            use = a.get("appears") or "、".join(usage.get(a.get("code"), [])) or "—"
            imgs = "%d 张" % len(a.get("images") or []) if a.get("images") else "—"
            lines.append("| %s | %s | %s | %s | %s | %s |" % (a.get("code"), a.get("name"), form,
                                                             ASSET_STATUS_CN.get(a.get("status"), "—"), imgs, use))
        lines.append("")
        for a in arr:
            if not isinstance(a, dict):
                continue
            lines.append("### %s｜%s" % (a["code"], a.get("name") or a["code"]))
            lines.append("")
            if a.get("status") == "existing":
                lines.append("- **状态**：已有参考图（沿用现图）")
                lines.append("- **锁定要点**：%s" % (a.get("notes") or "以已确认参考图为准，禁止换脸换形"))
            elif a.get("status") == "need_image":
                lines.append("- **状态**：需出图")
                lines.append("- **建议构图**：%s" % ASSET_FORM[g])
                lines.append("- **提示词**：%s" % (a.get("image_prompt") or "（待补）"))
                lines.append("- **负面词**：%s" % (a.get("negative") or "（待补）"))
            else:
                lines.append("- **状态**：可选配套（不占槽）")
                if a.get("notes"):
                    lines.append("- **说明**：%s" % a["notes"])
            if a.get("picked"):
                lines.append("- **主参考图**：%s（生成记录编号，工作台可查看）" % a["picked"])
            elif a.get("images"):
                lines.append("- **备选参考图**：%s" % "、".join(a["images"]))
            lines.append("")
    return "\n".join(lines)
