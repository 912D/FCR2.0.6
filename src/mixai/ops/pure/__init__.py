"""内置 pure 算子包。

``import mixai.ops`` 时由各子模块的导入副作用完成注册；每个子模块导出
``SPECS``（``list[OpSpec]``）便于自检。
"""
from __future__ import annotations

from . import graph_ops, math_ops, ml_ops, stats_ops, str_ops, table_ops, text_ops

__all__ = [
    "graph_ops",
    "math_ops",
    "ml_ops",
    "stats_ops",
    "str_ops",
    "table_ops",
    "text_ops",
]
