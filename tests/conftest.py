"""pytest 公共配置：让仓库内插件与本地 NcatBot 可导入，并跳过旧版脚本。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "bridge"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# ncatbot 优先使用已安装版本；没有安装时支持 NBOT_NCATBOT_PATH 或同级 NcatBot 目录
try:
    import ncatbot  # noqa: F401
except ImportError:
    _candidates = []
    if os.environ.get("NBOT_NCATBOT_PATH"):
        _candidates.append(Path(os.environ["NBOT_NCATBOT_PATH"]))
    _candidates.append(ROOT.parent / "NcatBot")
    for _cand in _candidates:
        if (_cand / "ncatbot").is_dir():
            sys.path.insert(0, str(_cand))
            break

# 旧版硬编码路径脚本仅作历史参考，不参与 pytest 收集
collect_ignore = ["_legacy"]
