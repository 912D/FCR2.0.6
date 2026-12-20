"""graph.* —— 图查询算子。

契约的图结构是 ``{"nodes": {id: {attrs}}, "edges": [(u, v, {attrs}), ...]}``：
节点 id 是非空 text（JSON 对象键），边引用的端点必须已声明（见
``values._check_graph``）。自环在 ``direction="both"`` 时按两条邻接计入
（一次出、一次入）。
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ...contracts import ErrorCode, Kind, NullPolicy, OpSpec
from ...values import MixAIError, as_graph, kind_of
from ..registry import register
from ._util import bool_param, str_param

_PROPAGATE = NullPolicy.PROPAGATE
_IMPL = "mixai.ops.pure.graph_ops"
_DIRECTIONS = frozenset({"out", "in", "both"})
_SCALAR_KINDS = (Kind.NUMBER, Kind.BOOL, Kind.TEXT)


def _spec(
    name: str,
    params: dict[str, Any],
    output: Kind,
    output_name: str = "result",
) -> OpSpec:
    return OpSpec(
        id=f"graph.{name}",
        kind="pure",
        inputs={"graph": Kind.GRAPH},
        outputs={output_name: output},
        params=params,
        version="1.0.0",
        hash="",
        impl=f"{_IMPL}:{name}",
    )


def _direction(params: dict[str, Any]) -> str:
    direction = str_param(params, "direction", "both")
    if direction not in _DIRECTIONS:
        raise MixAIError(
            ErrorCode.INVALID,
            f"direction 只能是 out/in/both，实际 {direction!r}",
        )
    return direction


def _require_node(graph: dict[str, Any], node_id: str) -> None:
    if node_id not in graph["nodes"]:
        raise MixAIError(ErrorCode.NOT_FOUND, f"节点不存在: {node_id!r}")


def _incident_edges(
    graph: dict[str, Any],
    node_id: str,
    direction: str,
) -> Iterator[tuple[str, dict[str, Any]]]:
    """按 edges 顺序产出 (邻居 id, 边属性)；both 时先入边后出边，自环两次。"""
    for edge in graph["edges"]:
        source, target, attrs = edge
        if direction in ("in", "both") and target == node_id:
            yield source, attrs
        if direction in ("out", "both") and source == node_id:
            yield target, attrs


def degree(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    graph = as_graph(inputs["graph"])
    node_id = str_param(params, "node")
    direction = _direction(params)
    _require_node(graph, node_id)
    return {"result": sum(1 for _ in _incident_edges(graph, node_id, direction))}


def neighbors(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    graph = as_graph(inputs["graph"])
    node_id = str_param(params, "node")
    direction = _direction(params)
    with_attrs = bool_param(params, "with_attrs", True)
    _require_node(graph, node_id)

    table: list[dict[str, Any]] = []
    for neighbor_id, _edge_attrs in _incident_edges(graph, node_id, direction):
        record: dict[str, Any] = {"node": neighbor_id}
        if with_attrs:
            for name, value in graph["nodes"][neighbor_id].items():
                if name in record:
                    continue
                kind = kind_of(value)
                if kind is Kind.NULL or kind in _SCALAR_KINDS:
                    record[name] = value
        table.append(record)
    return {"table": table}


_SPECS = [
    _spec("degree", {"node": "", "direction": "both"}, Kind.NUMBER),
    _spec(
        "neighbors",
        {"node": "", "direction": "both", "with_attrs": True},
        Kind.TABLE,
        "table",
    ),
]

for _spec_item in _SPECS:
    register(_spec_item, globals()[_spec_item.id.split(".", 1)[1]], null_policy=_PROPAGATE)

SPECS = _SPECS
