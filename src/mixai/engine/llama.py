"""母体端口：把 llama-server 当"权重进程"用（M2）。

一个 llama-server 进程服务全部子体：子体 = 每次请求的 system prompt + 采样参数，
会话 = `-np` 的 slot。本模块只做三件事：拉起、健康检查、发一次 chat/completions。

设计约束（见 docs/实测数据-母体.md）：

- ``-c`` 是**总池**，不是每槽上下文；4 会话 × 4K 必须写 ``-c 16384 -np 4``；
- 必须带 ``chat_template_kwargs.enable_thinking=false``，否则 token 全花在
  ``reasoning_content`` 上、``content`` 为空；
- 请求体必须按 **UTF-8 字节**发送（PowerShell 的字符串 POST 会把中文变成 ``?``）；
- 日志走 stderr，不要用来判成败。

加载进度（M5-A §4）
------------------
冷启动要等 1–4 分钟，界面不能只有 ``model=loading``。:attr:`LlamaModelPort.progress`
是一份**只读快照**（``stage/percent/message/elapsed_s``），由后台读线程按 llama-server
的 stderr 关键词推进：``load_tensors``/``llama_model_loader``/``loading model`` → ``weights``；
``n_slots`` → ``slots``；``model loaded``/``listening on`` 或 ``/health`` 200 → ``ready``。
时间只用来在 ``weights`` 段内把百分比从 10% 慢慢推到 90%，**不用来判阶段**。
"""
from __future__ import annotations

import json
import logging
import math
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .model import (
    DEFAULT_CHAT_OPTIONS,
    DEFAULT_SAMPLING,
    InferRequest,
    InferResult,
    ModelStatus,
)

__all__ = ["LlamaModelPort", "LlamaServerConfig", "free_port"]

_CREATE_NO_WINDOW = 0x08000000

LOG = logging.getLogger("mixai.engine.llama")

#: 阶段 → 该阶段的起始百分比（标准 §4 允许"粗"：spawn 5 / 起来 10 / slots 95 / ready 100）
_STAGE_PERCENT: Mapping[str, float] = {
    "idle": 0.0,
    "spawn": 5.0,
    "weights": 10.0,
    "slots": 95.0,
    "ready": 100.0,
    "error": 0.0,
}

#: 阶段先后：只进不退。stderr 行是并发到达的，一行乱序不能把进度拽回去，
#: 而 ``error`` 优先级最高（已经失败了就别再被"model loaded"拉回 ready）。
_STAGE_RANK: Mapping[str, int] = {
    "idle": 0,
    "spawn": 1,
    "weights": 2,
    "slots": 3,
    "ready": 4,
    "error": 5,
}

#: 读取快照时需要"走秒"的阶段；ready / error / idle 冻结在最后的值。
_LIVE_STAGES = frozenset({"spawn", "weights", "slots"})

#: weights 段的时间标尺：10% 起步，``_WEIGHTS_RAMP_S`` 秒推到 90%，之后封顶等 slots。
#: 150 s 的依据：打包版冷启动实测 114–237 s（docs/交接-2026-12-01.md:173），
#: 让整个等待区间里进度条都在动，又不至于提前喊满。
_WEIGHTS_RAMP_S = 150.0
_WEIGHTS_RAMP_EXP = 0.6
_WEIGHTS_CAP = 90.0


def _weights_percent(seconds: float) -> float:
    """weights 段的时间估算（0 s → 10，150 s → 90，之后一直是 90）。"""
    if seconds <= 0:
        return _STAGE_PERCENT["weights"]
    ratio = min(1.0, float(seconds) / _WEIGHTS_RAMP_S)
    value = _STAGE_PERCENT["weights"] + (
        _WEIGHTS_CAP - _STAGE_PERCENT["weights"]
    ) * (ratio**_WEIGHTS_RAMP_EXP)
    return round(min(_WEIGHTS_CAP, value), 1)


def _classify_line(line: str) -> str | None:
    """一行 llama-server stderr → 证据类别，认不出返回 ``None``。

    这是"判阶段"的唯一依据（**不按时间猜**）。两种构建的措辞都认：

    - 老构建：``llama_model_loader: ...`` / ``load_tensors: ...`` / ``llm_load_tensors: ...``
    - 本机 b12864 实测（models/engine.log）：``load_model: loading model '...'`` →
      ``load_model: initializing, n_slots = 4`` → ``server_run_i: model loaded`` →
      ``server_on_li: listening on http://...``

    注意 ``llama_server: initializing ...`` **不算**证据：它在 25 ms 就打出来了，
    当成 slots 会让进度条在真正读权重之前跳到 95%。
    """
    if not line:
        return None
    text = str(line).strip().lower()
    if not text:
        return None
    for marker in ("model loaded", "listening on", "server is listening"):
        if marker in text:
            return "ready"
    for marker in ("n_slots", "llama threadpool init", "warming up", "warmup"):
        if marker in text:
            return "slots"
    for marker in ("load_tensors", "llama_model_loader", "llm_load_tensors", "loading model"):
        if marker in text:
            return "weights"
    return None



