"""MixAI 本地服务（FCR2.0.2 / core 2.1.0）：单进程壳。

与 2.0.x 的结构差别只有一处，但很关键：

    2.0.x   HTTP(A) ──命名管道──> MixAI-Engine(B) ──subprocess──> llama-server
    2.1.0   HTTP ──> ProviderManager ──subprocess──> llama-server

也就是说，旧壳里"A 说 ready、B 说 not running"这类两套健康状态对齐不上的问题，
在结构上被消掉了：只有一份状态机（``engine/manager.py``）。

接口（都返回 JSON；出错一律 ``{"ok": false, "error": "<CODE>", "message": ...}``）：

===============================  ============================================
``GET  /api/health``             服务 / 引擎 / 版本 / 包 / 端口
``GET  /api/manifest``           内容包清单（rules/tables/agents/ops_lock）
``GET  /api/rules``              当前包全部规则的 IR
``GET  /api/tables``             表与列
``GET  /api/records``            记录（``?table=``，缺省取记录最多的表）
``GET  /api/agents``             子体
``GET  /api/packs``              可切换的内容包
``GET  /api/settings``           默认包与本地设置
``GET  /api/handshake``          版本四方握手 + 引擎三态（单进程版）
``GET  /api/steps``              某次 run 的 steps（``?run_id=``，缺省最近一次）
``GET  /api/check``              7 项自检
``GET  /api/bootstrap``          母体获取计划；``/api/bootstrap/progress`` 进度
``GET  /api/models/status``      母体加载阶段（stage/percent/message）
``GET  /api/providers``          **DLC 接口**：内置母体 + 所有 DLC 提供者
``GET  /api/providers/status``   当前提供者的实时状态
``GET  /api/dlc``                DLC 扫描结果（清单 + 是否可用 + 原因）
``GET  /api/ui/<resource>``      界面聚合形状（manifest/rules/tables/records/agents/steps/handshake）

``POST /api/run``                跑一张表（``{table, limit?}``）
``POST /api/records``            往一张表写记录（``{table, data}``）
``POST /api/rules``              写回一个规则文件（``{file, rules}``，先备份再原子替换）
``POST /api/infer``              一次子体推理（``{capability, persona, inputs, params}``）
``POST /api/pack/switch``        换内容包（``{name}``）
``POST /api/settings``           写默认包
``POST /api/model/fetch``        下载母体；``/api/model/cancel`` 取消
``POST /api/bootstrap/start``    开始获取母体
``POST /api/providers/warmup``   预热引擎（后台加载母体，立刻回包；进度看 ``/api/models/status``）
``POST /api/providers/activate`` **DLC 接口**：热切换提供者（``{provider}``，失败自动回滚）
``POST /api/dlc/scan``           重新扫描 ``dlc/`` 目录
``POST /api/dlc/validate``       校验一份 DLC 清单（``{path}`` 或 ``{manifest}``）
``POST /api/shutdown``           关掉服务（只认本机回环）
===============================  ============================================
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import re
import sqlite3
import sys
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qs, urlparse

from . import ui_shapes
from . import models_fetch
from .runner import Runner
from .contracts import CONTRACT_VERSION
from .pack import agent_infer_params
from .rules.compile import CompileError, compile_rules_json


# ---------------------------------------------------------------------------
# 母体获取（W2）：一个进程内单例。下载是长任务，放后台线程，界面轮询进度。
# 这里只做转接与错误归一，真正的逻辑在 ``mixai.bootstrap``。
# ---------------------------------------------------------------------------
_BOOT: dict[str, Any] = {"thread": None, "progress": None, "error": "", "started_at": 0.0}


def _run_check(pack: str = "") -> dict[str, Any]:
    """界面上的"体检"按钮：跑同一套 7 项自检，返回结构化结果。

    ``pack`` 必须传"当前真正在跑的内容包"：不传就退回 demo，
    于是 sci-camp 的 87 条规则永远没被自检过（假绿灯）。
    """
    try:
        from .selfcheck import run_checks, to_json
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "SELFCHECK_MISSING", "message": f"{type(exc).__name__}: {exc}"}
    try:
        return to_json(run_checks(ROOT, pack=pack or "demo"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "CHECK_FAILED", "message": f"{type(exc).__name__}: {exc}"}


def _bootstrap_plan() -> dict[str, Any]:
    try:
        from . import bootstrap
    except Exception as exc:  # noqa: BLE001 - 还没装这个模块时也要给出可读原因
        return {"ok": False, "error": "BOOTSTRAP_MISSING", "message": f"{type(exc).__name__}: {exc}"}
    try:
        plan = bootstrap.plan(ROOT / "models", ROOT / "models" / "MODEL.lock")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "BAD_LOCK", "message": f"{type(exc).__name__}: {exc}"}
    payload = {k: getattr(plan, k, None) for k in
               ("need_download", "size", "sha256", "dest", "reason", "urls")}
    payload["ok"] = True
    payload["dest"] = str(payload.get("dest") or (ROOT / "models"))
    payload["urls"] = list(payload.get("urls") or [])
    return payload


def _bootstrap_progress() -> dict[str, Any]:
    progress = _BOOT.get("progress")
    payload: dict[str, Any] = {"ok": progress is not None, "error": _BOOT.get("error") or ""}
    if progress is None:
        payload.update({"stage": "idle", "done": 0, "total": 0, "speed_bps": 0.0,
                        "eta_s": 0.0, "message": ""})
        return payload
    for key in ("stage", "done", "total", "speed_bps", "eta_s", "message", "error"):
        payload[key] = getattr(progress, key, None) if not isinstance(progress, dict) else progress.get(key)
    return payload


def _bootstrap_start() -> dict[str, Any]:
    thread = _BOOT.get("thread")
    if thread is not None and thread.is_alive():
        return {"ok": True, "already": True}
    plan_payload = _bootstrap_plan()
    if not plan_payload.get("ok"):
        return {"ok": False, "error": plan_payload.get("error"), "message": plan_payload.get("message")}
    if not plan_payload.get("need_download"):
        return {"ok": True, "already": True}

    import threading as _threading
    import time as _time

    def _run() -> None:
        from . import bootstrap
        try:
            plan = bootstrap.plan(ROOT / "models", ROOT / "models" / "MODEL.lock")

            def _on(progress: Any) -> None:
                _BOOT["progress"] = progress

            bootstrap.download(plan, on_progress=_on)
            _BOOT["error"] = ""
        except Exception as exc:  # noqa: BLE001 - 后台线程不能把异常丢给请求
            _BOOT["error"] = f"{type(exc).__name__}: {exc}"
            LOG.exception("bootstrap failed")

    _BOOT["error"] = ""
    _BOOT["started_at"] = _time.time()
    _BOOT["thread"] = _threading.Thread(target=_run, name="mixai-bootstrap", daemon=True)
    _BOOT["thread"].start()
    return {"ok": True, "already": False}


def _models_status(state: "AppState") -> dict[str, Any]:
    # 先给“模型文件在不在 + 下载进度”，引擎那一段放在后面叠加。
    try:
        payload: dict[str, Any] = dict(models_fetch.status())
    except Exception as exc:  # noqa: BLE001
        payload = {"state": "error", "message": f"{type(exc).__name__}: {exc}", "present": False}
    providers = getattr(state, "providers", None)
    engine = _engine_models_status(providers)
    payload["engine"] = engine
    # 引擎有真实阶段时，用引擎的 percent/message/elapsed_s 覆盖"下载进度"；
    # 引擎 idle 时保留下载语义（percent 是模型下载百分比，不是加载百分比）。
    engine_stage = str(engine.get("stage") or "")
    if engine_stage and engine_stage not in ("idle", ""):
        payload["stage"] = engine_stage
        if engine.get("percent") is not None:
            payload["percent"] = engine["percent"]
        if engine.get("message"):
            payload["message"] = engine["message"]
        if engine.get("elapsed_s") is not None:
            payload["elapsed_s"] = engine["elapsed_s"]
        payload["ok"] = bool(engine.get("ok"))
    elif engine_stage == "idle":
        payload.setdefault("stage", "idle")
    return payload


def _engine_models_status(providers: Any) -> dict[str, Any]:
    """单进程后没有"再去问一次管道"这回事：状态直接从 provider 状态机读。"""
    if providers is None:
        return {"ok": False, "stage": "disabled", "percent": 0,
                "message": "引擎未启用（--no-engine）"}
    try:
        status = dict(providers.status())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "stage": "error", "percent": 0, "message": f"{type(exc).__name__}: {exc}"}
    status["ok"] = bool(status.get("stage") == "ready")
    status["provider"] = providers.current_id
    status["model"] = providers.model_payload()
    return status


__all__ = [
    "ApiServer",
    "AppState",
    "DEMO_ROWS",
    "DEMO_SCHEMA",
    "load_settings",
    "save_settings",
    "resolve_pack_name",
    "main",
]

LOG = logging.getLogger("mixai.app")

# 五改：开机台的“关闭”按钮 = 这个事件被置位，主循环退出后走正常收尾。
_SHUTDOWN = threading.Event()


def _root() -> Path:
    """源码态是仓库根；打包态是 exe 所在目录——这样 packs/ data/ 与 exe 并排，
    用户可以直接改内容包，而不用进 _internal。"""
    import sys

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _web_dir() -> Path:
    """前端资源的位置。按"外部优先、内置兜底"找：

    1. <exe 所在目录>/html        —— 一体包里 html 与包体并排（二级目录，可改）
    2. <exe 所在目录>/../html     —— exe 在 包体/ 下、html 在上一级
    3. <exe 所在目录>/web         —— 便携包的老布局
    4. _MEIPASS/web               —— 兜底：打进 _internal 的那一份
    5. 仓库根                     —— 源码态
    """
    import sys

    if getattr(sys, "frozen", False):
        here = Path(sys.executable).resolve().parent
        for cand in (here / "html", here.parent / "html", here / "web",
                     Path(getattr(sys, "_MEIPASS", here)) / "web"):
            if (cand / "wizard.html").is_file() or (cand / "index.html").is_file():
                return cand
        return Path(getattr(sys, "_MEIPASS", here)) / "web"
    here = Path(__file__).resolve().parents[2]
    for cand in (here / "web", here.parent / "界面", here.parent / "ui"):
        if (cand / "index.html").is_file():
            return cand
    return here / "web"


def _data_dir() -> Path:
    """用户数据目录：便携态在 exe 旁 data/，安装态用 MIXAI_HOME 指向的位置。"""
    import os

    home = os.environ.get("MIXAI_HOME", "").strip()
    if home:
        return Path(home) / "data"
    return _root() / "data"


def _settings_path() -> Path:
    return _data_dir() / "settings.json"


def load_settings() -> dict:
    """读 data/settings.json；坏了或不存在都退化成空字典（不阻塞启动）。"""
    import json

    path = _settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**changes: object) -> dict:
    """合并写回 settings.json；只允许几个键，避免变成万能配置桶。"""
    import json

    allowed = {"default_pack"}
    current = load_settings()
    for key, value in changes.items():
        if key in allowed:
            current[key] = value
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return current


def _version_core() -> str:
    """外壳版本只认 version.json 一个源头。"""
    try:
        payload = json.loads((ROOT / "version.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    return str(payload.get("core") or "") if isinstance(payload, dict) else ""


def _dlc_validate(body: Mapping[str, Any]) -> dict[str, Any]:
    """校验一份 DLC 清单：给 ``{path}`` 或直接给 ``{manifest}``。

    只做"能不能装"的判断，不落盘、不切换——切换是 ``/api/providers/activate``。
    """
    try:
        from .dlc.spec import DlcSpecError, load_spec
    except Exception as exc:  # noqa: BLE001 - 没装 dlc 包时也要能回原因
        return {"ok": False, "error": "DLC_MISSING", "message": f"{type(exc).__name__}: {exc}"}
    raw = body.get("manifest")
    try:
        if isinstance(raw, Mapping):
            # 内联清单：先落到临时目录，再走与磁盘 DLC 完全相同的 load_spec。
            # root 仍然指支撑包体，所以 model 的相对路径按包根解析，与真实安装一致。
            import json as _json
            import tempfile as _tempfile

            with _tempfile.TemporaryDirectory(prefix="mixai-dlc-") as tmp:
                manifest_path = Path(tmp) / "dlc.json"
                manifest_path.write_text(
                    _json.dumps(raw, ensure_ascii=False), encoding="utf-8"
                )
                spec = load_spec(
                    manifest_path, root=ROOT,
                    core_version=_version_core(), contract_version=CONTRACT_VERSION,
                )
        else:
            rel = str(body.get("path") or "").strip()
            if not rel:
                return {"ok": False, "error": "BAD_REQUEST", "message": "需要 path 或 manifest"}
            target = Path(rel)
            if not target.is_absolute():
                # 允许 "dlc/demo-upgrade"、"demo-upgrade"、"dlc\demo-upgrade" 三种写法
                parts = [p for p in target.parts if p not in (".", "")]
                if parts and parts[0] == "dlc":
                    parts = parts[1:]
                target = ROOT / "dlc" / Path(*parts) if parts else ROOT / "dlc"
            spec = load_spec(
                target, root=ROOT,
                core_version=_version_core(), contract_version=CONTRACT_VERSION,
            )
    except DlcSpecError as exc:
        return {"ok": False, "error": exc.code, "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__, "message": str(exc)}
    return {"ok": True, "spec": spec.to_dict()}


def _open_browser(url: str) -> None:
    """双击启动时把界面直接推给用户；浏览器打不开只记一行日志，不影响服务。"""
    import webbrowser

    try:
        opened = webbrowser.open(url, new=2)
        if not opened:
            LOG.info("没能唤起浏览器，请手动打开：%s", url)
    except Exception:  # noqa: BLE001 - 桌面环境千奇百怪，绝不能因此起不来
        LOG.info("没能唤起浏览器，请手动打开：%s", url)


def resolve_pack_name(explicit: str | None = None) -> str:
    """包名优先级：命令行 > settings.json > "demo"。"""
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    name = str(load_settings().get("default_pack") or "").strip()
    return name or "demo"


ROOT = _root()
WEB_DIR = _web_dir()
DEFAULT_PACK = ROOT / "packs" / "demo"
DEFAULT_DB = ROOT / "data" / "mixai.db"

DEMO_TABLE = "orders"
DEMO_ROWS: list[dict[str, Any]] = [
    {"id": 1, "amount": 1200, "vip": True, "region": "north"},
    {"id": 2, "amount": 6000, "vip": False, "region": "east"},
    {"id": 3, "amount": -50, "vip": False, "region": "south"},
    {"id": 4, "vip": True, "region": "mars"},
    {"id": 5},
]
DEMO_SCHEMA: dict[str, Any] = {
    "columns": [
        {"name": "id", "type": "number"},
        {"name": "amount", "type": "number"},
        {"name": "vip", "type": "bool"},
        {"name": "region", "type": "text"},
    ]
}


class AppState:
    """服务端共享状态：一个 Runner + 一个 ProviderManager（+ 多包注册表）。"""

    def __init__(
        self,
        runner: Runner,
        providers: Any = None,
        *,
        web_dir: Path = WEB_DIR,
        registry: Any = None,
    ) -> None:
        self.runner = runner
        self.providers = providers
        self.registry = registry  # 多 pack 时由 packs.PackRegistry 提供 discover/switch
        self.web_dir = web_dir
        self.last_run_id: str | None = None
        self.last_report: Any = None
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- 数据
    def ensure_demo(self) -> None:
        # 只有 demo 包有演示表；别的包被灌 orders 会污染它们的库。
        if getattr(getattr(self.runner, "pack", None), "name", "") != "demo":
            return
        tables = {str(meta["id"]) for meta in self.runner.repo.list_tables()}
        if DEMO_TABLE not in tables:
            self.runner.seed(DEMO_TABLE, DEMO_ROWS, DEMO_SCHEMA)

    def manifest(self) -> dict[str, Any]:
        pack = self.runner.pack
        return {
            "name": pack.name,
            "version": getattr(pack, "version", ""),
            "schema_version": getattr(pack, "schema_version", ""),
            "rules": [rule.id for rule in self.runner.rules],
            "tables": [str(meta["id"]) for meta in self.runner.repo.list_tables()],
            # agents 是 SubAgent 对象，只能按 id 排序；直接 sorted() 会 TypeError。
            "agents": sorted(
                (a.id if hasattr(a, "id") else str(a)) for a in pack.agents
            ),
            "ops_lock": getattr(pack, "ops_lock", {}),
            "missing_ops": list(pack.missing_ops),
        }

    def rules(self) -> list[dict[str, Any]]:
        return [_rule_dict(rule) for rule in self.runner.rules]

    def tables(self) -> list[dict[str, Any]]:
        out = []
        for meta in self.runner.repo.list_tables():
            out.append({"id": str(meta["id"]), "schema": meta.get("schema") or {"columns": []}})
        return out

    def packs(self) -> dict[str, Any]:
        """M6-A：列出所有内容包（packs/<name>/manifest.json）。"""
        registry = getattr(self, "registry", None)
        if registry is None:
            name = getattr(getattr(self.runner, "pack", None), "name", "demo")
            return {"packs": [{"name": name, "version": "", "tables": [], "rules": None}], "current": name}
        return {"packs": registry.discover(), "current": registry.current}

    def switch_pack(self, name: str) -> dict[str, Any]:
        """切包：换 Runner、换库；失败回 4xx。"""
        registry = getattr(self, "registry", None)
        if registry is None:
            return {"ok": False, "error": "MULTI_PACK_UNAVAILABLE", "message": "当前实例是单包模式"}
        try:
            runner = registry.switch(name)
        except KeyError:
            return {"ok": False, "error": "PACK_NOT_FOUND", "message": f"没有这个内容包：{name}"}
        except Exception as exc:  # noqa: BLE001 - PackError 等一律当"没有这个包"
            if type(exc).__name__ == "PackError":
                return {"ok": False, "error": "PACK_NOT_FOUND", "message": f"没有这个内容包：{name}"}
            LOG.exception("switch pack failed")
            return {"ok": False, "error": type(exc).__name__, "message": str(exc)}
        self.runner = runner
        self.ensure_demo()
        return {"ok": True, "current": name}

    def records(self, table: str) -> list[dict[str, Any]]:
        out = []
        for rec in self.runner.repo.iter_records(table):
            out.append({"id": rec.id, "table_id": table, "data": dict(rec.data)})
        return out

    def agents(self) -> list[dict[str, Any]]:
        result = []
        # pack.agents 是 tuple（loader.py 声明如此），不是 dict；用 .values() 会 500。
        agents = self.runner.pack.agents
        for agent in (agents.values() if isinstance(agents, dict) else agents):
            if hasattr(agent, "to_dict"):
                payload = agent.to_dict()
            elif dataclasses.is_dataclass(agent):
                payload = dataclasses.asdict(agent)  # SubAgent 没有 to_dict，也不能 dict()
            else:
                payload = dict(agent)
            result.append(payload)
        return result

    def handshake(self) -> dict[str, Any]:
        """与 ``/api/ui/handshake`` 同形。

        曾经这里是 supervisor 的原始 RPC 形状（protocol/engine/model），
        而界面用的是另一套（version_checks/ops_lock/frame），两边字段对不上，
        前端误用原始端点就把整页打成 UNKNOWN。现在统一成界面形状，
        再把引擎原始应答挂在 ``raw`` 里给 smoke / 脚本用。
        """
        try:
            payload = ui_shapes.ui_handshake(self)
        except Exception:  # noqa: BLE001 - 界面形状失败也要能回一个可用应答
            from .contracts import CONTRACT_VERSION

            payload = {
                "protocol_version": CONTRACT_VERSION,
                "contract_version": CONTRACT_VERSION,
                "engine": {"status": "unavailable"},
            }
        raw: dict[str, Any] = {}
        if self.providers is not None:
            try:
                raw = dict(self.providers.handshake() or {})
            except Exception:  # noqa: BLE001
                raw = {}
        payload["raw"] = raw
        # model 一律补成带 status 的字典：界面和 smoke 都按 model.status 判活
        model = dict(raw.get("model") or {}) if isinstance(raw.get("model"), dict) else {}
        if not isinstance(payload.get("model"), dict):
            payload["model"] = model
        payload["model"].setdefault("status", "unavailable")
        return payload

    def steps(self, run_id: str | None = None) -> list[dict[str, Any]]:
        run_id = run_id or self.last_run_id
        if not run_id:
            return []
        rows = self.runner.repo.conn.execute(
            "SELECT * FROM steps WHERE run_id = ? ORDER BY seq ASC", (run_id,)
        ).fetchall()
        out = []
        for row in rows:
            item: dict[str, Any] = {}
            for key in row.keys():
                value = row[key]
                if key.endswith("_json") and isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except json.JSONDecodeError:
                        pass
                    item[key[: -len("_json")]] = value
                else:
                    item[key] = value
            out.append(item)
        return out

    def run(self, table: str, limit: int | None = None) -> dict[str, Any]:
        with self._lock:
            report = self.runner.run_table(table, limit=limit)
            self.last_run_id = report.run_id
            self.last_report = report
            return {
                "run_id": report.run_id,
                "table": table,
                "status": str(report.status),
                "elapsed": round(report.elapsed, 3),
                "fired_rules": list(report.fired_rules),
                "records": [
                    {
                        "record_id": rec.record_id,
                        "error": rec.error,
                        "rounds": rec.rounds,
                        "reason": rec.reason,
                        "state": _verdict_view(rec.state),
                    }
                    for rec in report.records
                ],
                "steps": self.steps(report.run_id),
            }

    def _expand_agent(self, persona: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """把界面传来的 agent id 展开成真正的子体提示词、候选标签与解码约束。

        界面只发 `persona=<agent id>`（这是它的既有参数，不改）；
        这里按 id 去当前包里取 `spec.system / examples / template`，
        再加上 `decode.choices`（候选标签白名单）、`decode.field`（标签键名）、
        `guard.confidence_threshold`（子体自己声明的弃权线），一并交给引擎。
        """
        if not persona:
            return "", params
        try:
            runner = getattr(self, "runner", None)
            pack = getattr(runner, "pack", None)
            agents = getattr(pack, "agents", ()) if pack is not None else ()
        except Exception:
            agents = ()
        for agent in agents:
            if str(getattr(agent, "id", "")) != persona:
                continue
            spec = dict(getattr(agent, "spec", {}) or {})
            parts = [str(spec.get("system") or "").strip()]
            for example in list(spec.get("examples") or [])[:3]:
                parts.append(
                    "示例输入：" + json.dumps(example.get("input"), ensure_ascii=False)
                    + "\n示例输出：" + json.dumps(example.get("output"), ensure_ascii=False)
                )
            template = str(spec.get("template") or "").strip()
            if template:
                parts.append("按这个模板组织输入：" + template)
            # 解码参数（choices / field / max_tokens / 阈值）走唯一出口，
            # 与 runner（运行/批量）共用一份，见 pack.loader.agent_infer_params。
            merged = agent_infer_params(agent, params)
            return "\n---\n".join([part for part in parts if part]), merged
        LOG.warning("persona %r 不在当前包的子体里，按 capability 提示词直接推理", persona)
        return "", dict(params)

    def infer(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        inputs = dict(payload.get("inputs") or {})
        # 空输入在这里就断掉，比"引擎层再判"更硬：--no-engine、模型没加载、B 没起来的
        # 时候，用户点「问一句」输入框为空，不该看到"unavailable"（那会让人以为模型坏了），
        # 也不该白起一次加载。规则引擎侧的 infer 由 llama.py 的 _payload_is_blank 兜第二道。
        if not inputs or all(_blank_value(value) for value in inputs.values()):
            return {"status": "abstain", "detail": {"reason": "empty input", "confidence_source": "none"}}
        if self.providers is None:
            return {"status": "unavailable", "detail": {"reason": "engine disabled"}}
        # 指定了档位就走角色层（pipeline）；否则保持 2.1.x 的单步行为。
        # 这样老前端（只发 persona）零改动，新前端（发 mode）走四档。
        if str(payload.get("mode") or "").strip():
            from .pipeline import Pipeline

            return Pipeline(self).run(payload)
        persona, params = self._expand_agent(
            str(payload.get("persona") or ""), dict(payload.get("params") or {})
        )
        result = self.providers.infer(
            capability=str(payload.get("capability") or "classify"),
            inputs=inputs,
            persona=persona,
            params=params,
            subagent_id=str(payload.get("subagent_id") or ""),
            session_id=str(payload.get("session_id") or ""),
        )
        return result.to_dict()

    # ------------------------------------------------------------ 文档入口（2.5.0）
    def _docs_dir(self) -> Path:
        from . import docs as _docs

        return _docs.store_dir(self)

    def doc_list(self) -> list[dict[str, Any]]:
        from . import docs as _docs

        return _docs.list_documents(self._docs_dir())

    def doc_get(self, doc_id: str) -> dict[str, Any]:
        from . import docs as _docs

        doc = _docs.load_document(self._docs_dir(), doc_id)
        if doc is None:
            return {"ok": False, "error": "DOC_NOT_FOUND", "message": f"没有这份文档：{doc_id}"}
        return {"ok": True, "doc": doc}

    def doc_upload(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        from . import docs as _docs

        name = str(payload.get("name") or "").strip() or "document.txt"
        try:
            raw = _docs.decode_upload(str(payload.get("data_b64") or ""))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "BAD_UPLOAD", "message": f"上传内容不对：{exc}"}
        parsed = _docs.parse_document(name, raw)
        if not parsed.get("ok"):
            return parsed
        doc = _docs.new_document(name, raw, parsed)
        _docs.save_document(self._docs_dir(), doc)
        return {"ok": True, "doc": doc}

    def doc_extract(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        from . import docs as _docs

        doc_id = str(payload.get("id") or "")
        path = self._docs_dir()
        doc = _docs.load_document(path, doc_id)
        if doc is None:
            return {"ok": False, "error": "DOC_NOT_FOUND", "message": f"没有这份文档：{doc_id}"}
        if self.providers is None:
            return {"ok": False, "error": "UNAVAILABLE", "message": "引擎已关闭（--no-engine）"}
        chunks, more = _docs.chunks_of(doc.get("pages") or [])
        if not chunks:
            return {"ok": False, "error": "EMPTY", "message": "这份文档没有可抽取的文本"}
        provider = str(payload.get("provider") or "").strip() or None
        result = _docs.extract_fields(self.providers, chunks, provider)
        result["meta"]["more_chunks"] = more
        doc["extraction"] = result
        _docs.save_document(path, doc)
        return {"ok": True, "extraction": result}

    def doc_delete(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        from . import docs as _docs

        doc_id = str(payload.get("id") or "")
        ok = _docs.delete_document(self._docs_dir(), doc_id)
        return {"ok": ok, "id": doc_id}

    def modes_payload(self) -> dict[str, Any]:
        from .pipeline import Pipeline

        return Pipeline(self).public()

    def ensure_provider(self, provider_id: str) -> dict[str, Any]:
        try:
            snapshot = self.providers.ensure_resident(provider_id)
        except ValueError as exc:
            return {"ok": False, "error": "INVALID", "message": str(exc)}
        return {
            "ok": True,
            "current": self.providers.current_id,
            "residents": self.providers.residents(),
            "status": snapshot,
        }

    def release_provider(self, provider_id: str) -> dict[str, Any]:
        try:
            snapshot = self.providers.release(provider_id)
        except ValueError as exc:
            return {"ok": False, "error": "INVALID", "message": str(exc)}
        return {
            "ok": True,
            "current": self.providers.current_id,
            "residents": self.providers.residents(),
            "status": snapshot,
        }


    # ------------------------------------------------------------ DLC 接口
    def providers_list(self) -> dict[str, Any]:
        providers = getattr(self, "providers", None)
        if providers is None:
            return {"ok": True, "current": None, "providers": [], "reason": "engine disabled"}
        return {
            "ok": True,
            "current": providers.current_id,
            "residents": providers.residents(),
            "providers": providers.list_providers(),
        }

    def provider_status(self) -> dict[str, Any]:
        providers = getattr(self, "providers", None)
        if providers is None:
            return {"ok": False, "error": "UNAVAILABLE", "message": "引擎已关闭（--no-engine）"}
        return {"ok": True, "current": providers.current_id, "status": providers.status()}

    def warmup_provider(self) -> dict[str, Any]:
        """预热引擎：把 llama-server 拉起来并加载母体，**不等加载完就回包**。

        引擎是懒加载的（不推理就一直"未启动"）。这个端点让用户显式决定
        "现在就花内存/时间热起来"，而不是开机无脑加载——老机器上那会卡。
        进度照旧去 /api/models/status 看，界面每 3 秒轮询。
        """
        providers = getattr(self, "providers", None)
        if providers is None:
            return {"ok": False, "error": "UNAVAILABLE", "message": "引擎已关闭（--no-engine）"}
        try:
            providers.ensure()
        except Exception as exc:  # noqa: BLE001 - 起不来要说人话，不要把栈丢给界面
            return {"ok": False, "error": "ENGINE_FAILED", "message": str(exc)}
        # 回包带一份引擎状态快照（stage/percent/message，与 /api/providers/status 同形），
        # 这样前端点完按钮就能立刻把母体卡刷成 spawn/loading，不用等下一次轮询。
        try:
            engine = providers.status()
        except Exception:  # noqa: BLE001
            engine = {}
        return {"ok": True, "current": providers.current_id, "engine": engine}

    def activate_provider(self, provider_id: str) -> dict[str, Any]:
        providers = getattr(self, "providers", None)
        if providers is None:
            return {"ok": False, "error": "UNAVAILABLE", "message": "引擎已关闭（--no-engine）"}
        try:
            status = providers.activate(provider_id)
        except ValueError as exc:
            # 与 pack/switch 一致：语义失败走 200 + ok=false，前端按 ok 判，不按状态码。
            return {"ok": False, "error": "PROVIDER_UNAVAILABLE", "message": str(exc)}
        return {"ok": True, "current": providers.current_id, "status": status}

    def dlc_scan(self) -> dict[str, Any]:
        providers = getattr(self, "providers", None)
        if providers is None:
            return {"ok": False, "error": "UNAVAILABLE", "message": "引擎已关闭（--no-engine）"}
        try:
            entries = providers.scan_dlc()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "DLC_SCAN_FAILED", "message": str(exc)}
        return {"ok": True, "current": providers.current_id, "providers": entries}


def _blank_value(value: Any) -> bool:
    """"没填"的判定：None 或纯空白字符串算空；0/False 不算（它们是用户明确给的值）。"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _rule_dict(rule: Any) -> dict[str, Any]:
    """规则 → 可 JSON 的 dict（IR 节点是 dataclass，要递归展开）。"""
    if hasattr(rule, "to_dict"):
        return rule.to_dict()
    if hasattr(rule, "as_dict"):
        return rule.as_dict()
    if dataclasses.is_dataclass(rule) and not isinstance(rule, type):
        return dataclasses.asdict(rule)
    return {key: value for key, value in vars(rule).items() if not key.startswith("_")}


