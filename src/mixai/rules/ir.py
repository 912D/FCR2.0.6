"""规则 IR 与 JSON 的双向序列化（A1）。

契约来源
--------
``mixai.contracts`` 里的节点定义 + ``docs/契约规范-v1.0.md`` §3。本模块只做
"节点 ↔ 纯 JSON 字典"的搬运，不承担任何求值语义（求值在 ``interp.py``，
作者层语法在 ``compile.py``）。

两层 JSON 的区别
----------------
* **作者层 JSON**：人写的、8 种操作的糖（``compile.py`` 的输入）。
* **IR JSON**：本模块产出/吃进的结构，一个节点一个 ``"type"``，与
  contracts 的 dataclass 一一对应。pack 落盘的 ``rules/*.json`` 用的是
  **作者层 JSON**（A4 装载时调 ``compile.compile_rules``）。

IR JSON 形态
------------
条件/值节点（8 个契约节点 + 1 个补充节点 ``CallOp``）::

    {"type": "Const",  "value": {"kind": "number", "data": 1000}}
    {"type": "Field",  "name": "amount"}
    {"type": "Cmp",    "op": ">=", "left": {...}, "right": {...}}
    {"type": "Arith",  "op": "*", "args": [{...}, {...}]}
    {"type": "And",    "args": [{...}, ...]}
    {"type": "Or",     "args": [{...}, ...]}
    {"type": "Not",    "arg": {...}}
    {"type": "Exists", "field": "region"}
    {"type": "CallOp", "op_id": "math.abs", "inputs": {"x": {...}}, "params": {}}

动作节点（5 个）::

    {"type": "Set",     "field": "discount", "value": {...}}
    {"type": "Call",    "op_id": "math.mul", "inputs": {...}, "output": "net_amount", "params": {}}
    {"type": "Infer",   "capability": "classify", "persona": "demo_judge", "inputs": {...}, "output": "risk_label", "params": {}}
    {"type": "If",      "cond": {...}, "then": [...], "otherwise": [...]}
    {"type": "Foreach", "table": "orders", "item": "row", "do": [...], "limit": 100}

规则::

    {"id": "r01", "priority": 10, "when": {...}, "do": [...],
     "description": "...", "gate": null, "group": "default"}

关于 ``CallOp``
--------------
契约规范 §3 写了"值节点 ``CallOp``（条件里调用纯算子，只允许 kind=pure）"，
但 ``contracts.py`` 里没有这个类。为了不出现"第二套节点"，这里只在
``contracts.Node`` 之上补一个最小 dataclass（字段与 ``Call`` 对齐），并在
汇报里作为契约缺口提交给 lead。若 lead 后续把它加进 ``contracts.py``，
把本文件的定义删掉、改 import 即可，JSON 形态不变。

值的 JSON 形态
--------------
``{"kind": "number"|"bool"|"text"|"ndarray"|"table"|"graph"|"null", "data": <json>}``。
``kind`` 可省略（按 data 猜）。大对象按契约只允许 ``Handle``：编码为
``{"__type__": "Handle", "ref": ..., "shape": [...], "dtype": ...}``；``nan/inf``
编码为 ``{"__type__": "float", "value": "nan"|"inf"|"-inf"}``，保证
``json.dumps(allow_nan=False)`` 一定成功。``tuple/set`` 会被降级成 list
（JSON 没有这两种类型），这一点在 ``from_jsonable`` 里不可逆。
"""
from __future__ import annotations

import base64
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from ..contracts import (
    Action,
    And,
    Arith,
    Call,
    Cmp,
    Const,
    Exists,
    Field,
    Foreach,
    Handle,
    If,
    Infer,
    Kind,
    Node,
    Not,
    Or,
    Rule,
    Set,
    Value,
)

