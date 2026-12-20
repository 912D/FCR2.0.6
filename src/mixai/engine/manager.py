"""提供者管理器（单进程壳的"引擎状态机"）。

职责只有四件：

1. 维护**当前**提供者（内置母体 / 某个 DLC），并保证同一时刻只有一个在跑；
2. 把"现在能不能推理"收敛成一份状态（``stage/percent/message``），所有 API 都读这一份——
   旧壳里"A 说 ready、B 说 not running"的分裂从结构上消失；
3. 提供 :meth:`infer`，签名与旧 ``EngineSupervisor.infer`` 一致，好让 ``Runner`` 原样使用；
4. 热切换：失败**必须回滚**到原来的提供者，并把中文原因带出去。

DLC 清单的解析在 ``mixai.dlc``（纯函数、不依赖本模块），这里只负责组装。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Mapping

from .llama import LlamaServerConfig, free_port
from .model import InferRequest, InferResult
from .providers import BuiltinProvider, DlcProvider, Provider, provider_from_dlc

__all__ = ["ProviderManager"]

LOG = logging.getLogger("mixai.providers.manager")

DEFAULT_PROVIDER = "builtin"
_ENGINE_STATE_FILE = "engine.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001 - 配置坏了就当没有，不要让服务起不来
        return {}
    return payload if isinstance(payload, dict) else {}


class ProviderManager:
    """当前提供者 + DLC 注册表的唯一持有者。"""

    def __init__(
        self,
        root: Path,
        *,
        data_dir: Path | None = None,
        llama_dir: Path | None = None,
        no_engine: bool = False,
        prefer: str | None = None,
        core_version: str = "",
        contract_version: str = "",
        max_resident: int = 2,
        idle_unload_s: float = 0.0,
    ) -> None:
        self.root = Path(root)
        self.data_dir = Path(data_dir) if data_dir else self.root / "data"
        self.llama_dir = Path(llama_dir) if llama_dir else self.root / "tools" / "llama"
        self.no_engine = bool(no_engine)
        self.core_version = core_version
        self.contract_version = contract_version
        self._max_resident = max(1, int(max_resident or 1))
        self._idle_unload_s = max(0.0, float(idle_unload_s or 0.0))
        self._last_used: dict[str, float] = {}
        if self._idle_unload_s > 0 and not self.no_engine:
            threading.Thread(target=self._watch_idle, name="mixai-idle-reaper", daemon=True).start()
        self._lock = threading.RLock()
        self._providers: dict[str, Provider] = {}
        self._current_id: str = DEFAULT_PROVIDER
        self._dlc_entries: list[dict[str, Any]] = []
        self._model_lock: dict[str, Any] = _read_json(self.root / "models" / "MODEL.lock")
        if not self.no_engine:
            self._providers[DEFAULT_PROVIDER] = self._build_builtin()
        self.scan_dlc()
        state = self._read_state()
        wanted = (prefer or str(state.get("default") or "") or DEFAULT_PROVIDER).strip()
        # 恢复上次的常驻集合（默认者交给 activate，避免重复 ensure）
        for rid in state.get("residents") or []:
            rid = str(rid or "")
            if not rid or rid == wanted or rid not in self._providers:
                continue
            try:
                self._providers[rid].ensure()
                LOG.info("恢复常驻提供者 %s", rid)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("恢复常驻 %s 失败：%s", rid, exc)
        if wanted and wanted != DEFAULT_PROVIDER:
            try:
                self.activate(wanted)
            except ValueError as exc:
                LOG.warning("启动时切换提供者 %s 失败，回落到内置：%s", wanted, exc)

    # ------------------------------------------------------------ 内置母体
    def _log_suffix(self) -> str:
        """多实例（不同 --data-dir）时给引擎日志加后缀，避免两份日志写进同一个文件。"""
        try:
            if Path(self.data_dir).resolve() == (self.root / "data").resolve():
                return ""
        except OSError:
            return ""
        tag = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in Path(self.data_dir).name)
        tag = tag.strip("-")[:24]
        return f"-{tag}" if tag else ""

    def _build_builtin(self) -> BuiltinProvider:
        lock = self._model_lock
        rel = str(lock.get("file") or "qwen3.5-0.8b-Q8_0.gguf").replace("\\", "/")
        model_path = self.root / "models" / Path(rel).name
        config = LlamaServerConfig(
            model_path=model_path,
            llama_dir=self.llama_dir,
            port=free_port(),
            sessions=int(lock.get("sessions_default", 4) or 4),
            context_per_session=int(lock.get("context", 4096) or 4096),
            threads=int(lock.get("threads", 8) or 8),
            alias="mixai",
            log_path=self.root / "models" / f"engine{self._log_suffix()}.log",
        )
        return BuiltinProvider(
            provider_id=DEFAULT_PROVIDER,
            name=f"内置母体 {lock.get('id') or model_path.stem}",
            config=config,
            model_id=str(lock.get("id") or model_path.stem),
            builtin=True,
            description="随包母体（Qwen3.5-0.8B Q8_0），CPU 可跑",
        )

    # ------------------------------------------------------------ DLC
    def scan_dlc(self) -> list[dict[str, Any]]:
        try:
            from ..dlc import scan as scan_dlc_dir  # 局部导入：dlc 包是纯函数，无循环依赖
        except Exception as exc:  # noqa: BLE001 - 缺 DLC 包时服务仍要能跑
            LOG.warning("DLC 扫描不可用：%s", exc)
            self._dlc_entries = []
            return []
        try:
            entries = scan_dlc_dir(
                self.root, core_version=self.core_version, contract_version=self.contract_version
            )
        except Exception as exc:  # noqa: BLE001
            LOG.warning("DLC 扫描失败：%s", exc)
            entries = []
        with self._lock:
            self._dlc_entries = list(entries)
            # 已经加载过的 DLC 提供者保留（热切换时不用重建），只补新发现的清单。
            for entry in entries:
                pid = str(entry.get("id") or "")
                if not pid or pid in self._providers:
                    continue
                if str(entry.get("status") or "") != "dlc_ready":
                    # 清单不合格的条目也能在面板上展示，但不能被选中
                    continue
                try:
                    spec = entry.get("_spec")
                    if spec is None:
                        from ..dlc.spec import load_spec as _load_spec

                        spec = _load_spec(
                            str(entry.get("path") or ""), root=self.root,
                            core_version=self.core_version,
                            contract_version=self.contract_version,
                        )
                    self._providers[pid] = provider_from_dlc(
                        spec, llamas_dir=self.llama_dir, log_suffix=self._log_suffix()
                    )
                except Exception as exc:  # noqa: BLE001
                    LOG.warning("DLC %s 构造失败：%s", pid, exc)
        return self.list_providers()

    def list_providers(self) -> list[dict[str, Any]]:
        with self._lock:
            entries = {str(e.get("id")): dict(e) for e in self._dlc_entries}
            out: list[dict[str, Any]] = []
            for pid, provider in self._providers.items():
                payload = provider.to_dict()
                extra = entries.get(pid, {})
                payload.update(
                    {
                        "status": extra.get("status") or ("builtin_ready" if provider.builtin else "dlc_ready"),
                        "reason": extra.get("reason") or "",
                        "current": pid == self._current_id,
                        "live": provider.model_status(),
                        "resident": provider.model_status() != "unavailable",
                    }
                )
                if provider.builtin and not provider.health():
                    payload["status"] = "builtin_ready" if Path(
                        str(payload.get("model") or "")
                    ).is_file() else "builtin_missing"
                out.append(payload)
            for pid, entry in entries.items():
                if pid in self._providers:
                    continue
                payload = {
                    "id": pid,
                    "name": entry.get("name") or pid,
                    "kind": entry.get("kind") or "llama_cpp",
                    "builtin": False,
                    "description": entry.get("description") or "",
                    "model": entry.get("model"),
                    "base_url": entry.get("base_url"),
                    "capabilities": entry.get("capabilities") or [],
                    "status": entry.get("status") or "failed",
                    "reason": entry.get("reason") or "",
                    "current": False,
                    "live": "unavailable",
                }
                out.append(payload)
            out.sort(key=lambda item: (not item.get("current"), not item.get("builtin"), item.get("id") or ""))
            return out

    # ------------------------------------------------------------ 常驻与切换
    @property
    def current_id(self) -> str:
        """默认提供者。界面上的"当前"是它；**路由不在这里**——路由属于角色层（pipeline）。"""
        return self._current_id

    def current(self) -> Provider | None:
        with self._lock:
            return self._providers.get(self._current_id)

    def provider(self, provider_id: str | None = None) -> Provider | None:
        with self._lock:
            return self._providers.get(str(provider_id or self._current_id))

    def residents(self) -> list[str]:
        """已经加载/正在加载的提供者（stage 不是 idle）。"""
        with self._lock:
            items = list(self._providers.items())
        out: list[str] = []
        for pid, provider in items:
            try:
                if str(provider.status().get("stage") or "idle") != "idle":
                    out.append(pid)
            except Exception:  # noqa: BLE001 - 状态读失败就当没常驻
                continue
        return out

    def ensure_resident(self, provider_id: str) -> dict[str, Any]:
        """把某个提供者拉起来，**不杀别人**（幂等）。

        常驻上限 ``max_resident``（默认 2）：0.8B + 4B 已经 5.97 GB，再多一台机器就换页了。
        """
        pid, target = self._resolve(provider_id)
        resident = self.residents()
        if pid not in resident and len(resident) >= self._max_resident:
            raise ValueError(
                f"常驻上限 {self._max_resident} 个，已占用：{'、'.join(resident)}；"
                f"先释放一个再启用 {pid}"
            )
        try:
            target.ensure()
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"{pid} 起不来：{exc}") from exc
        self._write_state()
        return self.status(pid)

    def release(self, provider_id: str) -> dict[str, Any]:
        """显式释放某个提供者（回收内存/端口）。默认提供者不允许释放。"""
        pid = str(provider_id or "").strip()
        with self._lock:
            if pid == self._current_id:
                raise ValueError(f"{pid} 是默认提供者，不能释放；先切到别的提供者再释放")
            target = self._providers.get(pid)
        if target is None:
            raise ValueError(f"没有这个提供者：{pid}")
        target.stop()
        self._write_state()
        LOG.info("提供者 %s 已释放，仍在常驻：%s", pid, self.residents())
        return self.status(pid)

    def activate(self, provider_id: str) -> dict[str, Any]:
        """设为**默认**提供者并确保在线；失败回滚默认值。

        与 2.1.x 的差别：不再顺手 `stop()` 别的提供者——要回收内存请显式 release。
        保留了整段在锁内执行，避免"切换中 status/infer 看到半截状态"。
        """
        with self._lock:
            pid, target = self._resolve(provider_id)
            previous_id = self._current_id
            self._current_id = pid
            try:
                target.ensure()
            except Exception as exc:  # noqa: BLE001
                self._current_id = previous_id
                raise ValueError(f"切换失败：{exc}") from exc
            self._write_state()
            LOG.info("默认提供者切换为 %s（常驻：%s）", pid, self.residents())
        return self.status()

    def _resolve(self, provider_id: str) -> tuple[str, Provider]:
        pid = str(provider_id or "").strip()
        with self._lock:
            target = self._providers.get(pid) if pid else None
            known = "、".join(sorted(self._providers)) or "（无）"
        if not pid:
            raise ValueError("provider 不能为空")
        if target is None:
            raise ValueError(f"没有这个提供者：{pid}（可选：{known}）")
        entry = next((e for e in self._dlc_entries if str(e.get("id")) == pid), None)
        if entry is not None and str(entry.get("status")) not in {"dlc_ready"}:
            raise ValueError(f"DLC {pid} 当前不可用：{entry.get('reason') or entry.get('status')}")
        return pid, target

    # ------------------------------------------------------------ 偏好（engine.json v2）
    def _read_state(self) -> dict[str, Any]:
        payload = _read_json(self.data_dir / _ENGINE_STATE_FILE)
        if not isinstance(payload, dict):
            return {}
        if "default" not in payload and payload.get("provider"):
            # 2.1.x 的单键格式：{"provider": id}
            return {"schema": 1, "default": str(payload.get("provider")), "residents": []}
        return payload

    def _preferred_from_disk(self) -> str:
        return str(self._read_state().get("default") or "").strip()

    def _write_state(self) -> None:
        state = self._read_state()
        payload: dict[str, Any] = {
            "schema": 2,
            "default": self._current_id,
            "residents": self.residents(),
        }
        if state.get("routing"):
            payload["routing"] = state["routing"]
        path = self.data_dir / _ENGINE_STATE_FILE
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:  # 写不进偏好不影响本次运行
            LOG.warning("写 engine.json 失败：%s", exc)


    # ------------------------------------------------------------ 状态
    def status(self, provider_id: str | None = None) -> dict[str, Any]:
        provider = self.provider(provider_id)
        if provider is None:
            return {
                "id": None,
                "kind": None,
                "stage": "disabled",
                "percent": 0.0,
                "message": "引擎已关闭（--no-engine）",
                "elapsed_s": 0.0,
            }
        snapshot = dict(provider.status())
        snapshot["id"] = provider.id
        snapshot["kind"] = provider.kind
        return snapshot

    def model_payload(self) -> dict[str, Any]:
        """``/api/models/status`` 里 ``model`` 那段（diag/agents 面板在用）。

        以**当前提供者自己声明的**元数据为准；只有它没给（老提供者/测试桩）时才回落
        到 ``MODEL.lock``——否则切到 4B 之后这里还在报 0.8B 的 id 与 context。
        """
        lock = self._model_lock
        provider = self.current()
        try:
            info = dict(provider.model_info()) if provider is not None else {}
        except Exception:  # noqa: BLE001 - 元数据不该影响状态接口
            info = {}
        return {
            "status": provider.model_status() if provider is not None else "unavailable",
            "id": str(info.get("id") or lock.get("id") or ""),
            "quant": str(info.get("quant") or lock.get("quant") or ""),
            "context": int(info.get("context") or lock.get("context", 4096) or 4096),
            "sessions": int(info.get("sessions") or lock.get("sessions_default", 4) or 4),
            "provider": provider.id if provider is not None else None,
        }

    def health(self) -> bool:
        provider = self.current()
        return bool(provider is not None and provider.health())

    def ensure(self) -> None:
        provider = self.current()
        if provider is not None:
            provider.ensure()

    # ------------------------------------------------------------ 推理
    def infer(
        self,
        request: InferRequest | Mapping[str, Any] | str | None = None,
        *,
        provider: str | None = None,
        **kwargs: Any,
    ) -> InferResult:
        """按 ``provider`` 指定的提供者推理；不指定就用默认提供者。

        **路由不在这里**：该用哪个模型由角色层（pipeline / modes.json）决定后传进来，
        引擎层只回答"这个人现在能不能算"。
        """
        target = self.provider(provider)
        if target is None:
            reason = "no engine" if provider is None else f"provider not found: {provider}"
            return InferResult.make_unavailable({"reason": reason})
        # 自愈：进程还在、状态自称 ready、但探活失败 = 挂死，重启一次再算。
        try:
            if str(target.status().get("stage")) == "ready" and not target.health():
                LOG.warning("提供者 %s 探活失败（疑似挂死），重启一次", target.id)
                target.stop()
                target.ensure()
        except Exception:  # noqa: BLE001 - 自愈失败不改变本次调用的语义
            LOG.debug("自愈重启失败", exc_info=True)
        self._touch(target.id)
        return target.infer(request, **kwargs)

    def handshake(self) -> dict[str, Any]:
        provider = self.current()
        model = self.model_payload()
        return {
            "protocol": self.contract_version,
            "provider": {
                "id": provider.id if provider is not None else None,
                "kind": provider.kind if provider is not None else None,
                "model": str(model.get("id") or ""),
                "status": provider.model_status() if provider is not None else "unavailable",
            },
            # 2.0.3：多常驻。老前端只读 current 一处，新前端可以据此显示"哪几个在线"。
            "residents": self.residents(),
            "max_resident": self._max_resident,
            "model": model,
        }

    # ------------------------------------------------------------ 空闲回收
    def _touch(self, provider_id: str) -> None:
        import time

        self._last_used[provider_id] = time.monotonic()

    def reclaim_idle(self) -> list[str]:
        """回收"非默认、且超过 idle_unload_s 没用过"的常驻者；默认关闭（0）。"""
        if self._idle_unload_s <= 0:
            return []
        import time

        now = time.monotonic()
        released: list[str] = []
        for pid in self.residents():
            if pid == self._current_id:
                continue
            last = self._last_used.get(pid)
            if last is None:
                self._last_used[pid] = now
                continue
            if now - last >= self._idle_unload_s:
                try:
                    self.release(pid)
                    released.append(pid)
                except ValueError:
                    continue
        return released

    def _watch_idle(self) -> None:
        import time

        while True:
            time.sleep(max(5.0, min(60.0, self._idle_unload_s / 4.0)))
            try:
                self.reclaim_idle()
            except Exception:  # noqa: BLE001 - 后台线程不能把服务带走
                LOG.debug("空闲回收失败", exc_info=True)

    # ------------------------------------------------------------ 收尾
    def shutdown(self) -> None:
        with self._lock:
            providers = list(self._providers.values())
            self._providers = {}
        for provider in providers:
            try:
                provider.stop()
            except Exception:  # noqa: BLE001
                LOG.debug("关闭提供者 %s 失败", provider.id, exc_info=True)