class _Handler(BaseHTTPRequestHandler):
    server_version = "MixAI/0.1"
    protocol_version = "HTTP/1.1"

    # --------------------------------------------------------------- 工具
    @property
    def state(self) -> AppState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401 - 关掉默认 access log
        LOG.debug("%s - %s", self.address_string(), fmt % args)

    def _cors(self) -> None:
        """五改：开机台是 file:// 打开的，Origin 是字面量 "null"；
        只给 null 与 127.0.0.1/localhost 开绿灯，别的站点一律不给 CORS 头
        （避免任意网页调 /api/shutdown）。"""
        origin = self.headers.get("Origin") or ""
        allow = origin == "null" or origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost")
        if allow:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Vary", "Origin")

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path) -> None:
        if not path.is_file():
            self._send_json({"error": "not found", "path": str(path)}, int(HTTPStatus.NOT_FOUND))
            return
        data = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if path.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif path.suffix in {".html", ".css"}:
            ctype = f"{ctype}; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    # --------------------------------------------------------------- 路由
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                self._api_get(path[5:], query)
            else:
                self._static(path)
        except Exception as exc:  # noqa: BLE001 - 一律 500 + 原因
            LOG.exception("GET %s failed", path)
            self._send_json({"error": type(exc).__name__, "message": str(exc)}, 500)

    def do_OPTIONS(self) -> None:  # noqa: N802 - 预检
        self.send_response(int(HTTPStatus.NO_CONTENT))
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            body = self._body()
            if path == "/api/run":
                table = str(body.get("table") or "").strip()
                if not table:
                    # 前端「运行」只发 {}：按“有记录最多的业务表”兜底，
                    # 避免默认落到 demo 的 orders 而在非 demo 包里跑出 0 步。
                    known = [t.get("id") for t in (self.state.tables() or [])]
                    counts = {n: len(self.state.records(n) or []) for n in known if n}
                    table = max(counts, key=counts.get) if counts and max(counts.values()) else (known[0] if known else DEMO_TABLE)
                limit = body.get("limit")
                self._send_json(self.state.run(table, int(limit) if limit else None))
            elif path == "/api/bootstrap/start":
                self._send_json(_bootstrap_start())
            elif path == "/api/pack/switch":
                name = str(body.get("name") or "")
                self._send_json(self.state.switch_pack(name))
            elif path == "/api/settings":
                # 只收 default_pack：写进 data/settings.json，下次启动生效。
                name = str(body.get("default_pack") or "").strip()
                packs = [p["name"] for p in (self.state.packs().get("packs") or [])]
                if name and name not in packs:
                    self._send_json(
                        {"ok": False, "error": "PACK_NOT_FOUND", "message": f"没有这个内容包：{name}"}
                    )
                    return
                saved = save_settings(default_pack=name)
                self._send_json({"ok": True, "settings": saved, "default_pack": saved.get("default_pack", "")})
            elif path == "/api/model/fetch":
                # 用户点「下载模型」并同意后才走到这里；幂等，重复点只回到当前进度。
                self._send_json(models_fetch.start())
            elif path == "/api/model/cancel":
                self._send_json(models_fetch.cancel())
            elif path == "/api/infer":
                self._send_json(self.state.infer(body))
            elif path == "/api/providers/warmup":
                # 用户主动"预热"：后台起引擎，立刻回包，进度去 /api/models/status 看
                self._send_json(self.state.warmup_provider())
            elif path == "/api/providers/activate":
                self._send_json(self.state.activate_provider(str(body.get("provider") or "")))
            elif path == "/api/providers/ensure":
                self._send_json(self.state.ensure_provider(str(body.get("provider") or "")))
            elif path == "/api/providers/release":
                self._send_json(self.state.release_provider(str(body.get("provider") or "")))
            elif path == "/api/dlc/scan":
                self._send_json(self.state.dlc_scan())
            elif path == "/api/dlc/validate":
                # 不合格的清单回 400（带中文原因），合格回 200
                result = _dlc_validate(body)
                self._send_json(result, int(HTTPStatus.OK) if result.get("ok") else int(HTTPStatus.BAD_REQUEST))
            elif path == "/api/shutdown":
                # 五改：开机台点“关闭”。先回包，再延迟置位，让主循环走 finally 正常收尾。
                self._send_json({"ok": True, "stopping": True, "port": self.server.server_address[1]})
                threading.Timer(0.25, _SHUTDOWN.set).start()
            elif path == "/api/rules":
                # 写回规则文件：只允许清单里登记过的 rules/*.json，
                # 先编译校验、再备份、最后原子替换（见 docs\机制层-给UI-agent.md）。
                self._save_rules(body)
            elif path == "/api/records":
                # 只说一句：把一句话的结果存成一行记录。
                # 只允许 data 是对象、表必须已存在；不建表（那会让用户以为系统懂他的表）。
                table = str(body.get("table") or "").strip()
                data = body.get("data")
                if not table or not isinstance(data, dict):
                    self._send_json(
                        {"ok": False, "error": "INVALID", "message": "需要 table 与 data（对象）"}, 400
                    )
                    return
                known = {item.get("id") for item in (self.state.tables() or [])}
                if table not in known:
                    self._send_json(
                        {"ok": False, "error": "TABLE_NOT_FOUND", "message": f"没有这张表：{table}"}, 404
                    )
                    return
                data = _normalize_row(self.state.runner.pack, table, data)
                ids = self.state.runner.seed(table, [data])
                self._send_json({"ok": True, "table": table, "id": ids[0] if ids else None})
            elif path == "/api/docs/upload":
                self._send_json(self.state.doc_upload(body))
            elif path == "/api/docs/extract":
                self._send_json(self.state.doc_extract(body))
            elif path == "/api/docs/delete":
                self._send_json(self.state.doc_delete(body))
            else:
                self._send_json({"error": "not found"}, int(HTTPStatus.NOT_FOUND))
        except Exception as exc:  # noqa: BLE001
            LOG.exception("POST %s failed", path)
            self._send_json({"error": type(exc).__name__, "message": str(exc)}, 500)

    def _api_get(self, resource: str, query: Mapping[str, list[str]]) -> None:
        if resource.startswith("ui/"):
            self._api_ui(resource[3:], query)
            return
        if resource == "manifest":
            self._send_json(self.state.manifest())
        elif resource == "rules":
            self._send_json(self.state.rules())
        elif resource == "tables":
            self._send_json(self.state.tables())
        elif resource == "records":
            table = (query.get("table") or [DEMO_TABLE])[0]
            self._send_json(self.state.records(table))
        elif resource == "agents":
            self._send_json(self.state.agents())
        elif resource == "packs":
            self._send_json(self.state.packs())
        elif resource == "settings":
            self._send_json({"ok": True, "default_pack": resolve_pack_name(None), "settings": load_settings()})
        elif resource == "handshake":
            self._send_json(self.state.handshake())
        elif resource == "steps":
            run_id = (query.get("run_id") or [None])[0]
            self._send_json(self.state.steps(run_id))
        elif resource == "check":
            self._send_json(_run_check(getattr(getattr(self.state.runner, "pack", None), "name", "")))
        elif resource == "bootstrap":
            self._send_json(_bootstrap_plan())
        elif resource == "bootstrap/progress":
            self._send_json(_bootstrap_progress())
        elif resource == "models/status":
            self._send_json(_models_status(self.state))
        elif resource == "providers":
            self._send_json(self.state.providers_list())
        elif resource == "modes":
            self._send_json(self.state.modes_payload())
        elif resource == "providers/status":
            self._send_json(self.state.provider_status())
        elif resource == "dlc":
            # DLC 面板要的是"扫到了什么、能不能装"，不是提供者列表
            payload = self.state.dlc_scan()
            payload["dir"] = str(ROOT / "dlc")
            self._send_json(payload)
        elif resource == "dlc/scan":
            # 与 POST /api/dlc/scan 等价：GET 也能拿到最新扫描结果（面板刷新用）
            self._send_json(self.state.dlc_scan())
        elif resource == "health":
            # 开机台会显示版本号：这里带出去，页面就不用再请求一次。
            ver = ""
            vj = ROOT / "version.json"
            try:
                ver = str(json.loads(vj.read_text(encoding="utf-8-sig")).get("core", ""))
            except (OSError, ValueError):
                ver = ""
            self._send_json(
                {
                    "ok": True,
                    "engine": bool(
                        self.state.providers is not None and self.state.providers.health()
                    ),
                    "version": ver,
                    "pack": getattr(getattr(getattr(self.state, "runner", None), "pack", None), "name", "")
                    or resolve_pack_name(None),
                    "port": self.server.server_address[1],
                }
            )
        elif resource == "docs":
            self._send_json({"ok": True, "docs": self.state.doc_list()})
        elif resource.startswith("docs/"):
            self._send_json(self.state.doc_get(resource[5:]))
        else:
            self._send_json({"error": "not found", "resource": resource}, int(HTTPStatus.NOT_FOUND))

    def _save_rules(self, body: Mapping[str, Any]) -> None:
        pack = self.state.runner.pack
        rel = str(body.get("file") or "").strip().replace("\\", "/")
        rules = body.get("rules")
        if not rel.startswith("rules/") or not rel.endswith(".json"):
            self._send_json({"ok": False, "error": "BAD_FILE", "message": "file 必须是 rules/<name>.json"}, 400)
            return
        allowed = [str(x).replace("\\", "/") for x in (pack.manifest.rules or [])]
        if rel not in allowed:
            self._send_json({"ok": False, "error": "NOT_IN_MANIFEST", "message": f"清单里没有这个规则文件：{rel}"}, 400)
            return
        if not isinstance(rules, list) or not rules:
            self._send_json({"ok": False, "error": "BAD_RULES", "message": "rules 必须是非空数组"}, 400)
            return
        try:
            compile_rules_json(rules)
        except CompileError as exc:
            self._send_json({"ok": False, "error": "COMPILE_ERROR", "message": str(exc)}, 400)
            return
        target = (pack.root / rel).resolve()
        try:
            target.relative_to(pack.root.resolve())
        except ValueError:
            self._send_json({"ok": False, "error": "FORBIDDEN", "message": "越界路径"}, 400)
            return
        hist = (pack.root / "rules" / "_history")
        hist.mkdir(parents=True, exist_ok=True)
        stamp = __import__("time").strftime("%Y%m%d-%H%M%S")
        backup = hist / f"{stamp}-{target.name}"
        if target.is_file():
            backup.write_bytes(target.read_bytes())
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rules, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(target)
        self._send_json({"ok": True, "file": rel, "count": len(rules),
                         "backup": str(backup.relative_to(pack.root)) if backup.exists() else ""})

    def _api_ui(self, name: str, query: Mapping[str, list[str]]) -> None:
        """界面适配层：形状见 ``ui_shapes.py`` 顶部注释。"""
        state = self.state
        if name == "manifest":
            self._send_json(ui_shapes.ui_manifest(state))
        elif name == "rules":
            self._send_json(ui_shapes.ui_rules(state))
        elif name == "tables":
            self._send_json(ui_shapes.ui_tables(state))
        elif name == "records":
            table = (query.get("table") or [None])[0]
            self._send_json(ui_shapes.ui_records(state, table))
        elif name == "agents":
            self._send_json(ui_shapes.ui_agents(state))
        elif name == "steps":
            run_id = (query.get("run_id") or [None])[0]
            self._send_json(ui_shapes.ui_steps(state, run_id))
        elif name == "handshake":
            self._send_json(ui_shapes.ui_handshake(state))
        else:
            self._send_json({"error": "not found", "resource": "ui/" + name}, int(HTTPStatus.NOT_FOUND))

    def _static(self, path: str) -> None:
        rel = path.lstrip("/")
        if not rel:
            # 2.1.0 删掉开机台之后，根路径就是工作台本身。
            rel = "index.html"
        target = (self.state.web_dir / rel).resolve()
        try:
            target.relative_to(self.state.web_dir.resolve())
        except ValueError:
            self._send_json({"error": "forbidden"}, int(HTTPStatus.FORBIDDEN))
            return
        self._send_file(target)


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    """禁止"静默双绑定"。

    Windows 的 ``SO_REUSEADDR`` 允许两个进程绑同一个端口：第二个实例能起来，
    两个实例共写一个库，请求落到谁都说不准。``allow_reuse_address = False``
    让第二次 bind 直接失败（WinError 10048），从而变成一条可读错误。
    类 Unix 上保留默认值，避免重启时撞 TIME_WAIT。
    """

    allow_reuse_address = os.name != "nt"