__all__ = [
    "CMP_OPS",
    "ARITH_OPS",
    "IrError",
    "CallOp",
    "value_to_json",
    "value_from_json",
    "to_jsonable",
    "from_jsonable",
    "node_to_json",
    "node_from_json",
    "action_to_json",
    "action_from_json",
    "rule_to_json",
    "rule_from_json",
    "rules_to_json",
    "rules_from_json",
    "load_rules",
    "dump_rules",
    "rule_read_fields",
    "rule_write_fields",
]

CMP_OPS: frozenset[str] = frozenset({"==", "!=", "<", "<=", ">", ">=", "in", "not in"})
ARITH_OPS: frozenset[str] = frozenset({"+", "-", "*", "/", "//", "%", "**"})

_TYPED = "__type__"


class IrError(ValueError):
    """IR JSON 结构不合法（缺字段、未知 type、未知算子符号……）。"""


@dataclass(frozen=True)
class CallOp(Node):
    """条件/值位置调用纯算子（契约规范 §3 的 CallOp，contracts.py 未定义）。"""

    op_id: str
    inputs: Mapping[str, Node] = field(default_factory=dict)
    params: Mapping[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------ 小工具

def _expect(cond: bool, msg: str) -> None:
    if not cond:
        raise IrError(msg)


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


# ------------------------------------------------------------------ 值的 JSON

def to_jsonable(obj: Any) -> Any:
    """把任意运行期值压成"一定能 json.dumps"的结构。

    规则：Value → {kind,data}；Handle → 带 __type__ 的引用；Mapping/序列保持
    形状；float 的 nan/inf、bytes 走 __type__ 包装；numpy 数组若带 ``tolist``
    则降级成 list（本项目不 import numpy，靠鸭子类型）。
    """
    if isinstance(obj, Value):
        return {"kind": obj.kind.value, "data": to_jsonable(obj.data)}
    if isinstance(obj, Handle):
        return {
            _TYPED: "Handle",
            "ref": obj.ref,
            "shape": list(obj.shape) if obj.shape is not None else None,
            "dtype": obj.dtype,
        }
    if isinstance(obj, Mapping):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, bool) or obj is None or isinstance(obj, str) or isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        if math.isfinite(obj):
            return obj
        return {_TYPED: "float", "value": "nan" if math.isnan(obj) else ("inf" if obj > 0 else "-inf")}
    if isinstance(obj, (bytes, bytearray)):
        return {_TYPED: "bytes", "base64": base64.b64encode(bytes(obj)).decode("ascii")}
    tolist = getattr(obj, "tolist", None)
    if callable(tolist):  # numpy.ndarray 等
        return {_TYPED: "ndarray", "data": to_jsonable(tolist())}
    raise IrError(f"值 {type(obj).__name__} 无法序列化为 JSON；大对象请用 contracts.Handle")


def from_jsonable(obj: Any) -> Any:
    """``to_jsonable`` 的逆操作（tuple/set → list 不可逆）。"""
    if isinstance(obj, list):
        return [from_jsonable(v) for v in obj]
    if isinstance(obj, Mapping):
        tag = obj.get(_TYPED)
        if tag == "Handle":
            shape = obj.get("shape")
            return Handle(
                ref=str(obj["ref"]),
                shape=tuple(shape) if shape is not None else None,
                dtype=obj.get("dtype"),
            )
        if tag == "float":
            raw = obj.get("value")
            return {"nan": math.nan, "inf": math.inf, "-inf": -math.inf}[raw]
        if tag == "bytes":
            return base64.b64decode(str(obj["base64"]))
        if tag == "ndarray":
            return from_jsonable(obj.get("data"))
        return {str(k): from_jsonable(v) for k, v in obj.items()}
    return obj


def value_to_json(value: Value) -> dict[str, Any]:
    _expect(isinstance(value, Value), f"value_to_json 需要 Value，得到 {type(value).__name__}")
    return {"kind": value.kind.value, "data": to_jsonable(value.data)}


