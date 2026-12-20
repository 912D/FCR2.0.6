"""MixAI DLC —— 数据驱动的模型升级包（纯数据，不含可执行代码）。

对外只暴露这些：
  DLC_VERSION            本版清单版本（"1.0"）
  DlcSpec                通过校验的清单（frozen dataclass）
  DlcSpecError           code + 中文 message
  load_spec()            单份装载/校验（requires 不满足抛 INCOMPATIBLE）
  scan()                 扫描 dlc\\ 目录，一条坏 DLC 不影响其它条目
  validate_requirements() 只比对 requires，返回不满足项

本子包不 import mixai 内其它模块，可以单独 `from mixai.dlc import ...`。
"""
from __future__ import annotations

from .registry import scan
from .spec import (
    CAPABILITIES,
    DLC_VERSION,
    DlcSpec,
    DlcSpecError,
    load_spec,
    validate_requirements,
)

__all__ = [
    "CAPABILITIES",
    "DLC_VERSION",
    "DlcSpec",
    "DlcSpecError",
    "load_spec",
    "scan",
    "validate_requirements",
]
