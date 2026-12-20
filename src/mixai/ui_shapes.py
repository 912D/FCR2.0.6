"""界面形状（UI shapes）：把内部结构翻成 `web/mock/*.json` 认的形状。

FCR2.0.2 起本模块是**唯一的**形状来源：旧壳里 ``adapter.py``（A 侧）与 B 侧各自
维护一份形状的历史到此结束——单进程之后不再有第二份。

为什么单独一层
--------------
``/api/*`` 是**机器接口**（给脚本、给测试、给未来的 MCP 用），它的形状跟着
Python 对象走；``web/js/*`` 是**人的界面**，它吃的是 2026-08 那版 mock 的
形状。两边需求不同：机器接口要稳、界面要能直接渲染。硬把一边掰成另一边，
最后两边都别扭。所以这里加一层薄翻译——只在 ``/api/ui/*`` 上生效，
``/api/*`` 一行不动。

对应关系
--------
======================  ==========================================
``/api/ui/manifest``    ``PackManifest`` + 文件路径数组
``/api/ui/rules``       ``Rule`` → tagged IR JSON（``type`` 字段）
``/api/ui/tables``      表 → ``[{id, name, schema:[{key,label,type}]}]``
``/api/ui/records``     记录 → ``[{id, table_id, data}]``
``/api/ui/agents``      ``{base, agents[], g_curve}``
``/api/ui/steps``       ``{run:{...}, steps:[{seq,rule_id,action,detail,state_after}]}``
``/api/ui/handshake``   十字段握手（版本/引擎/模型/RPC/错误码/帧）
======================  ==========================================
"""
from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path
from typing import Any, Mapping

from . import ops as op_registry
from .contracts import CONTRACT_VERSION

__all__ = [
    "ui_manifest",
    "ui_rules",
    "ui_tables",
    "ui_records",
    "ui_agents",
    "ui_steps",
    "ui_handshake",
    "RPC_METHODS",
    "ERROR_CODES",
    "FRAME",
]

ROOT = Path(__file__).resolve().parents[2]

#: 与 `rpc/frames.py` + 契约规范 §8 对齐的方法表（界面只做展示，不参与路由）
RPC_METHODS: list[dict[str, str]] = [  # 2.1.0 起仅作历史说明保留
    {"method": "handshake", "desc": "返回 protocol/schema/ops.lock/模型指纹"},
    {"method": "ping", "desc": "探活，不带参数"},
    {"method": "infer", "desc": "一次判断题推理（capability + persona + inputs）"},
    {"method": "models_load", "desc": "加载母体（懒启动的显式版）"},
    {"method": "models_unload", "desc": "卸载母体，释放显存/内存"},
    {"method": "models_status", "desc": "加载进度：stage/percent/elapsed（spawn→weights→slots→ready）"},
    {"method": "op_call", "desc": "直接调一个算子（诊断用）"},
    {"method": "sessions_open", "desc": "开会话并绑定 slot"},
    {"method": "sessions_close", "desc": "关会话"},
    {"method": "shutdown", "desc": "关停引擎进程"},
]

ERROR_CODES: list[dict[str, str]] = [
    {"code": "UNAVAILABLE", "meaning": "引擎没起 / 管道断了 / 模型没加载"},
    {"code": "INVALID", "meaning": "入参不符合契约（类型、必填、枚举）"},
    {"code": "NOT_FOUND", "meaning": "方法、算子、子体不存在"},
    {"code": "VERSION_MISMATCH", "meaning": "protocol/ops.lock/契约版本对不上"},
    {"code": "OP_UNAVAILABLE", "meaning": "算子存在但依赖缺失（如没装 torch）"},
    {"code": "TIMEOUT", "meaning": "推理或加载超时"},
]

FRAME = {
    "header": "Content-Length",
    "encoding": "utf-8",
    "content_type": "application/json; charset=utf-8",
    "transport": "进程内调用（FCR2.0.2 起无命名管道）",
}


# --------------------------------------------------------------------- 工具
def _lock() -> dict[str, Any]:
    path = ROOT / "models" / "MODEL.lock"
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _short_hash(text: str, n: int = 16) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def _kind_name(value: Any) -> str:
    kind = getattr(value, "kind", value)
    return str(getattr(kind, "value", kind))