def value_from_json(obj: Any) -> Value:
    if isinstance(obj, Value):
        return obj
    _expect(isinstance(obj, Mapping), "Const.value 必须是 {kind, data} 映射")
    data = from_jsonable(obj.get("data"))
    if "kind" in obj and obj["kind"] is not None:
        try:
            kind = Kind(obj["kind"])
        except ValueError as exc:
            raise IrError(f"未知值类型 {obj['kind']!r}，允许 {[k.value for k in Kind]}") from exc
    else:
        kind = guess_kind(data)
    return Value(kind, data)


def guess_kind(data: Any) -> Kind:
    """按 data 猜 Kind（只用于宽容读入，不用于运行期判型）。"""
    if data is None:
        return Kind.NULL
    if isinstance(data, bool):
        return Kind.BOOL
    if isinstance(data, (int, float)):
        return Kind.NUMBER
    if isinstance(data, str):
        return Kind.TEXT
    if isinstance(data, Handle) or isinstance(data, Mapping) and data.get(_TYPED) == "ndarray":
        return Kind.NDARRAY
    if isinstance(data, list):
        return Kind.TABLE
    if isinstance(data, Mapping):
        return Kind.GRAPH
    raise IrError(f"无法从 {type(data).__name__} 推断值类型，请显式写 kind")


# ------------------------------------------------------------------ 节点 → JSON

def node_to_json(node: Node) -> dict[str, Any]:
    """条件/值节点 → IR JSON。传错类型会抛 IrError（避免把 Action 混进 when）。"""
    if isinstance(node, Const):
        return {"type": "Const", "value": value_to_json(node.value)}
    if isinstance(node, Field):
        return {"type": "Field", "name": node.name}
    if isinstance(node, Cmp):
        _expect(node.op in CMP_OPS, f"未知比较运算 {node.op!r}，允许 {sorted(CMP_OPS)}")
        return {
            "type": "Cmp",
            "op": node.op,
            "left": node_to_json(node.left),
            "right": node_to_json(node.right),
        }
    if isinstance(node, Arith):
        _expect(node.op in ARITH_OPS, f"未知算术运算 {node.op!r}，允许 {sorted(ARITH_OPS)}")
        return {"type": "Arith", "op": node.op, "args": [node_to_json(a) for a in node.args]}
    if isinstance(node, And):
        return {"type": "And", "args": [node_to_json(a) for a in node.args]}
    if isinstance(node, Or):
        return {"type": "Or", "args": [node_to_json(a) for a in node.args]}
    if isinstance(node, Not):
        return {"type": "Not", "arg": node_to_json(node.arg)}
    if isinstance(node, Exists):
        return {"type": "Exists", "field": node.field}
    if isinstance(node, CallOp):
        return {
            "type": "CallOp",
            "op_id": node.op_id,
            "inputs": {k: node_to_json(v) for k, v in node.inputs.items()},
            "params": to_jsonable(dict(node.params)),
        }
    raise IrError(f"不是条件/值节点：{type(node).__name__}")


# ------------------------------------------------------------------ 动作 → JSON

def action_to_json(action: Action) -> dict[str, Any]:
    if isinstance(action, Set):
        return {"type": "Set", "field": action.field, "value": node_to_json(action.value)}
    if isinstance(action, Call):
        return {
            "type": "Call",
            "op_id": action.op_id,
            "inputs": {k: node_to_json(v) for k, v in action.inputs.items()},
            "output": action.output,
            "params": to_jsonable(dict(action.params)),
        }
    if isinstance(action, Infer):
        return {
            "type": "Infer",
            "capability": action.capability,
            "persona": action.persona,
            "inputs": {k: node_to_json(v) for k, v in action.inputs.items()},
            "output": action.output,
            "params": to_jsonable(dict(action.params)),
        }
    if isinstance(action, If):
        return {
            "type": "If",
            "cond": node_to_json(action.cond),
            "then": [action_to_json(a) for a in action.then],
            "otherwise": [action_to_json(a) for a in action.otherwise],
        }
    if isinstance(action, Foreach):
        return {
            "type": "Foreach",
            "table": action.table,
            "item": action.item,
            "do": [action_to_json(a) for a in action.do],
            "limit": action.limit,
        }
    raise IrError(f"不是动作节点：{type(action).__name__}")


