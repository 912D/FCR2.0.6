"""table.* —— 表格算子（输入 Table 只读，输出总是新对象）。"""
from __future__ import annotations

from typing import Any

import numpy as np

from ...contracts import Kind, NullPolicy, OpSpec
from ...values import CMP_OPS, as_number, as_table, compare, invalid, kind_of
from ..registry import register
from ._util import opt_num_param, param, str_list_param, str_map_param, str_param

_PROPAGATE = NullPolicy.PROPAGATE
_IMPL = "mixai.ops.pure.table_ops"
_AGGREGATORS = frozenset({"count", "sum", "mean", "std", "min", "max", "first"})
_SCALAR_KINDS = (Kind.NUMBER, Kind.BOOL, Kind.TEXT)


def _spec(name: str, params: dict[str, Any]) -> OpSpec:
    return OpSpec(
        id=f"table.{name}",
        kind="pure",
        inputs={"table": Kind.TABLE},
        outputs={"table": Kind.TABLE},
        params=params,
        version="1.0.0",
        hash="",
        impl=f"{_IMPL}:{name}",
    )


def _known_columns(rows: list[dict[str, Any]]) -> set[str]:
    known: set[str] = set()
    for row in rows:
        known.update(row.keys())
    return known


def _require_columns(rows: list[dict[str, Any]], columns: list[str]) -> None:
    missing = [name for name in columns if name not in _known_columns(rows)]
    if missing:
        raise invalid(f"列不存在: {missing}")


def select(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    rows = as_table(inputs["table"])
    columns = str_list_param(params, "columns", [])
    if columns:
        _require_columns(rows, columns)
        projected = [{name: row.get(name) for name in columns} for row in rows]
    else:
        projected = [dict(row) for row in rows]
    return {"table": projected}


def where(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    rows = as_table(inputs["table"])
    column = str_param(params, "column")
    op = str_param(params, "op", "==")
    value = param(params, "value", None)
    limit = opt_num_param(params, "limit", None)

    if limit is not None:
        if not isinstance(limit, int) or limit < 0:
            raise invalid(f"limit 必须是非负整数，实际 {limit!r}")
    if column not in _known_columns(rows):
        raise invalid(f"列不存在: {column!r}")
    if op not in CMP_OPS and op not in ("is_null", "not_null"):
        raise invalid(f"未知条件算子: {op!r}")

    matched_rows: list[dict[str, Any]] = []
    for row in rows:
        cell = row.get(column)
        if op == "is_null":
            hit = cell is None
        elif op == "not_null":
            hit = cell is not None
        else:
            # null 与任何值比较（含 null==null）在 propagate 下是 null，即不命中。
            hit = compare(cell, value, op, null_policy=NullPolicy.PROPAGATE) is True
        if hit:
            matched_rows.append(dict(row))
            if limit is not None and len(matched_rows) >= limit:
                break
    return {"table": matched_rows}


def _group_key(value: Any, column: str) -> tuple[str, Any]:
    kind = kind_of(value)
    if kind is Kind.NULL:
        return (Kind.NULL.value, None)
    if kind not in _SCALAR_KINDS:
        raise invalid(f"分组列 {column!r} 的值必须是 number/bool/text/null，实际 {kind.value}")
    return (kind.value, value)


def _aggregate(name: str, values: list[Any]) -> Any:
    present = [value for value in values if kind_of(value) is not Kind.NULL]
    if name == "count":
        return len(present)
    if not present:
        return None
    if name == "first":
        return present[0]
    if name in ("min", "max"):
        kind = kind_of(present[0])
        if kind not in (Kind.NUMBER, Kind.TEXT):
            raise invalid(f"{name} 只支持 number/text 列")
        if any(kind_of(value) is not kind for value in present):
            raise invalid(f"{name} 要求列内类型一致")
        result = present[0]
        op = "<" if name == "min" else ">"
        for value in present[1:]:
            if compare(value, result, op) is True:
                result = value
        return result

    numbers: list[float] = []
    for value in present:
        if kind_of(value) is not Kind.NUMBER:
            raise invalid(f"{name} 只支持 number 列")
        numbers.append(float(as_number(value)))
    array = np.asarray(numbers, dtype=np.float64)
    if name == "sum":
        return float(array.sum())
    if name == "mean":
        return float(array.mean())
    # std：样本标准差（ddof=1），单样本无定义返回 null
    if array.size < 2:
        return None
    return float(array.std(ddof=1))


def groupby(inputs: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    rows = as_table(inputs["table"])
    by = str_list_param(params, "by", [], allow_empty=False)
    aggs = str_map_param(params, "aggs", {})

    if len(set(by)) != len(by):
        raise invalid(f"by 列重复: {by}")
    for out_col, fn in aggs.items():
        if fn not in _AGGREGATORS:
            raise invalid(f"未知聚合函数: {fn!r}（支持 {sorted(_AGGREGATORS)}）")
        if out_col in by:
            raise invalid(f"聚合输出列名与分组列冲突: {out_col!r}")
    if rows:
        _require_columns(rows, by)

    groups: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    for row in rows:
        key = tuple(_group_key(row.get(column), column) for column in by)
        groups.setdefault(key, []).append(row)

    output: list[dict[str, Any]] = []
    for members in groups.values():
        record: dict[str, Any] = {}
        for column in by:
            record[column] = members[0].get(column)
        if not aggs:
            record["count"] = len(members)
        else:
            for out_col, fn in aggs.items():
                values = [member.get(out_col) for member in members]
                record[out_col] = _aggregate(fn, values)
        output.append(record)
    return {"table": output}


_SPECS = [
    _spec("select", {"columns": []}),
    _spec("where", {"column": "", "op": "==", "value": None, "limit": None}),
    _spec("groupby", {"by": [], "aggs": {}}),
]

for _spec_item in _SPECS:
    register(_spec_item, globals()[_spec_item.id.split(".", 1)[1]], null_policy=_PROPAGATE)

SPECS = _SPECS