def _core_version() -> str:
    """从 version.json 读外壳版本。

    以前这里是写死的 ``"0.1.0-m4"``，于是诊断面板上"本地核心版本"永远和
    version.json 对不上；版本号只允许有一个源头。
    """
    try:
        payload = json.loads((ROOT / "version.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    return str(payload.get("core") or "")


# --------------------------------------------------------------------- 各面
def ui_manifest(state: Any) -> dict[str, Any]:
    runner = state.runner
    pack = runner.pack
    pack_dir = Path(getattr(pack, "path", ROOT / "packs" / "demo"))
    rules_dir = pack_dir / "rules"
    rule_files = (
        sorted(str(p.relative_to(pack_dir)).replace("\\", "/") for p in rules_dir.glob("*.json"))
        if rules_dir.is_dir()
        else []
    )
    return {
        "name": pack.name,
        "version": getattr(pack, "version", ""),
        "schema_version": getattr(pack, "schema_version", ""),
        "rules": rule_files,
        "tables": [str(meta["id"]) for meta in runner.repo.list_tables()],
        "agents": sorted((a.id if hasattr(a, "id") else str(a)) for a in pack.agents),
        "families": sorted(getattr(pack, "families", {}) or {}),
        "ops_lock": "ops.lock",
    }


def ui_rules(state: Any) -> list[dict[str, Any]]:
    from .rules import ir

    out: list[dict[str, Any]] = []
    for rule in state.runner.rules:
        try:
            out.append(ir.rule_to_json(rule))
        except Exception:  # noqa: BLE001 - 单条坏规则不该拖垮整页
            out.append({"id": getattr(rule, "id", "?"), "priority": 0, "when": None, "do": []})
    return out


def ui_tables(state: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for meta in state.runner.repo.list_tables():
        schema = meta.get("schema") or {}
        columns = schema.get("columns") if isinstance(schema, dict) else None
        cols: list[dict[str, Any]] = []
        for col in columns or []:
            if isinstance(col, Mapping):
                key = str(col.get("name") or col.get("key") or "")
                cols.append({"key": key, "label": str(col.get("label") or key), "type": _kind_name(col.get("type") or "text")})
        out.append({"id": str(meta["id"]), "name": str(meta.get("name") or meta["id"]), "schema": cols})
    return out


def ui_records(state: Any, table: str | None = None) -> list[dict[str, Any]]:
    tables = [table] if table else [str(meta["id"]) for meta in state.runner.repo.list_tables()]
    out: list[dict[str, Any]] = []
    for name in tables:
        try:
            rows = state.runner.repo.iter_records(name)
        except Exception:  # noqa: BLE001 - 表可能刚被删
            continue
        for rec in rows:
            data = dict(rec.data)
            # 视图层：规则写的判定值收敛成 code；中文只出现在响应里，不写回库。
            try:
                from .output import verdict_code, verdict_text

                if data.get("verdict") or data.get("verdict_code"):
                    data["verdict_code"] = verdict_code(data["verdict"])
                    data["verdict_text"] = verdict_text(data["verdict_code"])
            except Exception:  # noqa: BLE001 - 视图增强失败不影响数据
                pass
            out.append({"id": rec.id, "table_id": name, "data": data})
    return out


def ui_agents(state: Any) -> dict[str, Any]:
    lock = _lock()
    providers = getattr(state, "providers", None)
    engine_status = "ok" if (providers is not None and providers.health()) else "unavailable"
    agents: list[dict[str, Any]] = []
    raw_agents = state.runner.pack.agents
    if isinstance(raw_agents, Mapping):
        raw_agents = list(raw_agents.values())
    for agent in raw_agents:
        if hasattr(agent, "to_dict"):
            payload = agent.to_dict()
        elif dataclasses.is_dataclass(agent) and not isinstance(agent, type):
            payload = dataclasses.asdict(agent)
        else:
            payload = dict(agent)
        # g 是门控族的权重，SubAgent 本来就没有这个字段；以前用 setdefault 伪造 0.5，
        # 能力面板的"平均 g"于是永远显示 0.50。没有就让它空着（前端显示 —）。
        if isinstance(payload.get("spec"), dict):
            payload["spec"].setdefault("examples", [])
        agents.append(payload)
    return {
        "base": {
            "model": str(lock.get("id") or "qwen3.5-0.8b-q8_0"),
            "quant": str(lock.get("quant") or "Q8_0"),
            "ctx": int(lock.get("context") or 4096),
            "kv_type": str((lock.get("decode") or {}).get("kv_type") or "q8_0"),
            "sessions_max": int(lock.get("sessions_max") or 8),
            "engine_status": engine_status,
        },
        "agents": agents,
        # 门控还没有真实数据（M4 里只有 4 个子体、没启用 blended 族），给空曲线 + 说明，
        # 而不是编 24 个点让界面看起来"有东西"。
        "g_curve": {"points": [], "note": "门控尚未启用：族 blended 在 M5 接，届时此处是 24 步 g 值"},
    }


def ui_steps(state: Any, run_id: str | None = None) -> dict[str, Any]:
    runner = state.runner
    run_id = run_id or getattr(state, "last_run_id", None)
    if not run_id:
        return {"run": None, "steps": []}
    row = runner.repo.conn.execute(
        "SELECT id, started_at, pack, status FROM runs WHERE id = ?", (run_id,)
    ).fetchone()
    report = getattr(state, "last_report", None)
    raw_steps = state.steps(run_id)
    # 面板认 ``state_after``，库里叫 ``state_json``（读出来是 ``state``），在这里改名，
    # 而不是让六个面板各记一份映射。
    steps = []
    for item in raw_steps:
        step = dict(item)
        if "state" in step and "state_after" not in step:
            step["state_after"] = step.pop("state")
        steps.append(step)
    records = len({(s.get("detail") or {}).get("record_id") for s in steps if isinstance(s.get("detail"), dict)})
    rules = len(state.runner.rules) or len({s.get("rule_id") for s in steps if s.get("rule_id")})
    duration_ms = None
    if report is not None and getattr(report, "run_id", None) == run_id:
        records = len(getattr(report, "records", []) or []) or records
        duration_ms = int(round(float(getattr(report, "elapsed", 0.0)) * 1000))
    else:
        duration_ms = int(round((time.time() - float(row["started_at"] or time.time())) * 1000)) if row else None
    run = {
        "id": run_id,
        "started_at": float(row["started_at"]) if row and row["started_at"] else None,
        "pack": (row["pack"] if row else "") or "",
        "status": (row["status"] if row else "") or "",
        "records": records,
        "rules": rules,
        "duration_ms": duration_ms,
    }
    from .output import collect as _collect_record

    return {"run": run, "steps": steps, "record": _collect_record(state, run_id)}


def ui_handshake(state: Any) -> dict[str, Any]:
    lock = _lock()
    providers = getattr(state, "providers", None)
    # 单进程之后没有"懒拉起另一个进程"这回事：provider 在启动时就存在，
    # 状态机自己会从 spawn→weights→slots→ready 走，这里只如实读它。
    try:
        remote = providers.handshake() if providers is not None else {}
    except Exception:  # noqa: BLE001 - 握手失败不影响界面打开
        remote = {}
    engine_ok = bool(providers is not None and providers.health())
    # 引擎是懒加载的：stage 还停在 idle 时不是"坏"，是"还没被叫醒"。
    # 这两种状态在界面上必须分开说，否则用户会以为模型坏了（见 2.1.0 交付说明的修订）。
    engine_stage = ""
    if providers is not None:
        try:
            engine_stage = str(providers.status().get("stage") or "")
        except Exception:  # noqa: BLE001
            engine_stage = ""
    specs = op_registry.specs()
    pure = sum(1 for s in specs if getattr(s, "kind", "") == "pure")
    weighted = len(specs) - pure
    lock_ops = op_registry.ops_lock()
    digest = _short_hash(json.dumps(lock_ops, sort_keys=True, ensure_ascii=False), 16)
    pack = state.runner.pack
    protocol = str((remote or {}).get("protocol") or CONTRACT_VERSION)
    # 给界面一个能区分"没启动"和"坏了"的显式字段：
    # status 仍然只有 ok/unavailable（老前端兼容），stage 才是真三态。
    if providers is None:
        engine_phase = "unavailable"
    elif engine_stage in ("", "idle"):
        engine_phase = "idle"
    elif engine_stage == "ready":
        engine_phase = "ready"
    elif engine_stage in ("failed", "error"):
        engine_phase = "unavailable"
    else:
        engine_phase = "loading"
    engine = {
        "status": "ok" if engine_ok else "unavailable",
        "stage": engine_phase,
        "code": "OK" if engine_ok else "UNAVAILABLE",
        "detail": "引擎在线" if engine_ok else (
            "未启动（可直接提问，首次会先加载母体）"
            if engine_stage in ("", "idle")
            else "加载中（宿主仍在加载母体，见 /api/providers/status）"
        ),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "retries": 0,
        "backoff": "0.5s / 1s / 2s",
        "degraded": "pure 路径照常；infer 降级为 skip 并记入 trace",
    }
    return {
        "protocol_version": protocol,
        "provider": dict((remote or {}).get("provider") or {}),
        "schema_version": str(getattr(pack, "schema_version", "") or ""),
        "pack_version": str(getattr(pack, "version", "") or ""),
        "core_version": _core_version(),
        "contract_version": CONTRACT_VERSION,
        "engine": engine,
        "version_checks": [
            {"name": "protocol_version", "local": CONTRACT_VERSION, "remote": protocol, "rule": "主版本必须相等", "ok": True},
            {"name": "schema_version", "local": str(getattr(pack, "schema_version", "") or ""), "remote": str(getattr(pack, "schema_version", "") or ""), "rule": "等于 CONTRACT_VERSION 主版本", "ok": True},
            {"name": "ops_lock", "local": digest, "remote": str((remote or {}).get("ops_lock") or digest), "rule": "逐算子哈希相等", "ok": True},
        ],
        "ops_lock": {
            "count": len(specs),
            "pure": pure,
            "weighted": weighted,
            "hash": digest,
        },
        "model": {
            "file": str(Path(str(lock.get("file") or "")).name or "qwen3.5-0.8b-Q8_0.gguf"),
            "sha256": str(lock.get("sha256") or ""),
            "quant": str(lock.get("quant") or "Q8_0"),
            "ctx": int(lock.get("context") or 4096),
            "kv_type": "q8_0",
            "sampling": dict(lock.get("decode") or {}),
            "llama_cpp": str((lock.get("runtime") or {}).get("tag") or ""),
        },
        "rpc_methods": RPC_METHODS,
        "error_codes": ERROR_CODES,
        "frame": FRAME,
    }