# ------------------------------------------------------------------ JSON → 节点

def node_from_json(obj: Any) -> Node:
    """IR JSON → 条件/值节点。已是 Node 的原样返回（幂等）。"""
    if isinstance(obj, Node):
        return obj
    _expect(isinstance(obj, Mapping), f"节点必须是对象，得到 {type(obj).__name__}")
    kind = obj.get("type")
    _expect(isinstance(kind, str) and kind != "", "节点缺少 type 字段")
    if kind == "Const":
        return Const(value_from_json(obj["value"]))
    if kind == "Field":
        name = obj.get("name")
        _expect(isinstance(name, str) and name != "", "Field.name 必须是非空字符串")
        return Field(name)
    if kind == "Cmp":
        op = obj.get("op")
        _expect(op in CMP_OPS, f"Cmp.op 非法：{op!r}")
        return Cmp(op, node_from_json(obj["left"]), node_from_json(obj["right"]))
    if kind == "Arith":
        op = obj.get("op")
        _expect(op in ARITH_OPS, f"Arith.op 非法：{op!r}")
        args = obj.get("args")
        _expect(isinstance(args, Sequence) and not isinstance(args, str) and len(args) >= 1,
                "Arith.args 必须是非空数组")
        return Arith(op, tuple(node_from_json(a) for a in args))
    if kind in ("And", "Or"):
        args = obj.get("args")
        _expect(isinstance(args, Sequence) and not isinstance(args, str), f"{kind}.args 必须是数组")
        nodes = tuple(node_from_json(a) for a in args)
        return And(nodes) if kind == "And" else Or(nodes)
    if kind == "Not":
        return Not(node_from_json(obj["arg"]))
    if kind == "Exists":
        name = obj.get("field")
        _expect(isinstance(name, str) and name != "", "Exists.field 必须是非空字符串")
        return Exists(name)
    if kind == "CallOp":
        op_id = obj.get("op_id")
        _expect(isinstance(op_id, str) and op_id != "", "CallOp.op_id 必须是非空字符串")
        inputs = obj.get("inputs") or {}
        _expect(isinstance(inputs, Mapping), "CallOp.inputs 必须是对象")
        return CallOp(
            op_id,
            {str(k): node_from_json(v) for k, v in inputs.items()},
            dict(from_jsonable(obj.get("params") or {})),
        )
    raise IrError(f"未知节点 type：{kind!r}")


