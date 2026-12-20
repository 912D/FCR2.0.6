"""引擎提供者层（FCR2.0.2 新壳）。

旧壳里"谁来把自然语言翻成标签"这件事被三样东西切碎了：A 进程的 ``EngineSupervisor``、
命名管道 RPC、B 进程里的 ``EngineService``。单进程之后只剩一个问题：**当前用哪个提供者**。

本模块给出两个实现：

- :class:`BuiltinProvider` — 本地母体（Qwen3.5-0.8B Q8_0），拉一个 ``llama-server`` 子进程；
- :class:`DlcProvider` — DLC，指向**更大尺寸的 Qwen**（自带 GGUF 再拉一个 llama-server），
  或任意 OpenAI 兼容服务（``kind=openai_http``）。

两者的解析 / 白名单 / 置信度 / 阈值语义完全共用 ``engine.llama.interpret_payload``，
所以换提供者只换"谁在翻译"，不换"翻译结果怎么判"。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping

from .llama import (
    LlamaModelPort,
    LlamaServerConfig,
    build_messages,
    free_port,
    interpret_payload,
    _post_json,
)
from .model import DEFAULT_CHAT_OPTIONS, DEFAULT_SAMPLING, InferRequest, InferResult

__all__ = ["Provider", "BuiltinProvider", "DlcProvider", "provider_from_dlc"]

LOG = logging.getLogger("mixai.providers")

#: 状态的公共词汇：界面和验收脚本都只看这四个字段 + stage。
_IDLE = {"stage": "idle", "percent": 0.0, "message": "未启动", "elapsed_s": 0.0}


class Provider:
    """提供者协议（鸭子类型即可，管理器只依赖这几个方法/属性）。"""

    id: str = "provider"
    name: str = "提供者"
    kind: str = "builtin"
    builtin: bool = False
    description: str = ""

    # ------------------------------------------------------------ 生命周期
    def ensure(self) -> None:
        """幂等地开始加载（不阻塞调用方）。"""
        raise NotImplementedError

    def stop(self) -> None:
        """停掉并释放（必须幂等、必须等子进程真的退）。"""
        raise NotImplementedError

    # ------------------------------------------------------------ 状态
    def status(self) -> dict[str, Any]:
        return dict(_IDLE)

    def health(self) -> bool:
        return False

    def model_status(self) -> str:
        """``ok`` / ``loading`` / ``unavailable``（2.0.4 的 models.status 口径）。"""
        stage = str(self.status().get("stage") or "idle")
        if stage == "ready":
            return "ok"
        if stage in {"spawn", "weights", "slots"}:
            return "loading"
        return "unavailable"

    def model_info(self) -> dict[str, Any]:
        """当前提供者**真正加载的**模型元数据（id/context/sessions…）。

        ``/api/models/status`` 与 ``handshake`` 以前恒读 ``models/MODEL.lock``，
        于是切到 4B 之后对外报的仍是 0.8B 的 id 与 4K context。
        """
        return {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "builtin": self.builtin,
            "description": self.description,
            "model": None,
            "base_url": None,
        }

    # ------------------------------------------------------------ 推理
    def infer(
        self,
        request: InferRequest | Mapping[str, Any] | str | None = None,
        **kwargs: Any,
    ) -> InferResult:
        raise NotImplementedError

    def prepare_request(self, req: InferRequest) -> tuple[InferRequest, dict[str, str]]:
        """给请求补提供者特有的东西（目前只有 DLC 的 prompts 覆盖）。"""
        return req, {}


class LlamaBackedProvider(Provider):
    """起一个 ``llama-server`` 子进程的提供者（内置与 llama_cpp 型 DLC 共用）。"""

    def __init__(
        self,
        *,
        provider_id: str,
        name: str,
        config: LlamaServerConfig,
        model_id: str,
        builtin: bool = False,
        description: str = "",
        hints: Mapping[str, str] | None = None,
        max_tokens: int | None = None,
        grammar: str | None = None,
        json_schema: Mapping[str, Any] | None = None,
    ) -> None:
        self.id = provider_id
        self.name = name
        self.kind = "llama_cpp"
        self.builtin = builtin
        self.description = description
        self._config = config
        self._model_id = model_id
        self._hints = dict(hints or {})
        self._max_tokens = max_tokens
        self._grammar = grammar or None
        self._json_schema = dict(json_schema) if json_schema else None
        self._port: LlamaModelPort | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._error = ""

    # ------------------------------------------------------------ 生命周期
    def ensure(self) -> None:
        with self._lock:
            if self._port is not None and self._port.running:
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self._error = ""
            self._thread = threading.Thread(
                target=self._load, name=f"mixai-load-{self.id}", daemon=True
            )
            self._thread.start()

    def _load(self) -> None:
        started = time.monotonic()
        try:
            port = LlamaModelPort(self._config, model_id=self._model_id)
            self._port = port
            port.start()  # 阻塞到 ready 或超时
        except Exception as exc:  # noqa: BLE001 - 加载失败要如实上报，不能吞
            self._error = f"{type(exc).__name__}: {exc}"
            LOG.warning("提供者 %s 加载失败（%.1fs）：%s", self.id, time.monotonic() - started, exc)
            port = self._port
            if port is not None:
                try:
                    port.stop()
                except Exception:  # noqa: BLE001
                    LOG.debug("停止失败的端口时又失败了一次", exc_info=True)
        else:
            LOG.info("提供者 %s 就绪（%.1fs）", self.id, time.monotonic() - started)

    def _wait_ready(self, timeout: float) -> bool:
        """等到 health() 为真；加载失败或超时返回 False（不抛异常）。"""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self.health():
                return True
            if self._error:
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)

    def stop(self) -> None:
        with self._lock:
            port, self._port = self._port, None
            self._thread = None
        if port is not None:
            try:
                port.stop()
            except Exception:  # noqa: BLE001
                LOG.debug("停止 llama-server 失败", exc_info=True)

    # ------------------------------------------------------------ 状态
    def status(self) -> dict[str, Any]:
        if self._error:
            return {"stage": "error", "percent": 0.0, "message": self._error, "elapsed_s": 0.0}
        port = self._port
        if port is None:
            if self._thread is not None and self._thread.is_alive():
                return {"stage": "spawn", "percent": 5.0,
                        "message": "正在启动 llama-server", "elapsed_s": 0.0}
            return dict(_IDLE)
        try:
            return dict(port.progress)
        except Exception:  # noqa: BLE001
            return dict(_IDLE)

    def health(self) -> bool:
        port = self._port
        return bool(port is not None and port.health())

    def model_info(self) -> dict[str, Any]:
        cfg = self._config
        return {
            "id": self._model_id,
            "context": int(cfg.context_per_session),
            "sessions": int(cfg.sessions),
            "threads": int(cfg.threads),
            "path": str(cfg.model_path),
        }

    def to_dict(self) -> dict[str, Any]:
        payload = super().to_dict()
        payload["model"] = str(self._config.model_path)
        return payload

    # ------------------------------------------------------------ 推理
    def infer(
        self,
        request: InferRequest | Mapping[str, Any] | str | None = None,
        **kwargs: Any,
    ) -> InferResult:
        req = InferRequest.coerce(
            request,
            capability=kwargs.get("capability"),
            persona=kwargs.get("persona"),
            inputs=kwargs.get("inputs"),
            params=kwargs.get("params"),
            model_id=kwargs.get("model_id"),
            subagent_id=kwargs.get("subagent_id"),
            session_id=kwargs.get("session_id"),
        )
        self.ensure()
        # 冷启动时第一次请求要等权重进内存，否则用户会看到"model not running"这种假错误。
        # 等多久由请求的 params.wait_s 决定（默认 240s，与界面 INFER_TIMEOUT 同量级）。
        try:
            wait_s = float((req.params or {}).get("wait_s", 240.0))
        except (TypeError, ValueError):
            wait_s = 240.0
        if not self._wait_ready(wait_s):
            reason = self._error or "model not running"
            return InferResult.make_unavailable({"reason": reason, "provider": self.id})
        port = self._port
        extra: dict[str, Any] = {}
        if self._max_tokens is not None:
            extra.setdefault("max_tokens", self._max_tokens)
        # DLC 在清单里声明一次的约束，逐请求带下去；请求里显式给的优先。
        if self._grammar:
            extra.setdefault("grammar", self._grammar)
        if self._json_schema:
            extra.setdefault("json_schema", self._json_schema)
        if extra:
            params = dict(req.params)
            for key, value in extra.items():
                params.setdefault(key, value)
            req = InferRequest.coerce(
                capability=req.capability, persona=req.persona, inputs=req.inputs,
                params=params, model_id=req.model_id,
                subagent_id=req.subagent_id, session_id=req.session_id,
            )
        return port.infer(req, hints=self._hints)


class BuiltinProvider(LlamaBackedProvider):
    """随包内置的母体（Qwen3.5-0.8B）。与 llama_cpp 型 DLC 的唯一区别是"自带"标记。"""

    builtin = True


class DlcProvider(Provider):
    """DLC 提供者：llama_cpp 型复用 :class:`LlamaBackedProvider`，openai_http 型走 HTTP。

    为了少一层继承，这里把两种型都直接实现，构造由 :func:`provider_from_dlc` 决定。
    """

    def __init__(self, spec: Any, *, llamas_dir: Path | None = None, log_suffix: str = "") -> None:
        self._spec = spec
        self._kind = str(getattr(spec, "kind", "llama_cpp"))
        self.id = str(spec.id)
        self.name = str(spec.name)
        self.description = str(getattr(spec, "description", "") or "")
        self.builtin = False
        self.kind = self._kind
        self._prompts = dict(getattr(spec, "prompts", {}) or {})
        self._max_tokens = int(getattr(spec, "max_tokens", 1024) or 1024)
        self._timeout = float(getattr(spec, "timeout_s", 180.0) or 180.0)
        self._grammar = getattr(spec, "grammar", None) or None
        self._json_schema = dict(getattr(spec, "json_schema", None) or {}) or None
        self._base_url = str(getattr(spec, "base_url", "") or "").rstrip("/")
        self._api_key = getattr(spec, "api_key", None)
        self._lock = threading.Lock()
        # llama_cpp 型的真实实现挂在这里
        self._llama: LlamaBackedProvider | None = None
        if self._kind == "llama_cpp":
            model = Path(getattr(spec, "model"))
            config = LlamaServerConfig(
                model_path=model,
                llama_dir=Path(llamas_dir) if llamas_dir else model.parent.parent / "tools" / "llama",
                port=free_port(),
                sessions=int(getattr(spec, "sessions", 4) or 4),
                context_per_session=int(getattr(spec, "context", 16384) or 16384),
                threads=int(getattr(spec, "threads", 8) or 8),
                gpu_layers=int(getattr(spec, "gpu_layers", 0) or 0),
                alias=f"mixai-{self.id}",
                log_path=model.parent / f"engine-{self.id}{log_suffix}.log",
                # 清单声明的超时同时管"加载等待"和"单次生成"：大模型冷启动 + 长文本生成都在这两处。
                request_timeout=self._timeout,
                health_timeout=max(self._timeout * 2.0, 300.0),
            )
            self._llama = LlamaBackedProvider(
                provider_id=self.id,
                name=self.name,
                config=config,
                model_id=self.id,
                builtin=False,
                description=self.description,
                hints=self._prompts,
                max_tokens=self._max_tokens,
                grammar=self._grammar,
                json_schema=self._json_schema,
            )

    # ------------------------------------------------------------ 生命周期
    def ensure(self) -> None:
        if self._llama is not None:
            self._llama.ensure()

    def stop(self) -> None:
        if self._llama is not None:
            self._llama.stop()

    # ------------------------------------------------------------ 状态
    def status(self) -> dict[str, Any]:
        if self._llama is not None:
            return self._llama.status()
        try:
            started = time.monotonic()
            url = f"{self._base_url}/models"
            request = urllib.request.Request(url, headers=self._headers())
            with urllib.request.urlopen(request, timeout=3.0) as response:  # noqa: S310
                json.loads(response.read().decode("utf-8"))
            elapsed = time.monotonic() - started
            return {"stage": "ready", "percent": 100.0, "message": "外部服务可达",
                    "elapsed_s": round(elapsed, 2)}
        except Exception as exc:  # noqa: BLE001
            return {"stage": "error", "percent": 0.0,
                    "message": f"{self._base_url} 不可达：{exc}", "elapsed_s": 0.0}

    def health(self) -> bool:
        if self._llama is not None:
            return self._llama.health()
        return str(self.status().get("stage")) == "ready"

    def model_info(self) -> dict[str, Any]:
        if self._llama is not None:
            info = dict(self._llama.model_info())
            info.setdefault("quant", "")
            return info
        return {"id": self.id, "kind": self._kind, "base_url": self._base_url or None}

    def to_dict(self) -> dict[str, Any]:
        payload = super().to_dict()
        if self._llama is not None:
            payload["model"] = str(self._llama._config.model_path)  # noqa: SLF001 - 同一模块
        payload["base_url"] = self._base_url or None
        return payload

    # ------------------------------------------------------------ 推理
    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def infer(
        self,
        request: InferRequest | Mapping[str, Any] | str | None = None,
        **kwargs: Any,
    ) -> InferResult:
        if self._llama is not None:
            return self._llama.infer(request, **kwargs)
        req = InferRequest.coerce(
            request,
            capability=kwargs.get("capability"),
            persona=kwargs.get("persona"),
            inputs=kwargs.get("inputs"),
            params=kwargs.get("params"),
            model_id=kwargs.get("model_id"),
            subagent_id=kwargs.get("subagent_id"),
            session_id=kwargs.get("session_id"),
        )
        if not self.health():
            detail = {"reason": "dlc unavailable", "provider": self.id,
                      "error": str(self.status().get("message"))}
            return InferResult.make_unavailable(detail)
        # 外部 OpenAI 兼容服务拿不到 token 概率：明确请模型自报一个 confidence，
        # interpret_payload 会把它标成 confidence_source=self_report（不冒充实测值）。
        if "ask_confidence" not in req.params:
            req = InferRequest.coerce(
                capability=req.capability, persona=req.persona, inputs=req.inputs,
                params={**dict(req.params), "ask_confidence": True},
                model_id=req.model_id, subagent_id=req.subagent_id, session_id=req.session_id,
            )
        body = {
            "model": self.id,
            "messages": build_messages(req),
            "temperature": req.params.get("temperature", DEFAULT_SAMPLING["temperature"]),
            "top_p": req.params.get("top_p", DEFAULT_SAMPLING["top_p"]),
            "max_tokens": int(req.params.get("max_tokens", min(self._max_tokens, 1024))),
            "stream": False,
        }
        body.update(dict(DEFAULT_CHAT_OPTIONS))
        if self._json_schema:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "mixai_result",
                                                       "schema": dict(self._json_schema),
                                                       "strict": True}}
        try:
            started = time.perf_counter()
            try:
                payload = _post_json(f"{self._base_url}/chat/completions", body, self._timeout)
            except urllib.error.HTTPError as exc:
                # 不少兼容服务只认 json_object：400 时退一步，别把整个 DLC 判死。
                if exc.code not in (400, 422) or "response_format" not in body:
                    raise
                body["response_format"] = {"type": "json_object"}
                payload = _post_json(f"{self._base_url}/chat/completions", body, self._timeout)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return InferResult.make_unavailable(
                {"reason": "request failed", "provider": self.id, "error": str(exc)}
            )
        detail = {"elapsed_ms": elapsed_ms, "session_id": req.session_id,
                  "provider": self.id, "tokens": payload.get("usage", {})}
        return interpret_payload(payload, req, detail)


def provider_from_dlc(spec: Any, *, llamas_dir: Path | None = None, log_suffix: str = "") -> DlcProvider:
    """把一条 DLC 清单变成提供者对象（不加载权重，加载由 ``ensure()`` 触发）。"""
    return DlcProvider(spec, llamas_dir=llamas_dir, log_suffix=log_suffix)