class ApiServer:
    """``ThreadingHTTPServer`` 的薄包装，线程里跑，便于测试。"""

    def __init__(self, state: AppState, *, host: str = "127.0.0.1", port: int = 8765) -> None:
        self.state = state
        try:
            self.httpd = _ExclusiveHTTPServer((host, port), _Handler)
        except OSError as exc:
            # 端口被占时默认行为是"静默双绑定"（SO_REUSEADDR），两个实例共写一个库。
            # 这里直接给中文提示，让用户知道关掉旧的或换端口。
            if getattr(exc, "errno", None) in (48, 98, 10048):
                raise OSError(
                    f"端口 {port} 已被占用：可能已有一个 MixAI 在跑。"
                    f"请关掉它，或用 --port 换一个端口。"
                ) from exc
            raise
        self.httpd.daemon_threads = True
        self.httpd.state = state  # type: ignore[attr-defined]
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[0], self.httpd.server_address[1]
        return f"http://{host}:{port}/"

    def start(self) -> "ApiServer":
        if self._thread is None:
            self._thread = threading.Thread(target=self.httpd.serve_forever, name="mixai-http", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        # shutdown() 只在 serve_forever 跑着的时候才会返回；没 start 过就只关 socket。
        if self._thread is not None:
            self.httpd.shutdown()
        self.httpd.server_close()
        self._thread = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mixai-app", description="MixAI 本地服务（A）")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--pack", default=str(DEFAULT_PACK))
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--no-engine", action="store_true", help="先不接引擎（纯规则跑）")
    parser.add_argument("--provider", default=None, help="启动时用哪个提供者（builtin 或某个 DLC 的 id）")
    parser.add_argument("--pack-name", default=None, help="M6：按名字选内容包（packs/<name>）；缺省读 data/settings.json，再缺省 demo")
    parser.add_argument("--data-dir", default=str(ROOT / "data"), help="M6：多包时每包一个库 <data-dir>/packs/<name>.db")
    parser.add_argument("--max-resident", type=int, default=2, help="最多同时常驻几个提供者（默认 2：0.8B + 4B）")
    parser.add_argument("--idle-unload", type=float, default=0.0,
                        help="非默认提供者空闲多少秒后释放（默认 0=不释放；批量期间建议 0）")
    parser.add_argument("--check", action="store_true", help="自检并退出（7 项）")
    parser.add_argument("--json", action="store_true", help="配合 --check，输出 JSON")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args(argv)

    if args.check:
        import json as _json

        from .selfcheck import exit_code, format_report, run_checks, to_json

        # 必须传真实 db 路径与真实包名：否则第 3 项永远体检 packs\demo、
        # 第 4 项落到临时库——sci-camp 的 87 条规则一次都没被自检过（假绿灯）。
        checks = run_checks(ROOT, db_path=Path(args.db), pack=resolve_pack_name(args.pack_name))
        print(_json.dumps(to_json(checks), ensure_ascii=False) if args.json else format_report(checks))
        return exit_code(checks)

    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO), format="%(levelname)s %(name)s: %(message)s")
    providers = None
    if not args.no_engine:
        # 单进程：引擎不再是"另一个进程"，而是一个带状态机的对象。
        from .engine.manager import ProviderManager

        providers = ProviderManager(
            ROOT,
            data_dir=Path(args.data_dir),
            no_engine=False,
            prefer=getattr(args, "provider", None),
            core_version=_version_core(),
            contract_version=CONTRACT_VERSION,
            max_resident=int(getattr(args, "max_resident", 2) or 2),
            idle_unload_s=float(getattr(args, "idle_unload", 0.0) or 0.0),
        )
        # 进程被强杀（任务管理器/崩溃）时 finally 不会执行：注册 atexit 兜一层；
        # 真正的强杀保护在 engine.winjob（Job Object，kill-on-close）。
        import atexit

        atexit.register(providers.shutdown)
    registry = None
    try:
        from .packs import PackRegistry

        Path(args.data_dir).mkdir(parents=True, exist_ok=True)
        registry = PackRegistry(ROOT / "packs", Path(args.data_dir), model=providers)
        pack_name = resolve_pack_name(args.pack_name)
        runner = registry.switch(pack_name)
    except ImportError:
        registry = None  # 没有 packs.py（老版本）时走单包
        runner = None
    except (OSError, sqlite3.Error, KeyError) as exc:
        print(f"[错误] 内容包起不来（{getattr(exc, 'args', exc)}）：{exc}", file=sys.stderr)
        return 3

    if runner is None:
        try:
            runner = Runner(Path(args.pack), Path(args.db), model=providers)
        except sqlite3.Error as exc:
            print(f"[错误] 打不开数据库 {args.db}：{exc}", file=sys.stderr)
            print("       如果是装在 Program Files 之类只读目录，请把数据目录指到可写位置"
                  "（设置环境变量 MIXAI_HOME 或换 --db）。", file=sys.stderr)
            return 4
        except (OSError, ValueError) as exc:
            print(f"[错误] 内容包加载失败（{args.pack}）：{exc}", file=sys.stderr)
            print("       请检查 packs/<name>/manifest.json 与规则的 JSON 是否合法。", file=sys.stderr)
            return 3
    state = AppState(runner, providers, registry=registry)
    state.ensure_demo()
    try:
        server = ApiServer(state, port=args.port).start()
    except OSError as exc:
        # 以前这里直接 traceback，而文档写的是"端口被占会顺延"——两件事都不对。
        print(f"[错误] 端口 {args.port} 起不来：{exc}", file=sys.stderr)
        print("       端口被占用时换一个：--port 8766", file=sys.stderr)
        return 5
    LOG.info("MixAI 服务已启动：%s", server.url)
    print(f"MixAI 已启动：{server.url}")
    if not args.no_browser:
        _open_browser(f"{server.url}")
    try:
        _SHUTDOWN.wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
        try:
            if registry is not None:
                registry.close()
            else:
                runner.close()
        except Exception:  # noqa: BLE001 - 收尾阶段不该再抛
            LOG.exception("关闭内容包失败")
        if providers is not None:
            # 点“关闭”时用户等着页面回红：引擎收尾最多给 6 s，超时就先回包，
            # 让 llama-server 的清理在后台线程里跑完（不再有第二个进程要等）。
            fast = _SHUTDOWN.is_set()
            if fast:
                worker = threading.Thread(target=providers.shutdown, name="mixai-provider-stop", daemon=True)
                worker.start()
                worker.join(6.0)
                if worker.is_alive():
                    LOG.warning("引擎收尾超时，交后台线程继续清理")
            else:
                providers.shutdown()
    return 0


