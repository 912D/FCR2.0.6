"""组合层 —— 把 pack、规则、算子、数据库、模型接起来，跑一次可回放的运行。

这一层不属于任何单个模块，是 M1 的胶水：

    load_pack → 编译作者层规则 → Interpreter → 逐条读记录 → run → 写回 → 落 runs/steps

设计约束（与契约规范 v1.0 对齐）：

* 只在这里做"拼装"，规则语义仍由 ``rules.interp`` 决定；
* 算子解析走 ``mixai.ops`` 默认注册表，不 hardcode 任何算子名；
* 模型走 ``ModelPort``，默认 ``StubModel``（不可用 → 规则里的 infer 降级 skip）；
* 表数据以表名进 state（``state["orders"] = [行, ...]``），行只读由解释器保证。
"""
from __future__ import annotations

import json

import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .contracts import Rule, Step
from .db import RUN_COMPLETED, RUN_FAILED, Repository, init_db
from .db.pack_schema import apply_pack_schema
from .engine.errors import SessionNotFound  # noqa: F401  (保持 engine 包已被导入)
from .engine.gate import Gate, GateError
from .engine.model import InferRequest, ModelPort, StubModel
from .ops import get as get_op
from .pack import LoadedPack, agent_infer_params, load_pack
from .pack.errors import ErrorCode, PackError
from .rules.compile import load_author_rules
from .rules.interp import Interpreter, RunResult, UnavailableError

__all__ = ["Runner", "RecordRun", "RunReport"]


@dataclass
class RecordRun:
    """一条记录的运行结果。"""

    record_id: int
    fired: list[str] = field(default_factory=list)
    rounds: int = 0
    reason: str = ""
    state: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "fired": list(self.fired),
            "rounds": self.rounds,
            "reason": self.reason,
            "error": self.error,
            "state": dict(self.state),
        }


@dataclass
class RunReport:
    """一次表级运行。"""

    run_id: str
    table_id: str
    records: list[RecordRun] = field(default_factory=list)
    status: str = RUN_COMPLETED
    elapsed: float = 0.0

    @property
    def fired_rules(self) -> list[str]:
        seen: list[str] = []
        for rec in self.records:
            for rid in rec.fired:
                if rid not in seen:
                    seen.append(rid)
        return seen

    @property
    def errors(self) -> list[RecordRun]:
        return [r for r in self.records if r.error]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "table_id": self.table_id,
            "status": self.status,
            "elapsed": round(self.elapsed, 4),
            "fired_rules": self.fired_rules,
            "records": [r.to_dict() for r in self.records],
        }


