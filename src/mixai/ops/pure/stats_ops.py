"""stats.* —— 描述统计（输入必须是数值 ndarray，不接受 Handle）。"""
from __future__ import annotations

from typing import Any

import numpy as np

from ...contracts import Kind, NullPolicy, OpSpec
from ...values import invalid
from ..registry import register
from ._util import finite_flat, int_param, num_param

_PROPAGATE = NullPolicy.PROPAGATE
_IMPL = "mixai.ops.pure.stats_ops"


def _spec(name: str, params: dict[str, Any] | None = None) -> OpSpec:
    return OpSpec(
        id=f"stats.{name}",
        kind="pure",
        inputs={"data": Kind.NDARRAY},
        outputs={"result": Kind.NUMBER},
        params=dict(params or {}),
        version="1.0.0",
        hash="",
        impl=f"{_IMPL}:{name}",
    )


def mean(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    flat = finite_flat(inputs["data"], "data")
    return {"result": float(flat.mean())}


def std(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    flat = finite_flat(inputs["data"], "data")
    ddof = int_param(params, "ddof", 0)
    if ddof < 0:
        raise invalid(f"ddof 不能为负: {ddof}")
    if ddof >= flat.size:
        raise invalid(f"ddof={ddof} 必须小于样本数 {flat.size}")
    return {"result": float(flat.std(ddof=ddof))}


def quantile(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    flat = finite_flat(inputs["data"], "data")
    q = num_param(params, "q", 0.5)
    if not 0.0 <= q <= 1.0:
        raise invalid(f"q 必须在 [0, 1] 内: {q}")
    return {"result": float(np.quantile(flat, q))}


_SPECS = [
    _spec("mean"),
    _spec("std", params={"ddof": 0}),
    _spec("quantile", params={"q": 0.5}),
]

for _spec_item in _SPECS:
    register(_spec_item, globals()[_spec_item.id.split(".", 1)[1]], null_policy=_PROPAGATE)

SPECS = _SPECS
