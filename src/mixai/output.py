"""输出链：把一次判定组装成「判定记录 v1」，并分发到各出口。

红线（见《输出链设计》）：
- **只整形不改义**：不重算置信度、不二次阈值、不调模型、不写中文结论；
- **同源**：界面 / jsonl / 报告共用本模块产出的同一份 record；
- **只增不改**：人工修订用 ``revision_of`` 新增记录，不覆盖原记录；
- **幂等**：同一 run 两次导出的字节一致（字段顺序固定）。
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

RECORD_VERSION = "1.0"

#: 数据层只存 code；中文是视图层的事（见 UI 的 VERDICT_TEXT）。
VERDICT_CODES: dict[str, str] = {
    "信息不足": "insufficient_evidence",
    "先处理红旗": "red_flags_present",
    "可进基线": "baseline_eligible",
}

#: 视图层文案（只给界面/报告用，不写进数据）。
VERDICT_TEXT: dict[str, str] = {
    "insufficient_evidence": "信息不足",
    "red_flags_present": "先处理红旗",
    "baseline_eligible": "可进基线",
}


def verdict_code(value: Any) -> str:
    """把规则写出的判定值收敛成 code；未知值原样小写化并加 ``unknown:`` 前缀。"""
    text = str(value or "").strip()
    if not text:
        return "insufficient_evidence"
    if text in VERDICT_CODES:
        return VERDICT_CODES[text]
    if text in VERDICT_TEXT:
        return text
    return f"unknown:{text}"


def verdict_text(code: str) -> str:
    return VERDICT_TEXT.get(str(code or ""), str(code or ""))


def build_record(
    *,
    run: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    steps: Sequence[Mapping[str, Any]],
    pack: str,
    pack_version: str = "",
    core_version: str = "",
    contract_version: str = "",
    model: str | None = None,
    provider: str | None = None,
    mode: str | None = None,
    tier_used: str | None = None,
    revision_of: str | None = None,
    ts: str = "",
) -> dict[str, Any]:
    """组装判定记录 v1。字段顺序固定（幂等导出）。"""
    raw_verdict = ""
    for item in records:
        state = item.get("state") if isinstance(item, Mapping) else None
        if isinstance(state, Mapping) and state.get("verdict"):
            raw_verdict = str(state.get("verdict"))
            break
    code = verdict_code(raw_verdict)
    record: dict[str, Any] = {
        "record_version": RECORD_VERSION,
        "run_id": str(run.get("id") or run.get("run_id") or ""),
        "pack": str(pack or ""),
        "pack_version": str(pack_version or ""),
        "core_version": str(core_version or ""),
        "contract_version": str(contract_version or ""),
        "model": model,
        "provider": provider,
        "mode": mode,
        "tier_used": tier_used,
        "verdict_code": code,
        "fired_rules": list(run.get("fired_rules") or []),
        "required_checks": _required_checks(records),
        "confidence_source": _confidence_source(records),
        "steps": [_step_row(item) for item in steps],
        "ts": ts,
    }
    if revision_of:
        record["revision_of"] = str(revision_of)
    return record


def _required_checks(records: Sequence[Mapping[str, Any]]) -> list[str]:
    out: list[str] = []
    for item in records:
        state = item.get("state") if isinstance(item, Mapping) else None
        if isinstance(state, Mapping):
            value = state.get("required_checks")
            if isinstance(value, (list, tuple)):
                out.extend(str(v) for v in value)
            elif isinstance(value, str) and value.strip():
                out.append(value.strip())
    return out


def _confidence_source(records: Sequence[Mapping[str, Any]]) -> str:
    for item in records:
        state = item.get("state") if isinstance(item, Mapping) else None
        if isinstance(state, Mapping) and state.get("confidence_source"):
            return str(state["confidence_source"])
    return "none"


def _step_row(step: Mapping[str, Any]) -> dict[str, Any]:
    """规整一条 steps 记录；``state_after`` 只保留摘要，避免记录膨胀。"""
    return {
        "seq": step.get("seq"),
        "rule_id": step.get("rule_id"),
        "action": step.get("action"),
        "detail": step.get("detail"),
        "state_after": step.get("state_after"),
    }


def to_jsonl(record: Mapping[str, Any]) -> str:
    return json.dumps(dict(record), ensure_ascii=False, sort_keys=False, separators=(",", ":"))


def to_view(record: Mapping[str, Any]) -> dict[str, Any]:
    """界面视图：code + 中文文案（文案由本函数给出，数据里没有中文结论）。"""
    out = dict(record)
    out["verdict_text"] = verdict_text(str(record.get("verdict_code") or ""))
    return out


def to_markdown(record: Mapping[str, Any]) -> str:
    lines = [
        f"# 判定记录 {record.get('run_id')}",
        "",
        f"- 内容包：{record.get('pack')} {record.get('pack_version')}".rstrip(),
        f"- 核心/契约：{record.get('core_version')} / {record.get('contract_version')}",
        f"- 档位：{record.get('mode') or '—'}；提供者：{record.get('provider') or '—'}",
        f"- 判定：{verdict_text(str(record.get('verdict_code') or ''))}"
        f"（`{record.get('verdict_code')}`）",
        f"- 命中规则：{len(record.get('fired_rules') or [])} 条",
        "",
        "| seq | 规则 | 动作 |",
        "|---|---|---|",
    ]
    for step in record.get("steps") or []:
        lines.append(f"| {step.get('seq')} | {step.get('rule_id')} | {step.get('action')} |")
    return "\n".join(lines) + "\n"


def collect(state: Any, run_id: str | None = None) -> dict[str, Any]:
    """从 ``runs`` / ``steps`` / 内存里的 last_report 只读地组装判定记录。

    只读：不写库、不改 last_report、不触发任何推理。
    """
    from .contracts import CONTRACT_VERSION

    run_id = run_id or getattr(state, "last_run_id", None)
    runner = getattr(state, "runner", None)
    repo = getattr(runner, "repo", None)
    row = None
    if repo is not None and run_id:
        try:
            row = repo.conn.execute(
                "SELECT id, started_at, pack, status FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        except Exception:  # noqa: BLE001 - 记录缺失不影响面板
            row = None
    steps = list(getattr(state, "steps")(run_id) or []) if run_id else []
    report = getattr(state, "last_report", None)
    records: list[dict[str, Any]] = []
    if report is not None and getattr(report, "run_id", None) == run_id:
        for item in getattr(report, "records", []) or []:
            records.append({"state": dict(getattr(item, "state", {}) or {})})
    pack = getattr(getattr(runner, "pack", None), "name", "") or (str(row["pack"]) if row else "")
    pack_version = str(getattr(getattr(runner, "pack", None), "version", "") or "")
    providers = getattr(state, "providers", None)
    model = provider = None
    if providers is not None:
        try:
            payload = providers.model_payload()
            model = str(payload.get("id") or "") or None
            provider = str(payload.get("provider") or "") or None
        except Exception:  # noqa: BLE001
            pass
    import time as _time

    return build_record(
        run={"id": run_id or "", "fired_rules": [s.get("rule_id") for s in steps if s.get("rule_id")]},
        records=records,
        steps=steps,
        pack=pack,
        pack_version=pack_version,
        core_version=_core_version(),
        contract_version=CONTRACT_VERSION,
        model=model,
        provider=provider,
        ts=_time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    )


def _core_version() -> str:
    try:
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        return str(json.loads((root / "version.json").read_text(encoding="utf-8")).get("core") or "")
    except Exception:  # noqa: BLE001
        return ""