"""ml.* —— 向量距离（欧氏 / 余弦）。

余弦距离采用 ``1 - cos`` 并裁剪到 ``>= 0``（浮点误差可能产生 -1e-17）。
零向量没有方向，余弦距离抛 INVALID。
"""
from __future__ import annotations

from typing import Any

import numpy as np

from ...contracts import Kind, NullPolicy, OpSpec
from ...values import invalid
from ..registry import register
from ._util import finite_flat, str_param

_PROPAGATE = NullPolicy.PROPAGATE
_METRICS = frozenset({"euclidean", "cosine"})


def distance(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    left = finite_flat(inputs["a"], "a")
    right = finite_flat(inputs["b"], "b")
    if left.size != right.size:
        raise invalid(f"向量维度不一致: {left.size} vs {right.size}")

    metric = str_param(params, "metric", "euclidean")
    if metric == "euclidean":
        return {"result": float(np.linalg.norm(left - right))}
    if metric == "cosine":
        norm = float(np.linalg.norm(left) * np.linalg.norm(right))
        if norm == 0.0:
            raise invalid("余弦距离要求两个向量都非零")
        cos = float(np.dot(left, right) / norm)
        return {"result": max(0.0, 1.0 - cos)}
    raise invalid(f"未知距离度量: {metric!r}（支持 {sorted(_METRICS)}）")


_SPECS = [
    OpSpec(
        id="ml.distance",
        kind="pure",
        inputs={"a": Kind.NDARRAY, "b": Kind.NDARRAY},
        outputs={"result": Kind.NUMBER},
        params={"metric": "euclidean"},
        version="1.0.0",
        hash="",
        impl="mixai.ops.pure.ml_ops:distance",
    ),
]

for _spec_item in _SPECS:
    register(_spec_item, distance, null_policy=_PROPAGATE)

SPECS = _SPECS