def action_from_json(obj: Any) -> Action:
    """IR JSON → 动作节点。已是 Action 的原样返回（幂等）。"""
    if isinstance(obj, Action):
        return obj
    _expect(isinstance(obj, Mapping), f"动作必须是对象，得到 {type(obj).__name__}")
    kind = obj.get("type")
    _expect(isinstance(kind, str) and kind != "", "动作缺少 type 字段")
    if kind == "Set":
        name = obj.get("field")
        _expect(isinstance(name, str) and name != "", "Set.field 必须是非空字符串")
        return Set(name, node_from_json(obj["value"]))
    if kind == "Call":
        op_id = obj.get("op_id")
        _expect(isinstance(op_id, str) and op_id != "", "Call.op_id 必须是非空字符串")
        output = obj.get("output")
        _expect(isinstance(output, str) and output != "", "Call.output 必须是非空字符串")
        inputs = obj.get("inputs") or {}
        _expect(isinstance(inputs, Mapping), "Call.inputs 必须是对象")
        return Call(
            op_id,
            {str(k): node_from_json(v) for k, v in inputs.items()},
            output,
            dict(from_jsonable(obj.get("params") or {})),
        )
    if kind == "Infer":
        capability = obj.get("capability")
        persona = obj.get("persona")
        output = obj.get("output")
        _expect(isinstance(capability, str) and capability != "", "Infer.capability 必须是非空字符串")
        _expect(isinstance(persona, str) and persona != "", "Infer.persona 必须是非空字符串")
        _expect(isinstance(output, str) and output != "", "Infer.output 必须是非空字符串")
        inputs = obj.get("inputs") or {}
        _expect(isinstance(inputs, Mapping), "Infer.inputs 必须是对象")
        return Infer(
            capability,
            persona,
            {str(k): node_from_json(v) for k, v in inputs.items()},
            output,
            dict(from_jsonable(obj.get("params") or {})),
        )
    if kind == "If":
        then = obj.get("then") or []
        otherwise = obj.get("otherwise") or obj.get("else") or []
        _expect(isinstance(then, Sequence) and not isinstance(then, str), "If.then 必须是数组")
        _expect(isinstance(otherwise, Sequence) and not isinstance(otherwise, str),
                "If.otherwise 必须是数组")
        return If(
            node_from_json(obj["cond"]),
            tuple(action_from_json(a) for a in then),
            tuple(action_from_json(a) for a in otherwise),
        )
    if kind == "Foreach":
        table = obj.get("table")
        item = obj.get("item") or "row"
        _expect(isinstance(table, str) and table != "", "Foreach.table 必须是非空字符串")
        _expect(isinstance(item, str) and item != "", "Foreach.item 必须是非空字符串")
        body = obj.get("do") or []
        _expect(isinstance(body, Sequence) and not isinstance(body, str), "Foreach.do 必须是数组")
        limit = obj.get("limit")
        _expect(limit is None or _is_int(limit), "Foreach.limit 必须是整数或 null")
        return Foreach(table, item, tuple(action_from_json(a) for a in body), limit)
    raise IrError(f"未知动作 type：{kind!r}")


# ------------------------------------------------------------------ 规则

def rule_to_json(rule: Rule) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": rule.id,
        "priority": rule.priority,
        "when": node_to_json(rule.when),
        "do": [action_to_json(a) for a in rule.do],
    }
    if rule.description:
        out["description"] = rule.description
    if rule.gate is not None:
        out["gate"] = rule.gate
    if rule.group != "default":
        out["group"] = rule.group
    return out


def rule_from_json(obj: Any) -> Rule:
    if isinstance(obj, Rule):
        return obj
    _expect(isinstance(obj, Mapping), f"规则必须是对象，得到 {type(obj).__name__}")
    rule_id = obj.get("id")
    _expect(isinstance(rule_id, str) and rule_id.strip() != "", "规则 id 必须是非空字符串")
    priority = obj.get("priority", 0)
    _expect(_is_int(priority), "规则 priority 必须是整数")
    _expect("when" in obj, f"规则 {rule_id!r} 缺少 when")
    _expect("do" in obj, f"规则 {rule_id!r} 缺少 do")
    body = obj["do"]
    _expect(isinstance(body, Sequence) and not isinstance(body, str), "规则 do 必须是数组")
    gate = obj.get("gate")
    _expect(gate is None or isinstance(gate, str), "规则 gate 必须是字符串或 null")
    group = obj.get("group", "default")
    _expect(isinstance(group, str), "规则 group 必须是字符串")
    return Rule(
        id=rule_id,
        priority=priority,
        when=node_from_json(obj["when"]),
        do=tuple(action_from_json(a) for a in body),
        description=str(obj.get("description", "")),
        gate=gate,
        group=group,
    )


def rules_to_json(rules: Iterable[Rule]) -> list[dict[str, Any]]:
    return [rule_to_json(r) for r in rules]


def rules_from_json(data: Any) -> tuple[Rule, ...]:
    """吃一个规则数组（也容忍 {"rules": [...]} 和单条规则对象）。"""
    if isinstance(data, Mapping) and "rules" in data:
        data = data["rules"]
    if isinstance(data, Mapping):
        data = [data]
    _expect(isinstance(data, Sequence) and not isinstance(data, str), "规则文件必须是数组")
    rules = tuple(rule_from_json(item) for item in data)
    seen: set[str] = set()
    for rule in rules:
        _expect(rule.id not in seen, f"规则 id 重复：{rule.id!r}")
        seen.add(rule.id)
    return rules


