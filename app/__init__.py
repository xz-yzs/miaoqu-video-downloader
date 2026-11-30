"""秒取 MIAOQU。

启动时把项目内 vendor/ 目录加入模块搜索路径，这样依赖可以完全
放在项目里（无需全局安装），部署时拷贝整个文件夹即可。
"""
from __future__ import annotations

import sys
from pathlib import Path

_VENDOR = Path(__file__).resolve().parent.parent / "vendor"
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

__version__ = "1.0.0"
