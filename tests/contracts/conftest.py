"""tests/contracts 夹具：只补 sys.path，让契约测试能 import 后端与信号注册表。

不启服务、不建库——契约测试是纯静态对照。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "backend"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