def load_rules(path: str | Path) -> tuple[Rule, ...]:
    """读一个 **IR 层** rules/*.json（作者层请用 ``compile.load_author_rules``）。"""
    raw = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise IrError(f"{path}: JSON 解析失败：{exc}") from exc
    return rules_from_json(data)


def dump_rules(rules: Iterable[Rule], path: str | Path) -> Path:
    """把规则写成 IR JSON 数组（UTF-8、缩进 2、不转义中文）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(rules_to_json(rules), ensure_ascii=False, indent=2, allow_nan=False)
    target.write_text(text + "\n", encoding="utf-8")
    return target


# ------------------------------------------------------------------ 字段分析

def _walk_node(node: Node, out: set[str]) -> None:
    if isinstance(node, Const):
        return
    if isinstance(node, Field):
        out.add(node.name)
        return
    if isinstance(node, Cmp):
        _walk_node(node.left, out)
        _walk_node(node.right, out)
        return
    if isinstance(node, Arith):
        for arg in node.args:
            _walk_node(arg, out)
        return
    if isinstance(node, (And, Or)):
        for arg in node.args:
            _walk_node(arg, out)
        return
    if isinstance(node, Not):
        _walk_node(node.arg, out)
        return
    if isinstance(node, Exists):
        out.add(node.field)
        return
    if isinstance(node, CallOp):
        for arg in node.inputs.values():
            _walk_node(arg, out)
        return
    raise IrError(f"字段分析遇到未知节点：{type(node).__name__}")


def _walk_action(action: Action, reads: set[str], writes: set[str]) -> None:
    if isinstance(action, Set):
        writes.add(action.field)
        _walk_node(action.value, reads)
        return
    if isinstance(action, Call):
        writes.add(action.output)
        for arg in action.inputs.values():
            _walk_node(arg, reads)
        return
    if isinstance(action, Infer):
        writes.add(action.output)
        for arg in action.inputs.values():
            _walk_node(arg, reads)
        return
    if isinstance(action, If):
        _walk_node(action.cond, reads)
        for child in action.then:
            _walk_action(child, reads, writes)
        for child in action.otherwise:
            _walk_action(child, reads, writes)
        return
    if isinstance(action, Foreach):
        # table 是"表名"（state 里的一个值），不属于记录字段，故不计入 reads。
        for child in action.do:
            _walk_action(child, reads, writes)
        return
    raise IrError(f"字段分析遇到未知动作：{type(action).__name__}")


def rule_read_fields(rule: Rule, *, include_actions: bool = False) -> frozenset[str]:
    """规则读到的字段名集合（增量匹配 / 依赖分析的依据）。

    默认严格按 ``Rule.read_fields`` 的 docstring：**只看 when**。传
    ``include_actions=True`` 时把 do 里表达式读到的字段也算进来（``Set`` 的
    目标字段不算"读"，``Call/Infer`` 的 output 也不算）。
    """
    _expect(isinstance(rule, Rule), f"rule_read_fields 需要 Rule，得到 {type(rule).__name__}")
    reads: set[str] = set()
    _walk_node(rule.when, reads)
    if include_actions:
        writes: set[str] = set()
        for action in rule.do:
            _walk_action(action, reads, writes)
    return frozenset(reads)


def rule_write_fields(rule: Rule) -> frozenset[str]:
    """规则会写的字段名集合（含 If/Foreach 的所有分支）。"""
    _expect(isinstance(rule, Rule), f"rule_write_fields 需要 Rule，得到 {type(rule).__name__}")
    reads: set[str] = set()
    writes: set[str] = set()
    for action in rule.do:
        _walk_action(action, reads, writes)
    return frozenset(writes)