class _GateInterpreter(Interpreter):
    """解释器的薄子类：只在 Infer 步骤的 detail 上补 ``gate`` 字段（M6-B）。

    解释器本身不认识"门控族"，它的步骤 detail 只留 capability/persona/output。
    这里不改 ``rules.interp``，只在生成步骤的那一刻把 Runner 刚记下的门控轨迹
    贴上去 —— 顺序由"一次 infer_fn 调用对应一个步骤"保证。
    """

    def __init__(self, *args: Any, step_hook: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._step_hook = step_hook

    def _step(  # type: ignore[override]
        self,
        steps: list[Step],
        rule: Rule,
        action: str,
        detail: Mapping[str, Any],
        state: Mapping[str, Any],
        hide: tuple[str, ...] = (),
    ) -> Step:
        step = Interpreter._step(steps, rule, action, detail, state, hide)
        hook = self._step_hook
        if hook is None or action != "infer":
            return step
        extra = hook(detail)
        if not extra:
            return step
        merged = dict(step.detail)
        merged["gate"] = extra
        return replace(step, detail=merged)


class Runner:
    """一个 pack 绑一个库，反复跑。"""

    def __init__(
        self,
        pack_path: str | Path,
        db_path: str | Path,
        *,
        model: ModelPort | None = None,
        max_rounds: int | None = None,
        stop_on_no_write: bool = True,
    ) -> None:
        self.repo: Repository = init_db(db_path)
        from .ops import default_registry

        self.pack: LoadedPack = load_pack(pack_path, registry=default_registry())
        # 包自带的 schema.sql 要在建 Runner 时就落到库里：
        # 底座只建系统表，业务表（patients/cases/...）一直没人建。
        try:
            apply_pack_schema(self.repo, self.pack.root)
        except Exception as exc:  # noqa: BLE001
            raise PackError(
                f"pack schema 应用失败：{exc}",
                ErrorCode.INVALID,
                detail={"pack": self.pack.name, "schema": "schema.sql"},
            ) from exc
        rules: list[Rule] = []
        for path in self.pack.rule_files:
            rules.extend(load_author_rules(path))
        self.rules: tuple[Rule, ...] = tuple(rules)
        self.model: ModelPort = model if model is not None else StubModel()
        self._gates: dict[str, Gate] = {}
        self._pending_gate: list[dict[str, Any]] = []
        # 门控状态跟数据库放一起（``<data_dir>/packs/<pack>.gate.json``）；
        # 内存库不给状态文件（无持久化目录可言）。
        db = str(db_path)
        self._gate_state_dir: Path | None = (
            None if db.startswith(":memory:") or db.startswith("file:") else Path(db_path).parent
        )
        self.interp = _GateInterpreter(
            self.rules,
            op_resolver=self._resolve_op,
            infer_fn=self._infer,
            max_rounds=max_rounds,
            stop_on_no_write=stop_on_no_write,
            step_hook=self._take_gate_trace,
        )
        self._table_ids: set[str] = set(self.pack.tables)

    # -- 门控（M6-B） -------------------------------------------------
    @property
    def families(self) -> Mapping[str, Any]:
        return self.pack.families

    def gate(self, family_id: str) -> Gate:
        """按族 id 取（并缓存）门控对象；状态文件存在则自动加载 Δg。"""
        gate = self._gates.get(family_id)
        if gate is not None:
            return gate
        family = self.pack.family(family_id)
        if family is None:
            known = sorted(self.pack.families)
            raise GateError(
                f"pack {self.pack.name!r} 没有门控族 {family_id!r}；已知族 {known}"
            )
        state_path = None
        if self._gate_state_dir is not None:
            state_path = self._gate_state_dir / f"{self.pack.name}.gate.json"
        gate = Gate(family, state_path)
        if state_path is not None and state_path.is_file():
            gate.load_state()
        self._gates[family_id] = gate
        return gate

    def _take_gate_trace(self, detail: Mapping[str, Any]) -> dict[str, Any] | None:
        """解释器造完一个 Infer 步骤后回调：取走最近一次门控轨迹。"""
        if not self._pending_gate:
            return None
        return self._pending_gate.pop(0)

    # -- 注入点 ------------------------------------------------------
    def _resolve_op(
        self, op_id: str, inputs: Mapping[str, Any], params: Mapping[str, Any]
    ) -> Any:
        return get_op(op_id).run(dict(inputs), dict(params))

    def _infer(
        self,
        capability: str,
        persona: str | None,
        inputs: Mapping[str, Any],
        params: Mapping[str, Any],
        family: str | None = None,
    ) -> Any:
        """一次推理：普通子体直调；门控族对每个成员各调一次再 ``Gate.choose``。

        族 id 的来路（按优先级）：显式第 5 参 → ``params["family"]`` →
        ``persona`` 本身是族名且不是子体名。规则 IR 的 ``Infer.family`` 由
        ``rules.interp`` 传进来之前，后两条是兜底。
        """
        family_id = self._resolve_family(capability, persona, params, family)
        if not family_id:
            return self._infer_single(capability, persona, inputs, params)
        return self._infer_family(family_id, capability, inputs, params)

    def _resolve_family(
        self,
        capability: str,
        persona: str | None,
        params: Mapping[str, Any],
        family: str | None,
    ) -> str:
        candidate = str(family or "").strip()
        if not candidate:
            raw = params.get("family") if isinstance(params, Mapping) else None
            candidate = str(raw or "").strip()
        if not candidate and persona:
            # persona 与族名同名、但又不是子体时，按族处理
            if persona in self.pack.families and self.pack.agent(persona) is None:
                candidate = persona
        if candidate and candidate not in self.pack.families:
            known = sorted(self.pack.families)
            raise GateError(f"pack {self.pack.name!r} 没有门控族 {candidate!r}；已知族 {known}")
        return candidate

    def _infer_family(
        self,
        family_id: str,
        capability: str,
        inputs: Mapping[str, Any],
        params: Mapping[str, Any],
    ) -> Any:
        gate = self.gate(family_id)
        weights = gate.weights()
        outputs: dict[str, dict[str, Any]] = {}
        skipped: list[dict[str, str]] = []
        last_error: UnavailableError | None = None
        for member in gate.members:
            try:
                data = self._invoke(member, capability, inputs, params)
            except UnavailableError as exc:
                last_error = exc
                skipped.append({"persona": member, "reason": str(exc)})
                continue
            if data.get("status") != "ok":
                skipped.append(
                    {"persona": member, "reason": str(data.get("status") or "unavailable")}
                )
                continue
            outputs[member] = self._shape_output(member, data)

        if not outputs:
            # 全员不可用 → 交回解释器按 skip 处理（与单子体路径一致）
            if last_error is not None:
                raise last_error
            return {"status": "unavailable", "reason": "all family members unavailable"}

        merged = gate.choose(outputs, weights)
        trace: dict[str, Any] = {
            "family": gate.family_id,
            "g": dict(merged["weights"]),
            "chosen": merged["chosen"],
            "mode": merged["mode"],
            "output": merged["output"],
        }
        if skipped:
            trace["skipped"] = skipped

        result: dict[str, Any] = {"result": self._merged_value(gate, merged)}
        confidence = merged.get("confidence")
        if confidence is not None:
            result["confidence"] = confidence
        if gate.kind == "classify":
            result["label"] = merged.get("label")
        self._pending_gate.append(trace)
        return result

    @staticmethod
    def _merged_value(gate: Gate, merged: Mapping[str, Any]) -> Any:
        if merged.get("mode") == "weighted":
            if gate.kind == "score":
                return merged.get("value")
            return merged.get("label")
        output = merged.get("output") or {}
        if isinstance(output, Mapping):
            return output.get("value", output.get("label"))
        return output

    @staticmethod
    def _shape_output(member: str, data: Mapping[str, Any]) -> dict[str, Any]:
        """把一个成员的推理结果折成 Gate.choose 认的形状。"""
        value = data.get("label")
        if isinstance(data.get("value"), (int, float)) and not isinstance(data.get("value"), bool):
            value = data["value"]
        elif isinstance(data.get("score"), (int, float)) and not isinstance(data.get("score"), bool):
            value = data["score"]
        shaped: dict[str, Any] = {"label": data.get("label"), "value": value}
        if "confidence" in data:
            shaped["confidence"] = data["confidence"]
        return shaped

    def _infer_single(
        self,
        capability: str,
        persona: str | None,
        inputs: Mapping[str, Any],
        params: Mapping[str, Any],
    ) -> Any:
        """把子体的 spec 落成一次推理：system 当 persona、template 渲染输入、decode.choices 当约束。"""
        who = persona or ""
        agent = self.pack.agent(who) if who else None
        data = self._invoke(who, capability, inputs, params)
        if data.get("status") != "ok":
            # 解释器认两种降级信号：{"status": "unavailable"} 与 {"abstain": True}。
            # InferResult.to_dict() 给的是 status="abstain"，这里翻一下，否则会被
            # 当成"返回映射里找不到 output 字段"而报 INTERNAL。
            if data.get("status") == "abstain":
                return {"abstain": True, "reason": data.get("reason", "abstain"),
                        "detail": data.get("detail") or {}}
            return data
        # 子体的 capability.output 声明"逻辑输出名 → 值类型"，例如 {"label": "text"}。
        # 把它折叠成单一值，交给解释器落到 IR 里指定的 state 字段（例如 risk_label）。
        names = list(agent.capability.output) if agent is not None else []
        value: Any
        if names:
            value = data.get(names[0], data.get("label"))
        else:
            value = data.get("label")
        out: dict[str, Any] = {"result": value}
        if "confidence" in data:
            out["confidence"] = data["confidence"]
        return out

    def _invoke(
        self,
        who: str,
        capability: str,
        inputs: Mapping[str, Any],
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        """对单个子体发一次推理请求（族成员也走这里）。"""
        return self.model.infer(self._request(who, capability, inputs, params)).to_dict()

    def _request(
        self,
        who: str,
        capability: str,
        inputs: Mapping[str, Any],
        params: Mapping[str, Any],
    ) -> InferRequest:
        agent = self.pack.agent(who) if who else None
        params = dict(params)
        params.pop("family", None)  # family 是路由信息，不进模型请求
        inputs = dict(inputs)
        system = who
        if agent is not None:
            spec = dict(getattr(agent, "spec", {}) or {})
            # decode/guard 的统一出口：与 /api/infer 走同一份参数，
            # 否则规则/批量路径会丢 decode.field 与 guard.confidence_threshold。
            params = agent_infer_params(agent, params)
            if spec.get("system"):
                system = str(spec["system"])
            examples = spec.get("examples") or []
            if examples:
                lines = [system, "", "示例（照此风格，只给 JSON）："]
                for item in examples:
                    if not isinstance(item, dict):
                        continue
                    lines.append(
                        "输入："
                        + json.dumps(item.get("input", {}), ensure_ascii=False, sort_keys=True)
                        + " → 输出："
                        + json.dumps(item.get("output", {}), ensure_ascii=False)
                    )
                system = "\n".join(lines)
            template = spec.get("template")
            if template:
                rendered = str(template)
                for key, value in inputs.items():
                    rendered = rendered.replace("{{%s}}" % key, str(value))
                if "{{" in rendered:
                    try:
                        rendered = rendered.format(**{k: str(v) for k, v in inputs.items()})
                    except (KeyError, IndexError, ValueError):
                        pass
                inputs = {"text": rendered}
        return InferRequest(
            capability=capability,
            persona=system,
            subagent_id=who,
            inputs=inputs,
            params=params,
        )

    # -- 数据 --------------------------------------------------------
    def seed(
        self,
        table_id: str,
        rows: Sequence[Mapping[str, Any]],
        schema: Mapping[str, Any] | str | None = None,
    ) -> list[int]:
        """注册表（可选 schema）+ 批量插入记录。"""
        self.repo.upsert_table(table_id, schema)
        self._table_ids.add(table_id)
        return self.repo.insert_records(table_id, list(rows))

    def rows(self, table_id: str) -> list[dict[str, Any]]:
        return [dict(rec.data) for rec in self.repo.iter_records(table_id)]

    def _tables_as_state(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for meta in self.repo.list_tables():
            tid = str(meta["id"])
            out[tid] = self.rows(tid)
        return out

    # -- 运行 --------------------------------------------------------
    def run_record(
        self,
        state: Mapping[str, Any],
        *,
        tables: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    ) -> RunResult:
        work = dict(state)
        if tables:
            for tid, rows in tables.items():
                work[tid] = [dict(r) for r in rows]
        self._pending_gate.clear()  # 上一次残留（例如步骤没生成）不该串到这条记录
        try:
            return self.interp.run(work)
        finally:
            self._pending_gate.clear()

    def run_table(
        self,
        table_id: str,
        *,
        pass_tables: bool = True,
        limit: int | None = None,
        record_ids: Iterable[int] | None = None,
    ) -> RunReport:
        """对一张表逐条记录跑规则，写回记录，并落 runs/steps。"""
        started = time.time()
        run_id = self.repo.start_run(pack=self.pack.name)
        report = RunReport(run_id=run_id, table_id=table_id)
        wanted = set(record_ids) if record_ids is not None else None
        tables = self._tables_as_state() if pass_tables else {}

        try:
            for rec in self.repo.iter_records(table_id, limit=limit):
                if wanted is not None and rec.id not in wanted:
                    continue
                item = RecordRun(record_id=rec.id)
                try:
                    result = self.run_record(rec.data, tables=tables)
                except Exception as exc:  # 单条失败不拖垮整批
                    item.error = f"{type(exc).__name__}: {exc}"
                    report.records.append(item)
                    continue
                item.fired = list(result.fired)
                item.rounds = int(result.rounds)
                item.reason = str(result.reason)
                final = {k: v for k, v in result.state.items() if k not in tables}
                item.state = final
                self.repo.update_record(rec.id, final)
                if result.steps:
                    self.repo.add_steps(run_id, result.steps)
                report.records.append(item)
        except Exception as exc:
            report.status = RUN_FAILED
            report.elapsed = time.time() - started
            self.repo.finish_run(run_id, RUN_FAILED)
            raise RuntimeError(f"运行 {table_id} 失败：{exc}") from exc

        if report.errors:
            report.status = RUN_FAILED
        report.elapsed = time.time() - started
        self.repo.finish_run(run_id, report.status)
        return report

    # -- 生命周期 ----------------------------------------------------
    def close(self) -> None:
        self.repo.close()

    def __enter__(self) -> "Runner":
        return self

    def __exit__(self, *exc: object) -> bool:
        self.close()
        return False
