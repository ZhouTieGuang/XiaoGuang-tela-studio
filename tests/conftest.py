# -*- coding: utf-8 -*-
"""测试分层自动打标：domain → fast，其余（data/runtime/api/adapters）→ integration。

显式标记了 smoke / e2e 的用例保持原样，不被自动标记覆盖。
"""


def pytest_collection_modifyitems(items):
    for item in items:
        if "smoke" in item.keywords or "e2e" in item.keywords:
            continue
        parts = set(item.path.parts)
        if "domain" in parts and "test_services_runtime.py" not in item.path.name:
            item.add_marker("fast")
        else:
            item.add_marker("integration")