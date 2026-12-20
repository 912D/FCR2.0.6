"""MixAI 2.0 —— 值类型工具（契约 §1）。

职责（只依赖 numpy + 标准库 + contracts.py）：

- Python 原生值 ↔ :class:`Value` 的装箱/拆箱，严格判定 ``6 + null`` 七种值类型；
- 精确比较：``number`` 与 ``text`` 不可比（抛 INVALID），``bool`` 与 ``number``
  不互转，比较符语义与契约 ``Cmp`` 一一对应；
- null 三态策略（``propagate`` / ``error`` / ``default``）的集中实现，
  注册表与所有算子共用同一入口 :func:`prepare_null_inputs`；
- :func:`to_json_safe`：把任意值转成可进 JSON 的结构，**ndarray 一律转 Handle**。

错误统一抛 :class:`MixAIError`，携带 ``contracts.ErrorCode``。
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

import numpy as np

from .contracts import ErrorCode, Handle, Kind, NullPolicy, Value

__all__ = [
    "CMP_OPS",
    "MixAIError",
    "as_array",
    "as_bool",
    "as_graph",
    "as_kind",
    "as_number",
    "as_table",
    "as_text",
    "box",
    "check_kind",
    "compare",
    "equals",
    "handle_for",
    "invalid",
    "is_null",
    "json_default",
    "kind_of",
    "not_found",
    "null_outputs",
    "prepare_null_inputs",
    "to_json_safe",
    "to_json_text",
    "unbox",
]


# ---------------------------------------------------------------- 错误

class MixAIError(Exception):
    """契约异常：``code`` 取 ``contracts.ErrorCode``，供 RPC / 解释器统一映射。"""

    def __init__(
        self,
        code: ErrorCode | str,
        message: str,
        *,
        op_id: str | None = None,
    ) -> None:
        self.code = ErrorCode(code)
        self.message = str(message)
        self.op_id = op_id
        suffix = f" [op={op_id}]" if op_id else ""
        super().__init__(f"[{self.code.value}] {self.message}{suffix}")


def invalid(message: str) -> MixAIError:
    """构造 INVALID 错误（类型不匹配、参数非法、除零……）。"""
    return MixAIError(ErrorCode.INVALID, message)


def not_found(message: str) -> MixAIError:
    """构造 NOT_FOUND 错误（算子/节点不存在）。"""
    return MixAIError(ErrorCode.NOT_FOUND, message)


# ---------------------------------------------------------------- 类型判定

_NUMBER_TYPES = (int, float, np.integer, np.floating)


def _is_number(value: Any) -> bool:
    """number 判定：排除 bool（bool 是 int 的子类，契约要求不互转）。"""
    return not isinstance(value, (bool, np.bool_)) and isinstance(value, _NUMBER_TYPES)


def _py_number(value: Any) -> int | float:
    """把 numpy 标量归一化为 Python 原生标量（表示归一，不是语义转换）。"""
    if isinstance(value, (bool, np.bool_)):
        raise invalid("bool 不是 number")
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value)
    raise invalid(f"不是 number: {type(value).__name__}")


def as_kind(kind: Kind | str) -> Kind:
    """把 ``Kind`` 或字符串规范成 ``Kind``；未知类型抛 INVALID。"""
    if isinstance(kind, Kind):
        return kind
    try:
        return Kind(kind)
    except (TypeError, ValueError):
        raise invalid(f"未知值类型: {kind!r}") from None


def _check_cell(cell: Any, where: str) -> None:
    try:
        kind = kind_of(cell)
    except MixAIError as exc:
        raise invalid(f"{where}: {exc.message}") from None
    if kind is Kind.TABLE:
        _check_table(cell)
    elif kind is Kind.GRAPH:
        _check_graph(cell)


def _check_attrs(attrs: Any, where: str) -> None:
    if not isinstance(attrs, Mapping):
        raise invalid(f"{where} 必须是 dict")
    for name, cell in attrs.items():
        if not isinstance(name, str):
            raise invalid(f"{where} 的属性名必须是 str")
        _check_cell(cell, f"{where}.{name}")


def _check_table(data: Any) -> None:
    """table 必须是 ``list[dict[str, 值]]``；单元格递归校验。"""
    if not isinstance(data, list):
        raise invalid(f"table 必须是 list[dict]，实际 {type(data).__name__}")
    for index, row in enumerate(data):
        if not isinstance(row, Mapping):
            raise invalid(f"table 第 {index} 行不是 dict")
        for column, cell in row.items():
            if not isinstance(column, str):
                raise invalid(f"table 第 {index} 行的列名必须是 str")
            _check_cell(cell, f"table 第 {index} 行 {column!r} 列")


def _check_graph(data: Any) -> None:
    """graph 必须是 ``{nodes: {id: attrs}, edges: [(u, v, attrs)]}``。

    节点 id 必须是非空 str（JSON 对象键），边端点必须指向已声明节点。
    """
    if not isinstance(data, Mapping):
        raise invalid(f"graph 必须是 dict，实际 {type(data).__name__}")
    extra = set(data) - {"nodes", "edges"}
    if extra:
        raise invalid(f"graph 含未知键: {sorted(extra)}")
    nodes = data.get("nodes")
    edges = data.get("edges")
    if not isinstance(nodes, Mapping):
        raise invalid("graph.nodes 必须是 dict")
    if not isinstance(edges, list):
        raise invalid("graph.edges 必须是 list")
    for node_id, attrs in nodes.items():
        if not isinstance(node_id, str) or not node_id:
            raise invalid("graph 节点 id 必须是非空 str")
        _check_attrs(attrs, f"graph 节点 {node_id!r}")
    for index, edge in enumerate(edges):
        if not isinstance(edge, (tuple, list)) or len(edge) != 3:
            raise invalid(f"graph.edges[{index}] 必须是 (u, v, attrs) 三元组")
        u, v, attrs = edge
        if not isinstance(u, str) or not isinstance(v, str):
            raise invalid(f"graph.edges[{index}] 端点必须是 str")
        if u not in nodes:
            raise invalid(f"graph.edges[{index}] 端点不存在: {u!r}")
        if v not in nodes:
            raise invalid(f"graph.edges[{index}] 端点不存在: {v!r}")
        _check_attrs(attrs, f"graph.edges[{index}].attrs")


def _validate_value(value: Value) -> None:
    """校验 ``Value`` 自洽：kind 合法、data 与 kind 匹配（容器递归校验）。"""
    kind = value.kind
    if not isinstance(kind, Kind):
        raise invalid(f"Value.kind 非法: {kind!r}")
    data = value.data
    if kind is Kind.NULL:
        if data is not None:
            raise invalid("null 值的 data 必须是 None")
    elif kind is Kind.NUMBER:
        if not _is_number(data):
            raise invalid(f"number 值非法: {type(data).__name__}")
    elif kind is Kind.BOOL:
        if not isinstance(data, (bool, np.bool_)):
            raise invalid(f"bool 值非法: {type(data).__name__}")
    elif kind is Kind.TEXT:
        if not isinstance(data, str):
            raise invalid(f"text 值非法: {type(data).__name__}")
    elif kind is Kind.NDARRAY:
        if not isinstance(data, (np.ndarray, Handle)):
            raise invalid(f"ndarray 值非法: {type(data).__name__}")
    elif kind is Kind.TABLE:
        _check_table(data)
    elif kind is Kind.GRAPH:
        _check_graph(data)
    else:  # pragma: no cover - 枚举已穷尽
        raise invalid(f"未知 Kind: {kind!r}")


def kind_of(value: Any) -> Kind:
    """判定 Python 原生值 / ``Value`` 的契约类型；无法识别时抛 INVALID。"""
    if isinstance(value, Value):
        _validate_value(value)
        return value.kind
    if value is None:
        return Kind.NULL
    if isinstance(value, (bool, np.bool_)):
        return Kind.BOOL
    if _is_number(value):
        return Kind.NUMBER
    if isinstance(value, str):
        return Kind.TEXT
    if isinstance(value, (np.ndarray, Handle)):
        return Kind.NDARRAY
    if isinstance(value, Mapping) and "nodes" in value and "edges" in value:
        return Kind.GRAPH
    if isinstance(value, list) and all(isinstance(row, Mapping) for row in value):
        return Kind.TABLE
    raise invalid(f"无法识别的值类型: {type(value).__name__}")


# ---------------------------------------------------------------- 装箱 / 拆箱

def box(value: Any) -> Value:
    """Python 原生值 → ``Value``；已是 ``Value`` 则校验后原样返回。"""
    if isinstance(value, Value):
        _validate_value(value)
        return value
    kind = kind_of(value)
    if kind is Kind.NUMBER:
        return Value(kind, _py_number(value))
    if kind is Kind.BOOL:
        return Value(kind, bool(value))
    if kind is Kind.NULL:
        return Value(kind, None)
    if kind is Kind.TABLE:
        _check_table(value)
    elif kind is Kind.GRAPH:
        _check_graph(value)
    return Value(kind, value)


def unbox(value: Any) -> Any:
    """``Value`` → Python 原生值；原生值原样返回（不做隐式转换）。"""
    if isinstance(value, Value):
        _validate_value(value)
        return value.data
    return value


def check_kind(value: Any, expected: Kind | str) -> Value:
    """校验 ``value`` 的契约类型是否为 ``expected``，返回装箱后的 ``Value``。

    不匹配即抛 INVALID（number/text 不可互转、bool/number 不互转都在这里挡住）。
    """
    kind = as_kind(expected)
    boxed = box(value)
    if boxed.kind is not kind:
        raise invalid(f"类型不匹配：期望 {kind.value}，实际 {boxed.kind.value}")
    return boxed


def as_number(value: Any) -> int | float:
    return check_kind(value, Kind.NUMBER).data


def as_bool(value: Any) -> bool:
    return check_kind(value, Kind.BOOL).data


def as_text(value: Any) -> str:
    return check_kind(value, Kind.TEXT).data


def as_array(value: Any) -> np.ndarray:
    """取 ndarray 实体；Handle 不能直接在 pure 算子内参与计算，抛 INVALID。"""
    data = check_kind(value, Kind.NDARRAY).data
    if isinstance(data, Handle):
        raise invalid(f"Handle 不能直接参与 pure 计算，需先解析为 ndarray: {data.ref}")
    return data


def as_table(value: Any) -> list[dict[str, Any]]:
    return check_kind(value, Kind.TABLE).data


def as_graph(value: Any) -> dict[str, Any]:
    return check_kind(value, Kind.GRAPH).data


def is_null(value: Any) -> bool:
    """是否为 null（``None`` 或 ``Value(Kind.NULL)``）。"""
    if isinstance(value, Value):
        _validate_value(value)
        return value.kind is Kind.NULL
    return value is None


# ---------------------------------------------------------------- null 三态

def prepare_null_inputs(
    inputs: Mapping[str, Any],
    policy: NullPolicy | str = NullPolicy.PROPAGATE,
    *,
    default: Any = None,
    op_id: str = "",
) -> tuple[bool, dict[str, Any]]:
    """null 三态策略的**唯一实现**，供注册表在调用算子前统一使用。

    返回 ``(all_null, prepared)``：

    - ``propagate`` 且任一输入为 null → ``(True, {})``，调用方应把所有输出置 null；
    - ``error`` 且任一输入为 null → 抛 INVALID；
    - ``default`` 且任一输入为 null → ``(False, prepared)``，null 输入就地替换为
      ``default``（MUST 非 null）；无 null 时原样返回浅拷贝。

    注意：只处理顶层输入；table/graph **内部**的 null 由各算子按自己的语义处理。
    """
    try:
        null_policy = policy if isinstance(policy, NullPolicy) else NullPolicy(policy)
    except (TypeError, ValueError):
        raise invalid(f"未知 null_policy: {policy!r}") from None

    null_keys = [name for name, value in inputs.items() if is_null(value)]
    if not null_keys:
        return False, dict(inputs)

    prefix = f"{op_id}: " if op_id else ""
    if null_policy is NullPolicy.PROPAGATE:
        return True, {}
    if null_policy is NullPolicy.ERROR:
        raise invalid(f"{prefix}输入含 null（{sorted(null_keys)}），null_policy=error")
    if default is None:
        raise invalid(
            f"{prefix}输入含 null（{sorted(null_keys)}），"
            "null_policy=default 需要非 null 的 params.default"
        )
    return False, {
        name: (default if is_null(value) else value)
        for name, value in inputs.items()
    }


def null_outputs(outputs: Mapping[str, Kind]) -> dict[str, None]:
    """按输出签名生成全 null 结果（propagate 命中时使用）。"""
    return {name: None for name in outputs}


# ---------------------------------------------------------------- 比较

CMP_OPS = frozenset({"==", "!=", "<", "<=", ">", ">=", "in", "not in"})


def _array_equal(left: Any, right: Any) -> bool:
    if isinstance(left, Handle) or isinstance(right, Handle):
        if not (isinstance(left, Handle) and isinstance(right, Handle)):
            return False
        return (left.ref, left.shape, left.dtype) == (right.ref, right.shape, right.dtype)
    if left.shape != right.shape:
        return False
    return bool(np.array_equal(left, right))


def _attrs_equal(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if set(left) != set(right):
        return False
    return all(_deep_equal(left[name], right[name]) for name in left)


def _table_equal(left: list[Any], right: list[Any]) -> bool:
    if len(left) != len(right):
        return False
    for left_row, right_row in zip(left, right):
        if set(left_row) != set(right_row):
            return False
        if not all(_deep_equal(left_row[name], right_row[name]) for name in left_row):
            return False
    return True


def _graph_equal(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if set(left["nodes"]) != set(right["nodes"]):
        return False
    for node_id in left["nodes"]:
        if not _attrs_equal(left["nodes"][node_id], right["nodes"][node_id]):
            return False
    if len(left["edges"]) != len(right["edges"]):
        return False
    for left_edge, right_edge in zip(left["edges"], right["edges"]):
        if left_edge[0] != right_edge[0] or left_edge[1] != right_edge[1]:
            return False
        if not _attrs_equal(left_edge[2], right_edge[2]):
            return False
    return True


def _deep_equal(left: Any, right: Any) -> bool:
    """结构相等（用于 ndarray / table / graph 的 ``==``）。"""
    left = unbox(left)
    right = unbox(right)
    if is_null(left) or is_null(right):
        return is_null(left) and is_null(right)
    try:
        left_kind = kind_of(left)
        right_kind = kind_of(right)
    except MixAIError:
        return False
    if left_kind is not right_kind:
        return False
    if left_kind is Kind.NUMBER:
        return bool(left == right)
    if left_kind is Kind.BOOL:
        return bool(left) == bool(right)
    if left_kind is Kind.TEXT:
        return bool(left == right)
    if left_kind is Kind.NDARRAY:
        return _array_equal(left, right)
    if left_kind is Kind.TABLE:
        return _table_equal(left, right)
    if left_kind is Kind.GRAPH:
        return _graph_equal(left, right)
    return False  # pragma: no cover - 枚举已穷尽


def compare(
    left: Any,
    right: Any,
    op: str = "==",
    *,
    null_policy: NullPolicy | str = NullPolicy.PROPAGATE,
    default: Any = None,
) -> bool | None:
    """精确比较，语义与 IR 的 ``Cmp`` 一致。

    - ``number`` 与 ``text`` 不可比 → INVALID；``bool`` 与 ``number`` 不互转 → INVALID；
    - ``bool`` 只支持 ``==`` / ``!=``；``ndarray`` / ``table`` / ``graph`` 只支持
      ``==`` / ``!=``（结构相等）；
    - ``in`` / ``not in`` 仅支持 text 包含判断；
    - null 按 ``null_policy`` 处理：``propagate`` 返回 ``None``（未知），``error``
      抛 INVALID，``default`` 用 ``default`` 替换 null 后继续比较。

    返回 ``bool | None``；``None`` 表示"未知"，调用方（解释器）应视为假或显式处理。
    """
    if op not in CMP_OPS:
        raise invalid(f"未知比较符: {op!r}")
    try:
        policy = null_policy if isinstance(null_policy, NullPolicy) else NullPolicy(null_policy)
    except (TypeError, ValueError):
        raise invalid(f"未知 null_policy: {null_policy!r}") from None

    left_value = box(left)
    right_value = box(right)

    if left_value.kind is Kind.NULL or right_value.kind is Kind.NULL:
        if policy is NullPolicy.PROPAGATE:
            return None
        if policy is NullPolicy.ERROR:
            raise invalid("比较遇到 null，null_policy=error")
        if default is None:
            raise invalid("null_policy=default 需要非 null 的 default")
        if left_value.kind is Kind.NULL:
            left_value = box(default)
        if right_value.kind is Kind.NULL:
            right_value = box(default)

    a, b = left_value, right_value
    if a.kind is not b.kind:
        raise invalid(f"{a.kind.value} 与 {b.kind.value} 不可比较")

    if a.kind is Kind.NUMBER:
        if op == "==":
            return bool(a.data == b.data)
        if op == "!=":
            return bool(a.data != b.data)
        if op == "<":
            return bool(a.data < b.data)
        if op == "<=":
            return bool(a.data <= b.data)
        if op == ">":
            return bool(a.data > b.data)
        if op == ">=":
            return bool(a.data >= b.data)
        raise invalid("number 不支持 in / not in")

    if a.kind is Kind.BOOL:
        if op == "==":
            return bool(a.data) == bool(b.data)
        if op == "!=":
            return bool(a.data) != bool(b.data)
        raise invalid("bool 只支持 == 与 !=")

    if a.kind is Kind.TEXT:
        if op == "==":
            return bool(a.data == b.data)
        if op == "!=":
            return bool(a.data != b.data)
        if op == "<":
            return bool(a.data < b.data)
        if op == "<=":
            return bool(a.data <= b.data)
        if op == ">":
            return bool(a.data > b.data)
        if op == ">=":
            return bool(a.data >= b.data)
        if op == "in":
            return bool(a.data in b.data)
        return bool(a.data not in b.data)

    if a.kind in (Kind.NDARRAY, Kind.TABLE, Kind.GRAPH):
        if op == "==":
            return _deep_equal(a.data, b.data)
        if op == "!=":
            return not _deep_equal(a.data, b.data)
        raise invalid(f"{a.kind.value} 只支持 == 与 !=")

    raise invalid(f"不可比较的类型: {a.kind.value}")  # pragma: no cover


def equals(
    left: Any,
    right: Any,
    *,
    null_policy: NullPolicy | str = NullPolicy.PROPAGATE,
    default: Any = None,
) -> bool | None:
    """``compare(op="==")`` 的便捷包装。"""
    return compare(left, right, "==", null_policy=null_policy, default=default)


# ---------------------------------------------------------------- JSON 安全化

def handle_for(array: np.ndarray) -> Handle:
    """ndarray → ``Handle``（内容哈希做 ref，可重放；object dtype 拒绝）。"""
    if not isinstance(array, np.ndarray):
        raise invalid(f"handle_for 需要 ndarray，实际 {type(array).__name__}")
    if array.dtype.hasobject:
        raise invalid("object dtype 的 ndarray 不能转 Handle")
    digest = hashlib.sha256()
    digest.update(str(array.dtype).encode("utf-8"))
    digest.update(repr(tuple(array.shape)).encode("utf-8"))
    digest.update(np.ascontiguousarray(array).tobytes())
    return Handle(
        ref="nd:" + digest.hexdigest()[:24],
        shape=tuple(array.shape),
        dtype=str(array.dtype),
    )


def to_json_safe(value: Any) -> Any:
    """转成可进 JSON 的结构：ndarray → Handle；``Value`` → 其 data。

    - ``table`` 逐格递归，``graph`` 逐属性递归；返回新对象，不改原值；
    - numpy 标量归一为 Python 标量；
    - ``Handle`` 原样保留（再用 :func:`json_default` 交给 ``json.dumps``）。
    """
    if isinstance(value, Value):
        _validate_value(value)
        value = value.data
    kind = kind_of(value)
    if kind is Kind.NULL:
        return None
    if kind is Kind.NUMBER:
        return _py_number(value)
    if kind is Kind.BOOL:
        return bool(value)
    if kind is Kind.TEXT:
        return value
    if kind is Kind.NDARRAY:
        if isinstance(value, Handle):
            return value
        return handle_for(value)
    if kind is Kind.TABLE:
        return [
            {column: to_json_safe(cell) for column, cell in row.items()}
            for row in value
        ]
    if kind is Kind.GRAPH:
        _check_graph(value)
        return {
            "nodes": {
                node_id: {
                    name: to_json_safe(attr)
                    for name, attr in attrs.items()
                }
                for node_id, attrs in value["nodes"].items()
            },
            "edges": [
                [
                    edge[0],
                    edge[1],
                    {name: to_json_safe(attr) for name, attr in edge[2].items()},
                ]
                for edge in value["edges"]
            ],
        }
    raise invalid(f"无法 JSON 安全化: {kind.value}")  # pragma: no cover


def json_default(obj: Any) -> Any:
    """``json.dumps(..., default=json_default)`` 用：Handle → 纯 dict。"""
    if isinstance(obj, Handle):
        return {
            "$handle": obj.ref,
            "shape": list(obj.shape) if obj.shape is not None else None,
            "dtype": obj.dtype,
        }
    if isinstance(obj, np.ndarray):
        return json_default(handle_for(obj))
    if isinstance(obj, np.generic):
        return obj.item()
    raise TypeError(f"不可序列化的类型: {type(obj).__name__}")


def to_json_text(value: Any) -> str:
    """``to_json_safe`` + ``json.dumps`` 一步到位（Handle 落成 ``$handle`` 对象）。"""
    return json.dumps(to_json_safe(value), ensure_ascii=False, default=json_default)
