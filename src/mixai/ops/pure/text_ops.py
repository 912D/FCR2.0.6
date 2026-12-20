"""text.* —— 文本度量算子（null_policy=propagate）。"""
from __future__ import annotations

from typing import Any

from ...contracts import Kind, NullPolicy, OpSpec
from ...values import as_text
from ..registry import register

_PROPAGATE = NullPolicy.PROPAGATE


def length(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    return {"result": len(as_text(inputs["s"]))}


_SPECS = [
    OpSpec(
        id="text.len",
        kind="pure",
        inputs={"s": Kind.TEXT},
        outputs={"result": Kind.NUMBER},
        params={},
        version="1.0.0",
        hash="",
        impl="mixai.ops.pure.text_ops:length",
    ),
]

for _spec_item in _SPECS:
    register(_spec_item, length, null_policy=_PROPAGATE)

SPECS = _SPECS
