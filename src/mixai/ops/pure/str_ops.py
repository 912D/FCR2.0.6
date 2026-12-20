"""str.* —— 文本算子（null_policy=propagate）。"""
from __future__ import annotations

from typing import Any

from ...contracts import Kind, NullPolicy, OpSpec
from ...values import as_text, invalid
from ..registry import register
from ._util import bool_param, param

_PROPAGATE = NullPolicy.PROPAGATE
_IMPL = "mixai.ops.pure.str_ops"


def _spec(
    name: str,
    inputs: dict[str, Kind],
    params: dict[str, Any] | None = None,
    output: Kind = Kind.TEXT,
) -> OpSpec:
    return OpSpec(
        id=f"str.{name}",
        kind="pure",
        inputs=inputs,
        outputs={"result": output},
        params=dict(params or {}),
        version="1.0.0",
        hash="",
        impl=f"{_IMPL}:{name}",
    )


def lower(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    return {"result": as_text(inputs["s"]).lower()}


def strip(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    text = as_text(inputs["s"])
    chars = param(params, "chars", None)
    if chars is None:
        return {"result": text.strip()}
    if not isinstance(chars, str):
        raise invalid(f"参数 'chars' 必须是 text，实际 {type(chars).__name__}")
    return {"result": text.strip(chars)}


def contains(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    text = as_text(inputs["s"])
    sub = as_text(inputs["sub"])
    case_sensitive = bool_param(params, "case_sensitive", True)
    if case_sensitive:
        return {"result": sub in text}
    return {"result": sub.casefold() in text.casefold()}


_SPECS = [
    _spec("lower", {"s": Kind.TEXT}),
    _spec("strip", {"s": Kind.TEXT}, params={"chars": None}),
    _spec(
        "contains",
        {"s": Kind.TEXT, "sub": Kind.TEXT},
        params={"case_sensitive": True},
        output=Kind.BOOL,
    ),
]

for _spec_item in _SPECS:
    register(_spec_item, globals()[_spec_item.id.split(".", 1)[1]], null_policy=_PROPAGATE)

SPECS = _SPECS