def free_port(host: str = "127.0.0.1") -> int:
    """占一个空闲端口再放掉（llama-server 只接受具体端口号）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


@dataclass(frozen=True)
class LlamaServerConfig:
    """拉起 llama-server 需要的全部参数。"""

    model_path: Path
    llama_dir: Path
    host: str = "127.0.0.1"
    port: int = 0
    sessions: int = 4
    context_per_session: int = 4096
    threads: int = 8
    gpu_layers: int = 0
    alias: str = "mixai"
    health_timeout: float = 300.0
    request_timeout: float = 120.0
    binary: str = "llama-server.exe"
    log_path: Path | None = None

    @property
    def total_context(self) -> int:
        return self.context_per_session * max(1, self.sessions)

    @property
    def binary_path(self) -> Path:
        return self.llama_dir / self.binary


class LlamaModelPort:
    """``ModelPort`` 的 llama.cpp 实现。"""

    def __init__(self, config: LlamaServerConfig, *, model_id: str = "") -> None:
        self.config = config
        self.model_id = model_id or config.model_path.stem
        self._process: subprocess.Popen[bytes] | None = None
        # 会话 → slot：同一个 session 固定落在同一个 llama.cpp 槽上，
        # 这样 KV cache 才能复用（配套 cache_prompt=true）。
        self._slot_of: dict[str, int] = {}
        self._slot_next = 0
        self._slot_lock = threading.Lock()
        self._port: int = config.port or 0
        # 老构建的 llama-server 不认 logprobs；第一次 400 之后就永久降级，别再白跑一趟。
        self._logprobs_ok = True
        self._schema_ok = True  # 服务端是否接受 json_schema；一次 400 后降级为 json_object
        self._log = None
        # ---- 加载进度（M5-A §4）-------------------------------------------
        # 对外只有 progress 快照，字段固定四个：stage/percent/message/elapsed_s。
        # 读侧只拿副本，不阻塞推理，也不在持锁时调用外部。
        self._progress_lock = threading.Lock()
        self._stage = "idle"
        self._percent = 0.0
        self._message = ""
        self._elapsed_s = 0.0
        self._started_at: float | None = None
        self._weights_at: float | None = None
        #: 证据留痕（stage → 触发它的那行 stderr），给报告与排障用，不进快照
        self._evidence: dict[str, str] = {}
        #: 读线程把 stderr 逐行写回日志文件；单独开句柄，避免和子进程抢文件偏移
        self._log_sink = None
        self._log_lock = threading.Lock()
        self._reader: threading.Thread | None = None
        self._reader_stop = threading.Event()
        self._reader_leaked = False

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        cfg = self.config
        if not cfg.model_path.is_file():
            self._fail(f"模型文件不存在：{cfg.model_path}")
            raise FileNotFoundError(f"model not found: {cfg.model_path}")
        if not cfg.binary_path.is_file():
            self._fail(f"llama-server 不存在：{cfg.binary_path}")
            raise FileNotFoundError(f"llama-server not found: {cfg.binary_path}")
        self._begin()
        self._port = cfg.port or free_port(cfg.host)
        argv = [
            str(cfg.binary_path),
            "-m",
            str(cfg.model_path),
            "--host",
            cfg.host,
            "--port",
            str(self._port),
            "-c",
            str(cfg.total_context),
            "-np",
            str(max(1, cfg.sessions)),
            "-t",
            str(cfg.threads),
            "-ngl",
            str(cfg.gpu_layers),
            "--no-warmup",
            "-a",
            cfg.alias,
        ]
        # stderr 必须留在管道里：既写回日志文件、又逐行判加载证据。
        # 原先把 stdout/stderr 一起重定向进文件，进程起来后我们什么都看不到，只能按时间猜。
        stdout: Any = subprocess.DEVNULL
        if cfg.log_path is not None:
            cfg.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log = open(cfg.log_path, "ab")
            # 读线程单独开一个追加句柄，避免父进程和子进程抢同一文件偏移
            self._log_sink = open(cfg.log_path, "ab", buffering=0)
            stdout = self._log
        try:
            self._process = subprocess.Popen(  # noqa: S603 - 参数全由本模块拼装
                argv,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.PIPE,
                creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except OSError as exc:
            self._fail(f"启动 llama-server 失败：{exc}")
            self._close_logs()
            raise
        # 绑进 Job Object：父进程被强杀时系统连带终止它（防孤儿占内存/端口）。
        if os.name == "nt":
            try:
                from .winjob import assign as _assign_job

                _assign_job(self._process)
            except Exception:  # noqa: BLE001 - 绑不上不影响启动
                LOG.debug("Job Object 绑定失败（不影响启动）", exc_info=True)
        self._mark(
            "spawn",
            _STAGE_PERCENT["spawn"],
            f"llama-server 已拉起（pid={getattr(self._process, 'pid', '?')}），等它开始读权重",
        )
        self._start_reader()
        try:
            self._wait_healthy()
        except BaseException:
            # 进程已经退出的失败（启动即崩/超时后仍活着）：
            # 前者立刻收掉读线程与句柄；后者留着读线程把管道抽干，别把句柄关在它脚下。
            if self._process is None or self._process.poll() is not None:
                self._stop_reader(
                    timeout=1.0,
                    stream=getattr(self._process, "stderr", None) if self._process is not None else None,
                )
                self._close_logs()
            raise

    def _wait_healthy(self) -> None:
        deadline = time.monotonic() + self.config.health_timeout
        while time.monotonic() < deadline:
            if self._reader_stop.is_set():
                # 加载途中被 stop() 打断：立刻收尾，别等满超时再报错
                return
            if self._process is not None and self._process.poll() is not None:
                code = self._process.returncode
                self._fail(f"llama-server 提前退出（code {code}），见 {self.config.log_path}")
                raise RuntimeError(
                    f"llama-server exited early (code {code}); "
                    f"see {self.config.log_path}"
                )
            # /health 200 也算"加载完成"证据（标准 §4：两路任一成立），
            # 这样替换构建即便不打印 model loaded 也能从 slots 跳到 ready。
            if self._probe():
                self._mark("ready", _STAGE_PERCENT["ready"], "llama-server 健康检查通过")
                return
            time.sleep(0.25)
        self._fail(f"等健康检查超时（{self.config.health_timeout}s）")
        raise TimeoutError(f"llama-server not healthy within {self.config.health_timeout}s")

    def _probe(self) -> bool:
        try:
            with urllib.request.urlopen(
                f"{self.base_url}/health", timeout=2.0
            ) as response:  # noqa: S310 - 本地回环
                payload = json.loads(response.read().decode("utf-8"))
            return payload.get("status") in {"ok", "ready"}
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def stop(self) -> None:
        process = self._process
        self._process = None
        stream = getattr(process, "stderr", None) if process is not None else None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        # 读线程必须在关句柄前收尾：进程已死，readline 会读到 EOF 自行退出；
        # 万一它还在阻塞（stderr 被别的进程继承等），先等 2 s，再放弃并标记泄漏。
        self._stop_reader(timeout=2.0, stream=stream)
        self._close_logs()
        # 停掉后 stage 回到 idle，而不是 error：这是主动停，不是失败。
        # （失败路径 _fail() 已置 error，error 优先级最高，不会走到这里的 idle）
        if self._stage != "error":
            self._mark("idle", _STAGE_PERCENT["idle"], "已停止")

    def __enter__(self) -> "LlamaModelPort":
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    # --------------------------------------------------------- 加载进度（§4）
    @property
    def progress(self) -> dict[str, Any]:
        """当前加载进度快照（只读副本，线程安全）。

        ``stage`` ∈ spawn/weights/slots/ready/error/idle，``percent`` 0–100 单调递增，
        ``elapsed_s`` 是自 ``start()`` 起的秒数。``weights`` 段内按时间把 10% 推到 90%，
        但**阶段判定只看 stderr 证据**（见 :func:`_classify_line`）。
        """
        now = time.monotonic()
        with self._progress_lock:
            stage = self._stage
            percent = self._percent
            message = self._message
            elapsed = self._elapsed_s
            started = self._started_at
            weights = self._weights_at
        if stage in _LIVE_STAGES and started is not None:
            elapsed = max(0.0, now - started)
            if stage == "weights":
                # 读权重是最长的一段：按时间粗推，只进不退
                anchor = weights if weights is not None else started
                percent = max(percent, _weights_percent(now - anchor))
            elif stage == "slots":
                percent = max(percent, _STAGE_PERCENT["slots"])
        return {
            "stage": stage,
            "percent": round(float(percent), 1),
            "message": message,
            "elapsed_s": round(float(elapsed), 1),
        }

    @property
    def evidence(self) -> dict[str, str]:
        """stage → 触发它的那行 stderr（只读副本，给排障/报告用）。"""
        with self._progress_lock:
            return dict(self._evidence)

    def _begin(self) -> None:
        """一次新的加载：重置进度与证据。"""
        self._reader_stop.clear()
        self._reader_leaked = False
        with self._progress_lock:
            self._stage = "spawn"
            self._percent = _STAGE_PERCENT["spawn"]
            self._message = "准备启动 llama-server"
            self._elapsed_s = 0.0
            self._started_at = time.monotonic()
            self._weights_at = None
            self._evidence = {}

    def _mark(self, stage: str, percent: float, message: str, line: str | None = None) -> bool:
        """推进到 ``stage``；返回是否真的变过。

        规则：``idle`` 是重置（从任何阶段都能回落到未加载）；其余阶段只进不退
        （rank 低于当前阶段的一律忽略），percent 永远取 ``max``。
        """
        with self._progress_lock:
            current = self._stage
            if stage != "idle" and _STAGE_RANK.get(stage, 0) < _STAGE_RANK.get(current, 0):
                return False
            if stage == "weights" and current != "weights":
                self._weights_at = time.monotonic()
            self._stage = stage
            self._percent = max(float(percent), 0.0)
            if stage == "idle":
                # 重置时不保留上一轮的百分比
                self._percent = 0.0
                self._weights_at = None
            self._message = message
            if line:
                self._evidence[stage] = line.strip()
            if self._started_at is not None:
                self._elapsed_s = time.monotonic() - self._started_at
            return stage != current

    def _fail(self, message: str) -> None:
        """加载失败：stage=error、percent=0，消息带上原因。"""
        with self._progress_lock:
            self._stage = "error"
            self._percent = 0.0
            self._message = message
            if self._started_at is not None:
                self._elapsed_s = time.monotonic() - self._started_at

    # ------------------------------------------------------- stderr 读线程
    def _start_reader(self) -> None:
        stream = getattr(self._process, "stderr", None)
        if stream is None:  # 假进程/无管道：没有可读的 stderr
            return
        thread = threading.Thread(
            target=self._pump,
            args=(stream,),
            name=f"llama-stderr-{self._port or 0}",
            daemon=True,
        )
        self._reader = thread
        thread.start()

    def _pump(self, stream: Any) -> None:
        """逐行读 stderr：写回日志文件，并按关键词推进进度。"""
        try:
            for raw in iter(stream.readline, b""):
                if self._reader_stop.is_set():
                    break
                if not raw:
                    break
                try:
                    line = raw.decode("utf-8", "replace")
                except AttributeError:  # 测试替身直接给 str
                    line = str(raw)
                try:
                    self._write_log(line)
                    self._on_line(line)
                except Exception:  # noqa: BLE001 - 单行处理失败不能杀掉整条读线程
                    LOG.debug("failed to handle stderr line", exc_info=True)
        except (OSError, ValueError):
            # 管道被关掉（stop() 或进程自己退出）不是错误
            pass

    def _on_line(self, line: str) -> None:
        kind = _classify_line(line)
        if kind == "weights":
            self._mark("weights", _STAGE_PERCENT["weights"], "正在读权重", line)
        elif kind == "slots":
            self._mark("slots", _STAGE_PERCENT["slots"], "初始化槽位", line)
        elif kind == "ready":
            # 只推进到 ready 的"已加载"语义；/health 由 _wait_healthy 再确认
            self._mark("ready", _STAGE_PERCENT["ready"], "模型已加载", line)

    def _write_log(self, line: str) -> None:
        sink = self._log_sink
        if sink is None:
            return
        text = line if str(line).endswith("\n") else str(line) + "\n"
        try:
            with self._log_lock:
                try:
                    sink.write(text.encode("utf-8", "replace"))  # 二进制追加句柄
                except TypeError:  # 文本句柄
                    sink.write(text)
        except (OSError, ValueError):
            pass

    def _stop_reader(self, timeout: float = 2.0, stream: Any = None) -> None:
        """让读线程尽快退出：置哨兵 → 关掉 stderr 管道逼出 EOF → 有界 join。"""
        thread = self._reader
        if thread is None:
            return
        self._reader_stop.set()
        if stream is None and self._process is not None:
            stream = getattr(self._process, "stderr", None)
        if stream is not None:
            try:
                stream.close()  # 关管道比等下一行 stderr 快得多
            except (OSError, ValueError):
                pass
        if thread is not threading.current_thread():
            thread.join(timeout=timeout)
            if thread.is_alive():
                # 真退不掉（极少见）：留个记号，不伪装成功；线程是 daemon，不挡进程退出
                self._reader_leaked = True
        self._reader = None

    def _close_logs(self) -> None:
        if self._log is not None:
            try:
                self._log.close()
            except (OSError, ValueError):
                pass
            self._log = None
        if self._log_sink is not None:
            try:
                self._log_sink.close()
            except (OSError, ValueError):
                pass
            self._log_sink = None

    @property
    def reader_leaked(self) -> bool:
        """上一次 ``stop()`` 是否没能让读线程在超时内退出。"""
        return self._reader_leaked

    @property
    def base_url(self) -> str:
        return f"http://{self.config.host}:{self._port}"

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    # ------------------------------------------------------------ ModelPort
    def health(self) -> bool:
        return self.running and self._probe()

    def slot_for(self, session_id: str | None) -> int | None:
        """session → slot 的稳定映射。

        槽数 = ``config.sessions``；超出的会话按取模复用。每次请求都带完整 messages，
        不依赖槽上残留上下文，所以复用只是排队，不会串味。
        """
        total = max(1, int(self.config.sessions))
        if not session_id:
            return None
        with self._slot_lock:
            slot = self._slot_of.get(session_id)
            if slot is None:
                slot = self._slot_next % total
                self._slot_next += 1
                self._slot_of[session_id] = slot
            return slot

    def infer(
        self,
        request: InferRequest | Mapping[str, Any] | str | None = None,
        *,
        capability: str | None = None,
        persona: str | None = None,
        inputs: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        model_id: str | None = None,
        subagent_id: str | None = None,
        session_id: str | None = None,
        hints: Mapping[str, str] | None = None,
    ) -> InferResult:
        req = InferRequest.coerce(
            request,
            capability=capability,
            persona=persona,
            inputs=inputs,
            params=params,
            model_id=model_id,
            subagent_id=subagent_id,
            session_id=session_id,
        )
        if not self.health():
            return InferResult.make_unavailable({"reason": "model not running"})
        if _payload_is_blank(req.inputs):
            # 空串/纯空白没什么可判断的：以前这一路会把 "" 直接喂给模型，模型只能瞎猜一个
            # 标签回来（KI-001 的一部分）。这里在发请求前就弃权，detail 里不给 elapsed_ms，
            # 好让验收脚本能证明"根本没打模型"。
            return InferResult.make_abstain(
                None, None, {"reason": "empty input", "confidence_source": "none"}
            )
        body = {
            "messages": build_messages(req, hints),
            "temperature": req.params.get("temperature", DEFAULT_SAMPLING["temperature"]),
            "top_p": req.params.get("top_p", DEFAULT_SAMPLING["top_p"]),
            "top_k": req.params.get("top_k", DEFAULT_SAMPLING["top_k"]),
            "seed": req.params.get("seed", DEFAULT_SAMPLING["seed"]),
            "max_tokens": int(req.params.get("max_tokens", DEFAULT_SAMPLING["max_tokens"])),
            "stream": False,
        }
        body.update(dict(DEFAULT_CHAT_OPTIONS))
        grammar = req.params.get("grammar")
        if isinstance(grammar, str) and grammar.strip():
            # 显式 GBNF 是最高优先级。实测 llama-server 在有 response_format 时会忽略 grammar
            # （json_object 甚至会把输出压成别的形状），所以声明了 grammar 就不同时发 response_format。
            body.pop("response_format", None)
            body["grammar"] = grammar
        else:
            fmt = _structured_format(req)
            if fmt is not None:
                # 约束解码：把"标签越界"从概率问题变成不可能（服务端不认时会自动降级，见 _chat）。
                body["response_format"] = fmt
        if self._logprobs_ok:
            # 置信度要"可核"，就得是实测概率而不是模型自报的数字。
            # 多要 5 个候选 token 的概率，只用来看分布，不进提示词。
            body["logprobs"] = True
            body["top_logprobs"] = int(req.params.get("top_logprobs", _DEFAULT_TOP_LOGPROBS))
        slot = self.slot_for(req.session_id)
        if slot is not None:
            body["id_slot"] = slot
            body["cache_prompt"] = True
        try:
            started = time.perf_counter()
            payload = self._chat(body)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return InferResult.make_unavailable({"reason": "request failed", "error": str(exc)})
        detail: dict[str, Any] = {
            "elapsed_ms": elapsed_ms,
            "tokens": payload.get("usage", {}),
            "slot": slot,
            "session_id": req.session_id,
        }
        # 解析 / 白名单 / 置信度 / 阈值这一整套语义只有一份实现（interpret_payload），
        # 本地 llama.cpp 提供者与 DLC 提供者（含外部 OpenAI 兼容服务）共用，避免两条路漂移。
        return interpret_payload(payload, req, detail)

    def _chat(self, body: dict[str, Any]) -> dict[str, Any]:
        """发一次 chat/completions；可选字段不被服务端接受时逐级降级重试。

        降级顺序刻意排成 grammar → json_schema → logprobs：
        先丢"最外层的额外约束"，再丢"结构化输出"，最后才丢"置信度依据"，
        这样即便某个老版本 llama.cpp 只认 json_object，也还能拿到标签。
        """
        url = f"{self.base_url}/v1/chat/completions"
        attempt = dict(body)
        while True:
            try:
                return _post_json(url, attempt, self.config.request_timeout)
            except urllib.error.HTTPError as exc:
                if exc.code not in (400, 422):
                    raise
                nxt = dict(attempt)
                if "grammar" in nxt:
                    nxt.pop("grammar", None)
                    note = "grammar"
                elif isinstance(nxt.get("response_format"), Mapping) and nxt["response_format"].get("type") == "json_schema":
                    nxt["response_format"] = {"type": "json_object"}
                    self._schema_ok = False
                    note = "json_schema"
                elif "logprobs" in nxt:
                    nxt.pop("logprobs", None)
                    nxt.pop("top_logprobs", None)
                    self._logprobs_ok = False
                    note = "logprobs"
                else:
                    raise
                LOG.warning("llama-server 拒绝 %s（HTTP %s），已降级重试", note, exc.code)
                attempt = nxt

    # ------------------------------------------------------------ 提示词
    def _messages(self, req: InferRequest) -> list[dict[str, str]]:
        """薄委托：真正的拼装在模块级 :func:`build_messages`（DLC 提供者复用）。"""
        return build_messages(req)


def build_messages(
    req: InferRequest, hints: Mapping[str, str] | None = None
) -> list[dict[str, str]]:
    """system = 子体 prompt + 输出契约；user = 输入的 JSON。

    这是"自然语言 → 标签语言"的**唯一提示词出口**：本地母体、DLC（含外部
    OpenAI 兼容服务）都从这里取，保证换模型不换语义。``hints`` 是 DLC 声明的
    能力提示词覆盖（按 capability 覆盖默认那段输出契约）。
    """
    table = hints if hints else _CAPABILITY_HINTS
    instructions = table.get(req.capability) or _CAPABILITY_HINTS.get(
        req.capability, _CAPABILITY_HINTS["classify"]
    )
    system_parts = [part.strip() for part in (req.persona or "").split("\n---\n") if part.strip()]
    system_parts.append(instructions)
    labels: Sequence[str] = tuple(
        req.params.get("labels") or req.params.get("choices") or ()
    )
    if req.params.get("ask_confidence"):
        # 只有"拿不到 logprobs 的外部服务"才走这条：让模型自己报数，并在 detail 里标明来源。
        system_parts.append('另外，在 JSON 里加一个 "confidence": 0~1 的数字，表示你有多大把握。')
    if labels:
        allowed = "、".join(str(x) for x in labels)
        system_parts.append(
            "可选取值（必须原样使用其中之一，不得自造、不得抄写占位符）：" + allowed
        )
        if req.capability == "extract":
            field = str(req.params.get("field") or "").strip() or "label"
            system_parts.append(
                "只输出一个 JSON 对象，键名与上面示例输出完全一致（不要改成 label）："
                f"{field} 必须取上面列出的一项，其余字段照示例抽取，抽不到的字段写 null。"
            )
        else:
            system_parts.append(
                "只输出一个 JSON 对象，键名固定为 label；取值必须是上面列出的一项；"
                "输入与任何一项都不沾边时，把 label 写成 null。"
            )
    user = json.dumps(dict(req.inputs), ensure_ascii=False, sort_keys=True)
    return [
        {"role": "system", "content": "\n".join(system_parts)},
        {"role": "user", "content": user},
    ]


def interpret_payload(
    payload: Mapping[str, Any],
    req: InferRequest,
    detail: dict[str, Any],
) -> InferResult:
    """把一次 chat/completions 的原始应答翻译成 :class:`InferResult`。

    解析失败→abstain、label 为空→abstain、不在白名单→abstain、置信度不可得→abstain、
    低于阈值→abstain（带 candidate_label）。**永远不再兜底成 1.0 的 ok。**
    """
    content = _extract_content(payload)
    parsed = _parse_json_object(content)
    if parsed is None:
        detail.update({"reason": "unparsable content",
                       "content": content[:200],
                       "confidence_source": "none"})
        return InferResult.make_abstain(None, None, detail)
    detail["raw"] = parsed
    if req.capability == "extract":
        # extract 的价值就是"一次回多个字段"：只挑出一个 label 会把 claim/usable 丢掉。
        detail["fields"] = {
            str(key): value for key, value in parsed.items() if str(key) != "confidence"
        }
    label = _pick_label(parsed, req.params)
    if label is None:
        detail.update({"reason": "model abstained", "confidence_source": "none"})
        return InferResult.make_abstain(None, None, detail)
    allowed_labels = tuple(req.params.get("labels") or req.params.get("choices") or ())
    if allowed_labels:
        normalized = {str(x).strip().lower() for x in allowed_labels}
        if str(label).strip().lower() not in normalized:
            detail.update({"reason": "label not in allowed set",
                           "confidence_source": "none"})
            return InferResult.make_abstain(None, None, detail)
    confidence, confidence_detail = _confidence(
        payload, parsed, str(label), [str(x) for x in allowed_labels]
    )
    threshold = _confidence_threshold(req.params)
    detail.update(confidence_detail)
    detail["confidence_threshold"] = threshold
    if confidence is None:
        detail["reason"] = "confidence unavailable"
        return InferResult.make_abstain(None, None, detail)
    if confidence < threshold:
        detail["reason"] = (
            f"confidence {confidence:.3f} below threshold {threshold:.2f}"
        )
        detail["candidate_label"] = str(label)
        return InferResult.make_abstain(None, None, detail)
    return InferResult.make_ok(str(label), max(0.0, min(1.0, confidence)), detail)


_CAPABILITY_HINTS: Mapping[str, str] = {
    # 这些提示词里**不再要求模型输出 confidence**：置信度改由 logprobs 实测，
    # 让模型自己报一个数只会得到"每次都 0.9"（KI-001 根因之一）。
    "classify": (
        "你是判据执行器。先读输入，再依据上面的判据从可选取值里挑一项，只输出 JSON 对象："
        '{"label": "<可选取值之一>"}。'
        "label 必须是真实标签（不是占位符）；判断不了就把 label 写成 null。"
        "不要解释，不要多余字段。"
    ),
    "score": (
        '你是打分器。按上面的判据给输入打分，只输出 JSON 对象：{"value": <数值>}。'
        "不要解释，不要多余字段。"
    ),
    "extract": (
        "你是字段抽取器。从输入里抽取所需字段，只输出 JSON 对象：键名与上面示例一致，"
        "抽不到的字段写 null。不要解释，不要多余字段。"
    ),
    "rank": (
        '你是排序器。按上面的判据给输入排序，只输出 JSON 对象：{"order": [<按序的标识>...]}。'
    ),
    "generate": (
        '你是文本生成器。按上面的要求生成，只输出 JSON 对象：{"text": "<结果>"}。'
    ),
}


def _post_json(url: str, body: Mapping[str, Any], timeout: float) -> dict[str, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return json.loads(response.read().decode("utf-8"))


def _extract_content(payload: Mapping[str, Any]) -> str:
    choices = payload.get("choices") or []
    if not choices:
        return ""
    message = (choices[0] or {}).get("message") or {}
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # 有些构建把 content 拆成块
        return "".join(
            str(chunk.get("text", "")) for chunk in content if isinstance(chunk, Mapping)
        )
    return ""


def _parse_json_object(text: str) -> dict[str, Any] | None:
    """从模型输出里抠出第一个 JSON 对象（容忍 ``` 围栏和前后废话）。"""
    if not text:
        return None
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = [line for line in stripped.splitlines() if not line.strip().startswith("```")]
        stripped = "\n".join(lines).strip()
    try:
        value = json.loads(stripped)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(stripped[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


# ---------------------------------------------------------------------------
# 置信度与弃权（KI-001 的修复面）
#
# 旧行为：模型自报 confidence，缺省兜底 1.0 → 任何输入都是 "ok + 0.9"，
# 子体 guard 里写的 confidence_threshold 等于没有。新行为分三层：
#   1) 空输入不发请求，直接弃权；
#   2) 置信度优先取 llama-server 回传的 token 概率（标签那几个 token 的联合概率），
#      拿不到才退回模型自报，两者都没有就弃权（不再兜底 1.0）；
#   3) 低于阈值一律 abstain，候选标签留在 detail.candidate_label 里，别伪装成结论。
# ---------------------------------------------------------------------------

#: 置信度阈值缺省值；各子体的 ``guard.confidence_threshold`` 会覆盖它。
DEFAULT_CONFIDENCE_THRESHOLD = 0.45

#: 向引擎多要几个候选 token 的概率：只用于排障与展示，不进提示词。
_DEFAULT_TOP_LOGPROBS = 5


def _is_blank(value: Any) -> bool:
    """只看"有没有内容"：None 与纯空白字符串算空；数字 0、False 不算。"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _payload_is_blank(inputs: Mapping[str, Any]) -> bool:
    if not inputs:
        return True
    return all(_is_blank(value) for value in inputs.values())


def _pick_label(parsed: Mapping[str, Any], params: Mapping[str, Any]) -> Any:
    """按 ``decode.field`` 取标签；子体没声明字段时按历史顺序兜底。"""
    field = params.get("field")
    if isinstance(field, str) and field and not _is_blank(parsed.get(field)):
        return _text_or_none(parsed[field])
    for key in ("label", "result", "value", "text", "advice", "answer", "content"):
        if not _is_blank(parsed.get(key)):
            return _text_or_none(parsed[key])
    return None


# 小模型被要求"拿不准写 null"时，常把 null 写成字符串 "null"/"None"/"—"。
# 这些不是标签，应当按弃权处理；否则会落到白名单校验，报成 "label not in allowed set"，
# 让"模型主动弃权"和"模型答了个野标签"这两种情况在 trace 里分不出来。
_NULL_LIKE = frozenset(
    {"null", "none", "nil", "n/a", "na", "unknown", "无", "无法判断", "不确定", "—", "-", "?"}
)


def _text_or_none(value: Any) -> Any:
    if isinstance(value, str) and value.strip().lower() in _NULL_LIKE:
        return None
    return value


def _confidence_threshold(params: Mapping[str, Any]) -> float:
    raw = params.get("confidence_threshold")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_CONFIDENCE_THRESHOLD
    if not math.isfinite(value):
        return DEFAULT_CONFIDENCE_THRESHOLD
    return max(0.0, min(1.0, value))


def _token_prob(token: Any) -> float | None:
    """token 的概率；logprob 是 ln 概率，转成 0~1。"""
    if not isinstance(token, Mapping):
        return None
    raw = token.get("logprob")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    if not math.isfinite(value):
        return None
    return math.exp(max(-20.0, min(0.0, value)))


def _token_texts(tokens: Sequence[Any]) -> list[str]:
    texts: list[str] = []
    for token in tokens:
        text = ""
        if isinstance(token, Mapping):
            for key in ("token", "text"):
                candidate = token.get(key)
                if isinstance(candidate, str):
                    text = candidate
                    break
        texts.append(text)
    return texts


def _match_choice(text: str, allowed: Sequence[str]) -> str | None:
    """把这个 token 文本对到候选标签上（token 可能是标签的首字，如 '泛' → '泛化'）。"""
    if not text:
        return None
    for choice in allowed:
        if not isinstance(choice, str) or not choice:
            continue
        if text == choice or text.startswith(choice) or choice.startswith(text):
            return choice
    return None


def _label_share(tokens: Sequence[Any], label: str, allowed: Sequence[str]) -> float | None:
    """标签在"候选集合内部"占的份额：p(标签) / 所有候选标签的 p 之和。

    为什么要这个而不是 p(标签)：0.8B 输出 JSON 模板时，标签 token 的绝对概率会被上下文
    摊薄（长 claim 之后只剩 0.4~0.6），但"在五个候选里挑中它的相对把握"往往很高。
    guard 里的 confidence_threshold=0.7 是按"相对把握"标定的，用绝对概率去卡会把
    正确答案也全部弃权掉（验收 A5 就是这么挂的）。这是近似值，不是概率论的严格后验，
    detail.confidence_basis 会写明 label_share，便于核对。
    """
    if len(allowed) < 2 or not label:
        return None
    texts = _token_texts(tokens)
    for index, text in enumerate(texts):
        if text != label:
            continue
        token = tokens[index]
        if not isinstance(token, Mapping):
            return None
        label_prob = _token_prob(token)
        if label_prob is None:
            return None
        alternatives = token.get("top_logprobs") or []
        mass_allowed = 0.0
        mass_label = 0.0
        seen_label = False
        owners: set[str] = set()
        for alt in alternatives:
            alt_text = _token_texts([alt])[0]
            probability = _token_prob(alt)
            if probability is None:
                continue
            owner = _match_choice(alt_text, allowed)
            if owner is None:
                continue
            owners.add(owner)
            mass_allowed += probability
            if owner == label:
                mass_label += probability
                seen_label = True
        if not seen_label:
            # top_logprobs 没给到标签自己（极端情况），退化成绝对概率，别静默算错。
            return None
        if len(owners) < 2:
            # 候选里只冒出这一个标签：份额必然是 1.0，那是"没有对照"而不是"很有把握"，
            # 交给 _label_joint_prob 用实测概率说话（曾因此把置信度算成 1.0）。
            return None
        if mass_allowed <= 0:
            return None
        return max(0.0, min(1.0, mass_label / mass_allowed))
    return None


def _label_joint_prob(tokens: Sequence[Any], label: str) -> float | None:
    """标签那一段 token 的联合概率。

    找法：把 token 拼回文本，用带引号的 ``"标签"`` 定位（避免撞上键名或别的字段），
    再把覆盖该区间的 token 概率相乘。比"整段输出的几何平均"更贴近"模型对这个标签
    有多确信"——括号和键名几乎必出，会把平均值顶高。
    """
    if not label or not tokens:
        return None
    texts = _token_texts(tokens)
    joined = "".join(texts)
    start = -1
    needle = ""
    for candidate in (json.dumps(label, ensure_ascii=False), label):
        start = joined.rfind(candidate)
        if start >= 0:
            needle = candidate
            break
    if start < 0:
        return None
    end = start + len(needle)
    joint = 1.0
    hit = False
    cursor = 0
    for token, text in zip(tokens, texts):
        next_cursor = cursor + len(text)
        if next_cursor > start and cursor < end:
            probability = _token_prob(token)
            if probability is None:
                return None
            joint *= probability
            hit = True
        cursor = next_cursor
    return joint if hit else None


def _geom_mean_prob(tokens: Sequence[Any]) -> float | None:
    """整段输出的几何平均 token 概率：拿不到标签区间时的退路。"""
    probs = [p for p in (_token_prob(token) for token in tokens) if p is not None]
    if not probs:
        return None
    return math.exp(sum(math.log(p) for p in probs) / len(probs))


def _confidence(
    payload: Mapping[str, Any],
    parsed: Mapping[str, Any],
    label: str,
    allowed: Sequence[str] = (),
) -> tuple[float | None, dict[str, Any]]:
    """算置信度，并说清它是从哪来的（界面与验收都要能核对）。

    优先级：候选内份额（label_share）> 标签 token 联合概率 > 整段几何平均 > 模型自报。
    份额优先的原因见 _label_share 的注释：绝对概率会被长上下文摊薄，guard 的 0.7 阈值
    对不上；份额是"五个候选里挑中它的相对把握"，跟阈值的语义一致。
    """
    choices = payload.get("choices") or []
    tokens: list[Any] = []
    if choices and isinstance(choices[0], Mapping):
        logprobs = choices[0].get("logprobs")
        if isinstance(logprobs, Mapping):
            tokens = list(logprobs.get("content") or [])
    if tokens:
        share = _label_share(tokens, label, allowed)
        label_prob = _label_joint_prob(tokens, label)
        content_mean = _geom_mean_prob(tokens)
        if share is not None:
            return max(0.0, min(1.0, share)), {
                "confidence_source": "logprobs",
                "confidence_basis": "label_share",
                "confidence_detail": {
                    "label_prob": None if label_prob is None else round(label_prob, 4),
                    "content_geom_mean": (
                        None if content_mean is None else round(content_mean, 4)
                    ),
                    "n_tokens": len(tokens),
                },
            }
        measured = label_prob if label_prob is not None else content_mean
        if measured is not None:
            basis = "label_tokens" if label_prob is not None else "content_tokens"
            return max(0.0, min(1.0, measured)), {
                "confidence_source": "logprobs",
                "confidence_basis": basis,
                "confidence_detail": {
                    "label_prob": None if label_prob is None else round(label_prob, 4),
                    "content_geom_mean": (
                        None if content_mean is None else round(content_mean, 4)
                    ),
                    "n_tokens": len(tokens),
                },
            }
    self_report = parsed.get("confidence")
    if isinstance(self_report, bool) or not isinstance(self_report, (int, float)):
        return None, {"confidence_source": "none"}
    value = float(self_report)
    if not math.isfinite(value):
        return None, {"confidence_source": "none"}
    return max(0.0, min(1.0, value)), {"confidence_source": "self_report"}

def _structured_format(req: InferRequest) -> dict[str, Any] | None:
    """本次请求该用什么结构化输出约束（None = 用默认的 json_object）。

    优先级：请求里的 `response_format` > `json_schema` > `grammar`（顶层传，故返回 None）
    > 由允许标签自动推导。自动推导是最常用的一档：只要子体声明了 `decode.choices`，
    label 字段就只能落在白名单里，模型没法再吐一个"null"字符串糊弄过去。
    """
    params = req.params or {}
    explicit = params.get("response_format")
    if isinstance(explicit, Mapping):
        return dict(explicit)
    schema = params.get("json_schema")
    if isinstance(schema, Mapping) and schema:
        return {"type": "json_schema",
                "json_schema": {"name": "mixai_result", "schema": dict(schema), "strict": True}}
    grammar = params.get("grammar")
    if isinstance(grammar, str) and grammar.strip():
        return None  # grammar 走顶层字段，由 infer() 直接塞进 body
    auto = _label_schema(req)
    if auto is None:
        return None
    return {"type": "json_schema",
            "json_schema": {"name": "mixai_label", "schema": auto, "strict": True}}


def _label_schema(req: InferRequest) -> dict[str, Any] | None:
    """把 `params.choices/labels` + `params.field` 变成一个只约束标签键的 JSON Schema。"""
    params = req.params or {}
    labels = tuple(params.get("labels") or params.get("choices") or ())
    if not labels:
        return None
    field = str(params.get("field") or "label")
    enum: list[Any] = [str(x) for x in labels]
    enum.append(None)  # 允许显式弃权（JSON null），它会被 interpret_payload 当成 abstain
    return {
        "type": "object",
        "properties": {field: {"type": ["string", "null"], "enum": enum}},
        "required": [field],
        # 其它字段放行：extract 还要写 claim，classify 可能写 confidence；
        # 约束只落在标签键上，不误伤别的输出。
        "additionalProperties": True,
    }
