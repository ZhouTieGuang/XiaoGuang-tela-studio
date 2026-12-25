# -*- coding: utf-8 -*-
"""项目领域常量与保存语义（纯函数，无 I/O）。

保存语义（架构文档 §5.3，ADR-008）：
- 键存在即采用：patch 里出现某键 = 用户明确意图（空字符串/空列表表示清空）；
- 缺省继承：patch 里没出现的键一律继承旧值；
- 产物字段不可覆盖：``PRODUCT_FIELDS`` 里列出的字段无论前端传什么只认旧值。

字段清单只在本次定义，避免“保存把已生成首帧 / 校验结果 / 说话人洗掉”。
"""
from __future__ import annotations

import copy

PROJECT_ID_RE = r"^[a-z0-9][a-z0-9_-]{1,39}$"

#: project.json 当前结构版本（首次引入；后续结构变更时在 ProjectRepo 里按版本迁移）
PROJECT_SCHEMA_VERSION = 1

#: 前端可经 PATCH/PUT 保存的顶层字段（其余顶层键一律忽略）
PROJECT_EDITABLE_FIELDS = (
    "name", "theme", "outline", "title", "style", "aspect",
    "scenes", "speakers", "assets", "shot_media",
)

#: 产物字段（系统写入，客户端提交的值一律忽略）。按实体分组；只在这里维护一份。
#: 说明：assets[].images / picked 与 shot_media 的 videos / picked 目前旧前端仍通过整份
#: assets / shot_media 提交来解绑、选主图（PUT /story），所以暂不列入只读产物；
#: P4 前端改走 /assets/{code}/bind、/shots/{sid}/bind 专用接口后再收紧。
PRODUCT_FIELDS = {
    "project": ("id", "schema_version", "revision", "created_at", "updated_at"),
    "scene": ("validation",),
    "asset": (),
    "shot": (),
    "shot_media": (),
}


def merge_project_patch(old: dict, patch: dict, *, keep_client_scene_validation: bool = False) -> dict:
    """把客户端 patch 合入旧项目，返回新 dict（不修改入参）。

    规则：
    - patch 里出现的可编辑顶层键 → 采用（空字符串 / 空列表也照收，表示清空）；
    - patch 里没出现的键 → 继承 old；
    - PRODUCT_FIELDS：project 级（id/schema_version/revision/created_at/updated_at）只认旧值；
      scenes 内的 validation 按场次 id 保留旧值，新场次不带 validation。
    """
    base = copy.deepcopy(old) if isinstance(old, dict) else {}
    if not isinstance(patch, dict):
        return base
    for key in PROJECT_EDITABLE_FIELDS:
        if key in patch:
            base[key] = copy.deepcopy(patch[key])
    # scenes 里的产物字段（validation）按旧场次保留
    if "scenes" in patch and isinstance(base.get("scenes"), list):
        old_scenes = old.get("scenes") if isinstance(old, dict) and isinstance(old.get("scenes"), list) else []
        old_by_id = {}
        for sc in old_scenes:
            if isinstance(sc, dict) and sc.get("id") not in (None, ""):
                old_by_id[str(sc["id"])] = sc
        for sc in base["scenes"]:
            if not isinstance(sc, dict):
                continue
            if keep_client_scene_validation:
                # 场次移动/删除后重编号时，客户端已把 validation 随原场次对象一起移动
                if not isinstance(sc.get("validation"), dict):
                    sc.pop("validation", None)
                continue
            prev = old_by_id.get(str(sc.get("id") or ""))
            if prev is not None and "validation" in prev:
                sc["validation"] = copy.deepcopy(prev["validation"])
            else:
                sc.pop("validation", None)
    return base