def _normalize_row(pack, table: str, data: dict) -> dict:
    """把空串按列类型归一到 None：引擎把 null 视为“不写”，可避免 text ''
    落进 number 列后被 ``n_eff < 100`` 这类比较判成类型混用。"""
    try:
        from .db.pack_schema import parse_columns, split_statements

        cols = {}
        for stmt in split_statements(pack.schema_sql or ""):
            m = re.match(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?\W*(\w+)", stmt, re.I)
            if m and m.group(1) == table:
                cols = {c["name"]: c["type"] for c in parse_columns(stmt)}
                break
    except Exception:  # noqa: BLE001
        return data
    out = dict(data)
    for key, value in list(out.items()):
        if isinstance(value, str) and value.strip() == "" and cols.get(key) in ("number", "bool"):
            out[key] = None
    return out


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

def _verdict_view(state: Any) -> dict[str, Any]:
    """视图层：库里存 verdict_code，接口回中文（界面与 A8 都按中文判）。"""
    out = dict(state or {})
    code = str(out.get("verdict_code") or "")
    if not code and out.get("verdict"):
        from .output import verdict_code as _code

        code = _code(out["verdict"])
    if code:
        from .output import verdict_text as _text

        out["verdict_code"] = code
        out["verdict"] = _text(code)
    return out