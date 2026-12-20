"""math.* —— 纯数值算子（null_policy=propagate，除零=INVALID）。"""
from __future__ import annotations

from typing import Any

from ...contracts import Kind, NullPolicy, OpSpec
from ...values import as_number, invalid
from ..registry import register
from ._util import opt_num_param

_PURE = "pure"
_PROPAGATE = NullPolicy.PROPAGATE
_IMPL = "mixai.ops.pure.math_ops"


def _spec(
    name: str,
    *,
    inputs: dict[str, Kind] | None = None,
    params: dict[str, Any] | None = None,
) -> OpSpec:
    return OpSpec(
        id=f"math.{name}",
        kind=_PURE,
        inputs=dict(inputs or {"a": Kind.NUMBER, "b": Kind.NUMBER}),
        outputs={"result": Kind.NUMBER},
        params=dict(params or {}),
        version="1.0.0",
        hash="",
        impl=f"{_IMPL}:{name}",
    )


def _pair(inputs: dict[str, Any]) -> tuple[int | float, int | float]:
    return as_number(inputs["a"]), as_number(inputs["b"])


def add(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    left, right = _pair(inputs)
    return {"result": left + right}


def sub(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    left, right = _pair(inputs)
    return {"result": left - right}


def mul(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    left, right = _pair(inputs)
    return {"result": left * right}


def div(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    left, right = _pair(inputs)
    if right == 0:
        raise invalid("除数不能为 0")
    return {"result": left / right}


def clamp(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    value = as_number(inputs["a"])
    low = opt_num_param(params, "low", None)
    high = opt_num_param(params, "high", None)
    if low is None and high is None:
        raise invalid("clamp 至少需要 low 或 high 之一")
    if low is not None and high is not None and low > high:
        raise invalid("clamp 的 low 不能大于 high")
    result = value
    if low is not None and result < low:
        result = low
    if high is not None and result > high:
        result = high
    return {"result": result}


_SPECS = [
    _spec("add"),
    _spec("sub"),
    _spec("mul"),
    _spec("div"),
    _spec("clamp", inputs={"a": Kind.NUMBER}, params={"low": None, "high": None}),
]

for _spec_item in _SPECS:
    register(_spec_item, globals()[_spec_item.id.split(".", 1)[1]], null_policy=_PROPAGATE)

SPECS = _SPECS
