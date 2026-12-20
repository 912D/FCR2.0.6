"""作者层 JSON → 12 节点 IR 的编译器（A1）。

设计原则
--------
作者只写"8 种操作"的糖，编译器负责展开成 ``contracts.py`` 里的节点。糖与 IR
是**一对一或一对多**的确定映射，没有隐式求值，不在编译期访问任何数据。

作者层 JSON 规范（``packs/<name>/rules/*.json`` 用的就是这一层）
================================================================

一个文件是一个**规则数组**（也允许 ``{"rules": [...]}`` 或单条规则）。

规则对象
--------
::

    {
      "id": "r06_vip_discount",        // 必填，非空、文件内唯一
      "priority": 60,                  // 必填，整数，越小越先
      "description": "VIP 满 1000 打 9 折",   // 可选
      "gate": null,                    // 可选，静态引用族名
      "group": "default",              // 可选
      "when": <条件表达式>,             // 必填
      "do":   [<动作>, ...]            // 必填，可为空数组
    }

表达式（条件和值共用一套语法，因为它们都是 ``Node``）
----------------------------------------------------
============================  ==================================================
作者写法                        编译成
============================  ==================================================
``{"const": 3}``               ``Const(Value.num(3))``
``{"const": "hi", "kind": "text"}``  ``Const(Value.text("hi"))``（kind 可省）
``{"field": "amount"}``        ``Field("amount")``；点号支持嵌套：``"row.amount"``
``{"field":"amount","ge":1000}``  ``Cmp(">=", Field, Const)``（糖：eq/ne/lt/le/gt/ge/in/nin）
``{"cmp":">", "left":…, "right":…}``  ``Cmp(">", …)``（通用形式）
``{"arith":"*", "args":[…] }``  ``Arith("*", args)``；一元取负 ``{"arith":"-","args":[x]}``
``{"calc":{"op":"math.abs","inputs":{…}}}``  ``CallOp``（条件里调纯算子）
``{"and":[…] }`` / ``{"or":[…] }`` / ``{"not": expr}``  ``And`` / ``Or`` / ``Not``
``{"exists":"region"}``        ``Exists("region")``（有）
``{"missing":"region"}``       ``Not(Exists("region"))``（无）
============================  ==================================================

两个糖的展开规则（都很重要）：

* ``in`` / ``not in`` 的右侧**字面量数组**（IR 里没有 list 节点，``Const`` 只有
  6 种值类型）会被展开成 ``Or`` / ``And`` 的比较链：:

      {"field": "region", "nin": ["north", "east"]}
      → And(Cmp("!=", Field("region"), Const("north")),
            Cmp("!=", Field("region"), Const("east")))

  空数组：``in []`` → ``Const(false)``，``not in []`` → ``Const(true)``。
  如果右侧是表达式（如 ``{"field":"allowed"}``），原样编译成 ``Cmp("in", …)``，
  由解释器在运行期做成员判断。
* ``True`` / ``False`` / 数字 / ``None`` 可以直接写在比较右侧或整体作为
  常量节点。

动作
----
==============================  ================================================
作者写法                          编译成
==============================  ================================================
``{"set":"discount", "value": expr}``  ``Set``（赋值）
``{"if": cond, "then":[…], "else":[…]}``  ``If``（如果…就…否则；else 可省）
``{"grade":"tier", "levels":[…], "default": expr}``  ``If`` 链（分等级）
``{"foreach":"orders", "as":"row", "limit":100, "do":[…]}``  ``Foreach``（遍历数据库）
``{"call":{…}}``                ``Call``（调组2 算子，可 pure/weighted）
``{"infer":{…}}``               ``Infer``（调组1 能力/子体）
==============================  ================================================

分等级 ``grade``
----------------
::

    {"grade": "tier",
     "levels": [
       {"when": {"field": "amount", "ge": 5000}, "value": {"const": "gold"}},
       {"when": {"field": "amount", "ge": 1000}, "value": {"const": "silver"}}
     ],
     "default": {"const": "bronze"}}

按 levels 的书写顺序，编译成"从后往前套"的 If 链（第一条命中即赋值，与书写
顺序一致）::

    If(amount>=5000, [Set(tier,"gold")],
       [If(amount>=1000, [Set(tier,"silver")],
           [Set(tier,"bronze")])])

``default`` 省略则该链最内层是空 otherwise（什么都不写）。

遍历 ``foreach``
----------------
::

    {"foreach": "orders", "as": "row", "limit": 100,
     "do": [{"if": {"field": "row.vip", "eq": true},
             "then": [{"set": "vip_count",
                       "value": {"arith": "+", "args": [{"field":"vip_count"}, {"const":1}]}}]}]}

``foreach`` 的值是 state 里的**表字段名**（``list[dict]``）；``as`` 是行别名
（默认 ``row``），行内取列写 ``"row.amount"``。``limit`` 可省。行是只读的
（契约 §1：table 按引用传递，算子必须声明只读），往里写会报 ``INVALID``。
``Foreach`` 不能嵌套（深度 1），编译期就拒绝。

调用 ``call`` / ``infer``
-------------------------
::

    {"call":  {"op": "math.mul", "inputs": {"a": {"field":"amount"},
                                            "b": {"field":"discount"}},
               "output": "net_amount", "params": {}}}

    {"infer": {"capability": "classify", "persona": "demo_judge",
               "inputs": {"text": {"field": "region"}},
               "output": "risk_label", "params": {}}}

``output`` 是**写到 state 的哪个字段**；算子返回映射时优先取同名键，否则取
``"result"`` 键，再否则取唯一键（见 ``interp._take_result``）。``infer`` 的
``agent`` 是 ``persona`` 的别名（pack 里写 ``agent`` 与 manifest 的 ``agents``
更对得上），二者择一。

完整示例（一条规则）
--------------------
::

    {
      "id": "r06_vip_discount",
      "priority": 60,
      "description": "VIP 且满 1000：折扣 ×0.9",
      "when": {"and": [{"field": "vip", "eq": true},
                       {"field": "amount", "ge": 1000}]},
      "do": [{"set": "discount",
              "value": {"arith": "*", "args": [{"field": "discount"},
                                               {"const": 0.9}]}}]
    }

对应 IR::

    Rule(id="r06_vip_discount", priority=60,
         when=And((Cmp("==", Field("vip"), Const(True)),
                   Cmp(">=", Field("amount"), Const(1000)))),
         do=(Set("discount", Arith("*", (Field("discount"), Const(0.9)))),))
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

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
from .ir import ARITH_OPS, CMP_OPS, CallOp, IrError, rule_from_json

__all__ = [
    "CompileError",
    "MAX_FOREACH_DEPTH",
    "CAPABILITIES",
    "compile_expr",
    "compile_condition",
    "compile_action",
    "compile_actions",
    "compile_rule",
    "compile_rules",
    "compile_rules_json",
    "load_author_rules",
]

#: Foreach 只允许一层（契约 §3：遍历数据库内部不允许再 Foreach）。
MAX_FOREACH_DEPTH = 1

CAPABILITIES: frozenset[str] = frozenset({"classify", "score", "extract", "rank", "generate"})

#: 比较糖 → IR 运算符
_CMP_SUGAR: Mapping[str, str] = {
    "eq": "==",
    "ne": "!=",
    "lt": "<",
    "le": "<=",
    "gt": ">",
    "ge": ">=",
    "in": "in",
    "nin": "not in",
}

#: 会被当作"表达式对象"的键；只带这些键的 dict 不能当字面量。
_EXPR_KEYS: frozenset[str] = frozenset(
    {"const", "field", "cmp", "arith", "calc", "and", "or", "not", "exists", "missing", "call", "infer"}
) | frozenset(_CMP_SUGAR)

_MISSING = object()


class CompileError(IrError):
    """作者层 JSON 不合法（未知操作、缺字段、嵌套 Foreach……）。"""


# ------------------------------------------------------------------ 字面量

def _const_from_literal(value: Any) -> Const:
    if value is None:
        return Const(Value.null())
    if isinstance(value, bool):
        return Const(Value.boolean(value))
    if isinstance(value, (int, float)):
        return Const(Value.num(value))
    if isinstance(value, str):
        return Const(Value.text(value))
    raise CompileError(
        f"字面量 {value!r} 不能直接作为常量（值类型只有 number/bool/text/null）；"
        "数组请用 in/nin，表/图请放进 state 后用 field 引用"
    )


def _operand(raw: Any) -> Node:
    """比较的一侧：表达式对象 → compile_expr；标量 → Const。"""
    if isinstance(raw, Mapping) or isinstance(raw, Node):
        return compile_expr(raw)
    return _const_from_literal(raw)


def _as_op_name(raw: Any, where: str) -> str:
    if not isinstance(raw, str) or raw == "":
        raise CompileError(f"{where} 必须是非空字符串")
    return raw


# ------------------------------------------------------------------ 表达式

def compile_expr(obj: Any) -> Node:
    """作者层表达式 → IR 节点。条件和值走同一个入口。"""
    if isinstance(obj, Node):
        return obj
    # 裸标量（方便写 "when": true）
    if isinstance(obj, bool):
        return Const(Value.boolean(obj))
    if isinstance(obj, (int, float)):
        return Const(Value.num(obj))
    if obj is None:
        return Const(Value.null())
    if isinstance(obj, str):
        raise CompileError(
            f"裸字符串 {obj!r} 有歧义：字段写 {{\"field\": {obj!r}}}，文本写 {{\"const\": {obj!r}}}"
        )
    if isinstance(obj, (list, tuple)):
        raise CompileError("数组只能出现在 and/or/args 或 in/nin 右侧，不能单独作为表达式")
    if not isinstance(obj, Mapping):
        raise CompileError(f"表达式必须是对象或标量，得到 {type(obj).__name__}")

    if "const" in obj:
        return _compile_const(obj)
    if "field" in obj:
        field_name = _as_op_name(obj["field"], "field")
        sugar = [k for k in obj if k in _CMP_SUGAR]
        if sugar:
            if len(sugar) > 1:
                raise CompileError(f"同一对象只能有一个比较键，得到 {sugar}")
            return _compile_compare(_CMP_SUGAR[sugar[0]], Field(field_name), obj[sugar[0]], obj)
        extra = set(obj) - {"field", "kind"}
        if extra:
            raise CompileError(f"field 对象有多余键 {sorted(extra)}")
        return Field(field_name)
    if "cmp" in obj:
        op = _as_op_name(obj["cmp"], "cmp")
        if op not in CMP_OPS:
            raise CompileError(f"未知比较运算 {op!r}，允许 {sorted(CMP_OPS)}")
        if "left" not in obj or "right" not in obj:
            raise CompileError("cmp 需要 left 和 right")
        return _compile_compare(op, _operand(obj["left"]), obj["right"], obj)
    if "arith" in obj:
        return _compile_arith(obj)
    if "calc" in obj:
        return _compile_callop(obj)
    if "and" in obj:
        args = obj["and"]
        if not isinstance(args, Sequence) or isinstance(args, str) or not args:
            raise CompileError("and 需要非空数组")
        return And(tuple(compile_expr(a) for a in args))
    if "or" in obj:
        args = obj["or"]
        if not isinstance(args, Sequence) or isinstance(args, str) or not args:
            raise CompileError("or 需要非空数组")
        return Or(tuple(compile_expr(a) for a in args))
    if "not" in obj:
        return Not(compile_expr(obj["not"]))
    if "exists" in obj:
        return Exists(_as_op_name(obj["exists"], "exists"))
    if "missing" in obj:
        return Not(Exists(_as_op_name(obj["missing"], "missing")))
    raise CompileError(f"无法识别的表达式对象：{json.dumps(obj, ensure_ascii=False)[:200]}")


#: 条件就是布尔位置上的表达式，保留独立名字给调用方读起来顺。
compile_condition = compile_expr


def _compile_const(obj: Mapping[str, Any]) -> Const:
    extra = set(obj) - {"const", "kind"}
    if extra:
        raise CompileError(f"const 对象有多余键 {sorted(extra)}")
    value = obj["const"]
    kind_raw = obj.get("kind")
    if kind_raw is None:
        if isinstance(value, Mapping):
            raise CompileError("const 的值不能是对象；请写 field 引用或拆成多个节点")
        return _const_from_literal(value)
    if not isinstance(kind_raw, str):
        raise CompileError("const.kind 必须是字符串")
    # 显式 kind：交给 contracts.Value，允许 table/graph 等复杂字面量
    try:
        kind = Kind(kind_raw)
    except ValueError as exc:
        raise CompileError(f"未知值类型 {kind_raw!r}") from exc
    return Const(Value(kind, value))


def _compile_compare(op: str, left: Node, right_raw: Any, obj: Mapping[str, Any]) -> Node:
    if op in ("in", "not in") and isinstance(right_raw, Sequence) and not isinstance(right_raw, str):
        # 字面量数组展开成比较链：IR 的 Const 没有 list 值类型
        items = list(right_raw)
        if not items:
            return Const(Value.boolean(op == "not in"))
        if op == "in":
            return Or(tuple(Cmp("==", left, _operand(x)) for x in items))
        return And(tuple(Cmp("!=", left, _operand(x)) for x in items))
    if op in ("in", "not in") and right_raw is None:
        raise CompileError(f"{op} 的右侧不能是 null")
    extra = set(obj) - {"cmp", "left", "right", "field", *_CMP_SUGAR}
    if extra:
        raise CompileError(f"比较对象有多余键 {sorted(extra)}")
    return Cmp(op, left, _operand(right_raw))


def _compile_arith(obj: Mapping[str, Any]) -> Arith:
    op = _as_op_name(obj["arith"], "arith")
    if op not in ARITH_OPS:
        raise CompileError(f"未知算术运算 {op!r}，允许 {sorted(ARITH_OPS)}")
    args = obj.get("args")
    if not isinstance(args, Sequence) or isinstance(args, str) or not args:
        raise CompileError("arith 需要非空 args 数组")
    if len(args) == 1 and op != "-":
        raise CompileError(f"算术 {op!r} 至少需要 2 个操作数（一元只支持 '-'）")
    extra = set(obj) - {"arith", "args"}
    if extra:
        raise CompileError(f"arith 对象有多余键 {sorted(extra)}")
    return Arith(op, tuple(compile_expr(a) for a in args))


def _compile_callop(obj: Mapping[str, Any]) -> CallOp:
    spec = obj["calc"]
    if isinstance(spec, str):
        op_id, inputs, params = spec, obj.get("inputs") or {}, obj.get("params") or {}
    elif isinstance(spec, Mapping):
        op_id = spec.get("op") or spec.get("op_id")
        inputs = spec.get("inputs") or {}
        params = spec.get("params") or {}
        extra = set(spec) - {"op", "op_id", "inputs", "params"}
        if extra:
            raise CompileError(f"calc 对象有多余键 {sorted(extra)}")
    else:
        raise CompileError("calc 必须是字符串或对象")
    op_id = _as_op_name(op_id, "calc.op")
    if not isinstance(inputs, Mapping):
        raise CompileError("calc.inputs 必须是对象")
    if not isinstance(params, Mapping):
        raise CompileError("calc.params 必须是对象")
    return CallOp(op_id, {str(k): compile_expr(v) for k, v in inputs.items()}, dict(params))


# ------------------------------------------------------------------ 动作

def compile_action(obj: Any, *, depth: int = 0) -> Action:
    """作者层动作 → IR 动作节点。``depth`` 用于 Foreach 深度检查。"""
    if isinstance(obj, Action):
        return obj
    if not isinstance(obj, Mapping):
        raise CompileError(f"动作必须是对象，得到 {type(obj).__name__}")

    if "set" in obj:
        target = _as_op_name(obj["set"], "set")
        if "value" not in obj:
            raise CompileError(f"set {target!r} 缺少 value")
        extra = set(obj) - {"set", "value"}
        if extra:
            raise CompileError(f"set 对象有多余键 {sorted(extra)}")
        return Set(target, compile_expr(obj["value"]))

    if "if" in obj:
        then = obj.get("then")
        otherwise = obj.get("else", obj.get("otherwise", []))
        if then is None:
            raise CompileError("if 缺少 then")
        return If(
            compile_expr(obj["if"]),
            compile_actions(then, depth=depth),
            compile_actions(otherwise, depth=depth),
        )

    if "grade" in obj:
        return _compile_grade(obj, depth)

    if "foreach" in obj:
        return _compile_foreach(obj, depth)

    if "call" in obj:
        return _compile_call_action(obj)

    if "infer" in obj:
        return _compile_infer_action(obj)

    raise CompileError(f"无法识别的动作对象：{json.dumps(obj, ensure_ascii=False)[:200]}")


def compile_actions(seq: Any, *, depth: int = 0) -> tuple[Action, ...]:
    """动作数组 → tuple[Action, ...]。"""
    if seq is None:
        return ()
    if not isinstance(seq, Sequence) or isinstance(seq, str):
        raise CompileError(f"动作序列必须是数组，得到 {type(seq).__name__}")
    return tuple(compile_action(item, depth=depth) for item in seq)


def _compile_grade(obj: Mapping[str, Any], depth: int) -> If:
    target = _as_op_name(obj["grade"], "grade")
    levels = obj.get("levels")
    if not isinstance(levels, Sequence) or isinstance(levels, str) or not levels:
        raise CompileError("grade 需要非空 levels 数组")
    extra = set(obj) - {"grade", "levels", "default"}
    if extra:
        raise CompileError(f"grade 对象有多余键 {sorted(extra)}")

    if "default" in obj:
        fallback: tuple[Action, ...] = (Set(target, compile_expr(obj["default"])),)
    else:
        fallback = ()

    chain = fallback
    for level in reversed(list(levels)):
        if not isinstance(level, Mapping) or "when" not in level or "value" not in level:
            raise CompileError("grade.levels 的每一项必须是 {when, value}")
        level_extra = set(level) - {"when", "value"}
        if level_extra:
            raise CompileError(f"grade 等级有多余键 {sorted(level_extra)}")
        chain = (
            If(
                compose_condition(level["when"]),
                (Set(target, compile_expr(level["value"])),),
                chain,
            ),
        )
    # chain 此刻是长度为 1 的 tuple，取出来当单条动作返回
    node = chain[0]
    assert isinstance(node, If)  # 结构保证
    return node


def compose_condition(raw: Any) -> Node:
    """grade 等级里的 when 允许直接写比较糖：``{"ge": 1000}``。"""
    if isinstance(raw, Mapping) and "field" not in raw and "cmp" not in raw:
        sugar = [k for k in raw if k in _CMP_SUGAR]
        if len(sugar) == 1 and len(sugar) == len(raw):
            raise CompileError(
                "grade 的 when 需要完整条件（如 {\"field\":\"amount\",\"ge\":1000}），"
                f"不能只写 {{\"{sugar[0]}\": ...}}"
            )
    return compile_expr(raw)


def _compile_foreach(obj: Mapping[str, Any], depth: int) -> Foreach:
    if depth >= MAX_FOREACH_DEPTH:
        raise CompileError(
            f"Foreach 只能嵌套 {MAX_FOREACH_DEPTH} 层（契约 §3：遍历数据库内部不允许再 Foreach）"
        )
    spec = obj["foreach"]
    if isinstance(spec, str):
        table = _as_op_name(spec, "foreach")
        item = obj.get("as", obj.get("item", "row"))
        limit = obj.get("limit")
        body = obj.get("do")
        extra = set(obj) - {"foreach", "as", "item", "limit", "do"}
    elif isinstance(spec, Mapping):
        table = _as_op_name(spec.get("table"), "foreach.table")
        item = spec.get("as", spec.get("item", "row"))
        limit = spec.get("limit")
        body = spec.get("do", obj.get("do"))
        extra = (set(spec) - {"table", "as", "item", "limit", "do"}) | (set(obj) - {"foreach"})
    else:
        raise CompileError("foreach 必须是表名字符串或对象")
    if extra:
        raise CompileError(f"foreach 对象有多余键 {sorted(extra)}")
    item = _as_op_name(item, "foreach.as")
    if body is None:
        raise CompileError(f"foreach {table!r} 缺少 do")
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 0):
        raise CompileError("foreach.limit 必须是非负整数")
    return Foreach(table, item, compile_actions(body, depth=depth + 1), limit)


def _compile_call_action(obj: Mapping[str, Any]) -> Call:
    spec = obj["call"]
    if isinstance(spec, str):
        op_id = spec
        inputs = obj.get("inputs") or {}
        output = obj.get("output")
        params = obj.get("params") or {}
        extra = set(obj) - {"call", "inputs", "output", "params"}
    elif isinstance(spec, Mapping):
        op_id = spec.get("op") or spec.get("op_id")
        inputs = spec.get("inputs") or {}
        output = spec.get("output")
        params = spec.get("params") or {}
        extra = (set(spec) - {"op", "op_id", "inputs", "output", "params"}) | (set(obj) - {"call"})
    else:
        raise CompileError("call 必须是字符串或对象")
    if extra:
        raise CompileError(f"call 对象有多余键 {sorted(extra)}")
    op_id = _as_op_name(op_id, "call.op")
    output = _as_op_name(output, "call.output")
    if not isinstance(inputs, Mapping):
        raise CompileError("call.inputs 必须是对象")
    if not isinstance(params, Mapping):
        raise CompileError("call.params 必须是对象")
    return Call(op_id, {str(k): compile_expr(v) for k, v in inputs.items()}, output, dict(params))


def _compile_infer_action(obj: Mapping[str, Any]) -> Infer:
    spec = obj["infer"]
    if not isinstance(spec, Mapping):
        raise CompileError("infer 必须是对象")
    extra = set(spec) - {"capability", "persona", "agent", "inputs", "output", "params", "family"}
    if extra:
        raise CompileError(f"infer 对象有多余键 {sorted(extra)}")
    capability = _as_op_name(spec.get("capability"), "infer.capability")
    if capability not in CAPABILITIES:
        raise CompileError(f"未知能力 {capability!r}，允许 {sorted(CAPABILITIES)}")
    family = str(spec.get("family") or "").strip()
    if family and not family.replace(".", "_").replace("-", "_").isidentifier():
        raise CompileError(f"infer.family 不是合法标识符：{family!r}")
    persona = "" if family else _as_op_name(spec.get("persona", spec.get("agent")), "infer.persona")
    output = _as_op_name(spec.get("output"), "infer.output")
    inputs = spec.get("inputs") or {}
    params = spec.get("params") or {}
    if not isinstance(inputs, Mapping):
        raise CompileError("infer.inputs 必须是对象")
    if not isinstance(params, Mapping):
        raise CompileError("infer.params 必须是对象")
    return Infer(
        capability,
        persona,
        {str(k): compile_expr(v) for k, v in inputs.items()},
        output,
        dict(params),
        family,
    )


# ------------------------------------------------------------------ 规则

def compile_rule(obj: Any) -> Rule:
    """单条作者层规则 → ``contracts.Rule``。已是 Rule 的原样返回。"""
    if isinstance(obj, Rule):
        return obj
    if isinstance(obj, Mapping) and "when" in obj and "do" in obj:
        rule_id = obj.get("id")
        if not isinstance(rule_id, str) or rule_id.strip() == "":
            raise CompileError("规则 id 必须是非空字符串")
        priority = obj.get("priority", 0)
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise CompileError(f"规则 {rule_id!r} 的 priority 必须是整数")
        gate = obj.get("gate")
        if gate is not None and not isinstance(gate, str):
            raise CompileError(f"规则 {rule_id!r} 的 gate 必须是字符串或 null")
        group = obj.get("group", "default")
        if not isinstance(group, str):
            raise CompileError(f"规则 {rule_id!r} 的 group 必须是字符串")
        known = {"id", "priority", "when", "do", "description", "gate", "group"}
        extra = set(obj) - known
        if extra:
            raise CompileError(f"规则 {rule_id!r} 有多余键 {sorted(extra)}")
        return Rule(
            id=rule_id,
            priority=priority,
            when=compile_expr(obj["when"]),
            do=compile_actions(obj["do"]),
            description=str(obj.get("description", "")),
            gate=gate,
            group=group,
        )
    # 已是 IR JSON（带 type 字段）也允许
    if isinstance(obj, Mapping) and isinstance(obj.get("when"), Mapping) and "type" in (obj.get("when") or {}):
        return rule_from_json(obj)
    raise CompileError(f"不是作者层规则：{json.dumps(obj, ensure_ascii=False)[:200]}")


def compile_rules(objs: Iterable[Any]) -> tuple[Rule, ...]:
    """作者层规则数组 → tuple[Rule, ...]；检查 id 唯一。"""
    rules = tuple(compile_rule(obj) for obj in objs)
    seen: set[str] = set()
    for rule in rules:
        if rule.id in seen:
            raise CompileError(f"规则 id 重复：{rule.id!r}")
        seen.add(rule.id)
    return rules


def compile_rules_json(data: Any) -> tuple[Rule, ...]:
    """吃一个 JSON 结构（数组 / 单条 / {"rules": [...]}）→ 规则元组。"""
    if isinstance(data, Mapping) and "rules" in data:
        data = data["rules"]
    if isinstance(data, Mapping):
        return (compile_rule(data),)
    if not isinstance(data, Sequence) or isinstance(data, str):
        raise CompileError("规则文件必须是数组或对象")
    return compile_rules(data)


def load_author_rules(path: str | Path) -> tuple[Rule, ...]:
    """读一个作者层 ``rules/*.json`` 并编译。"""
    raw = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CompileError(f"{path}: JSON 解析失败：{exc}") from exc
    try:
        return compile_rules_json(data)
    except CompileError as exc:
        raise CompileError(f"{path}: {exc}") from exc
