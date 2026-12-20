"""A1 · 规则层：IR 序列化、作者层编译器、解释器。

三层各管一段，互不回头依赖：

* :mod:`mixai.rules.ir`      —— 节点 ↔ IR JSON、字段分析（``rule_read_fields``）
* :mod:`mixai.rules.compile` —— 作者层 JSON（8 种操作）→ 12 节点 IR
* :mod:`mixai.rules.interp`  —— 确定性解释器（priority 升序、一规则一次、no_change 停）

典型用法::

    from mixai.rules import Interpreter, load_author_rules

    rules = []
    for path in sorted(Path("packs/demo/rules").glob("*.json")):
        rules.extend(load_author_rules(path))

    result = Interpreter(rules, op_resolver=my_ops, infer_fn=my_infer).run(record)
    assert result.reason == "no_change"
"""
from __future__ import annotations

from . import compile as compile
from . import interp as interp
from . import ir as ir
from .compile import (
    CAPABILITIES,
    MAX_FOREACH_DEPTH,
    CompileError,
    compile_action,
    compile_actions,
    compile_condition,
    compile_expr,
    compile_rule,
    compile_rules,
    compile_rules_json,
    load_author_rules,
)
from .interp import (
    EvalError,
    ForeachDepthError,
    Interpreter,
    RunResult,
    UnavailableError,
    default_infer_fn,
    default_op_resolver,
    run,
    truthy,
)
from .ir import (
    ARITH_OPS,
    CMP_OPS,
    CallOp,
    IrError,
    action_from_json,
    action_to_json,
    dump_rules,
    from_jsonable,
    load_rules,
    node_from_json,
    node_to_json,
    rule_from_json,
    rule_read_fields,
    rule_to_json,
    rule_write_fields,
    rules_from_json,
    rules_to_json,
    to_jsonable,
    value_from_json,
    value_to_json,
)

__all__ = [
    # ir
    "CallOp",
    "CMP_OPS",
    "ARITH_OPS",
    "IrError",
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
    # compile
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
    # interp
    "EvalError",
    "ForeachDepthError",
    "UnavailableError",
    "RunResult",
    "Interpreter",
    "default_op_resolver",
    "default_infer_fn",
    "truthy",
    "run",
]
