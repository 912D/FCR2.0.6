"""W2：母体（GGUF）获取 —— 计划、断点续传、校验。

只依赖标准库。三条硬约束来自 ``docs/M5-A-验收标准.md`` 第 3 节：

1. 本地文件名、大小、sha256 **一律读 ``models/MODEL.lock``**，本模块不写第二份常量；
2. 下载先写 ``<dest>.part``，用 ``Range: bytes=<已下载>-`` 续传；服务端回 200
   （不支持 Range）时清空 ``.part`` 从头写；
3. 下完算 sha256，不符就删 ``.part`` 与目标并**只重试一次**，再不符抛
   :class:`BootstrapError`（``code="CHECKSUM_MISMATCH"``）。

镜像顺序默认 ``hf-mirror.com`` → ``huggingface.co``，可用 lock 里的
``mirrors`` 或环境变量 ``MIXAI_MODEL_MIRRORS``（逗号分隔）覆盖；lock 里有
``urls`` 则整表优先。``urls`` 为空时只用默认镜像。

HTTP 层接线建议（``app.py`` 属 lead，本模块不改它，只提供数据）::

    GET  /api/bootstrap          -> {"ok": True, "need_download": ..., "plan": plan.as_dict()}
    POST /api/bootstrap/start    -> job.start(); {"ok": True, "started": ...}
    GET  /api/bootstrap/progress -> job.status()

``plan.need_download`` 为假时前端直接显示"母体已就绪，去主界面"。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

__all__ = [
    "BootstrapError",
    "BootstrapJob",
    "BootstrapPlan",
    "DEFAULT_MIRRORS",
    "MODEL_REMOTE_PATH",
    "Progress",
    "REMOTE_PATH",
    "REMOTE_PATH_CANONICAL",
    "USER_AGENT",
    "download",
    "plan",
    "read_lock",
    "sha256_file",
]

#: 有的 CDN 会挑 UA（没有 UA 直接 403），所以固定一个可辨认的。
USER_AGENT = "MixAI/2.0 (+https://example.invalid)"

#: 默认镜像顺序：国内镜像优先，官方兜底。可被 lock/环境变量覆盖，但顺序不变。
DEFAULT_MIRRORS: tuple[str, ...] = ("https://hf-mirror.com", "https://huggingface.co")

#: 网络类错误的重试退避（秒）。曲线要短：首启时用户就坐在屏幕前等。
_RETRY_BACKOFF: tuple[float, ...] = (2.0, 5.0, 10.0)

#: 这些错误说明"内容不对"，重试没有意义（要重新下整份）。
_CHECKSUM_CODES: frozenset[str] = frozenset({"CHECKSUM_MISMATCH"})

#: 验收标准第 3 节原文里的远端路径（远端文件名写作小写 b）。
#: 实测：hf-mirror 对这条路径回 404，**大写 B 才回 206**（见下方 _CANONICAL）。
#: 保留它作为兜底，真正默认先用能用的那条。
REMOTE_PATH = "/ggml-org/Qwen3.5-0.8B-GGUF/resolve/main/qwen3.5-0.8B-Q8_0.gguf"

#: 远端仓库里真实存在的文件名（大写 B）。2026-12-01 用 Range 探测确认：
#: 200/206 + Content-Range: bytes 0-15/833590240 + GGUF 魔数。
REMOTE_PATH_CANONICAL = "/ggml-org/Qwen3.5-0.8B-GGUF/resolve/main/Qwen3.5-0.8B-Q8_0.gguf"

#: 兼容别名（旧草稿里叫过 MODEL_REMOTE_PATH）。
MODEL_REMOTE_PATH = REMOTE_PATH

#: 进度阶段（成功路径严格按 connect → download → verify → done）。
STAGES: tuple[str, ...] = ("plan", "connect", "download", "verify", "done", "error")

#: ``MODEL.lock`` 里本模块离不开的字段：id 用于展示，file 决定落点，
#: sha256/size_bytes 决定校验。缺一个都算 BAD_LOCK。
REQUIRED_LOCK_FIELDS: tuple[str, ...] = ("id", "file", "sha256", "size_bytes")

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

#: 算 sha256 时的读块大小（与下载块大小无关）。
_HASH_CHUNK = 1 << 20


class BootstrapError(Exception):
    """母体获取失败。``code`` 一律大写下划线，便于前端/日志直接判等。"""

    def __init__(
        self,
        message: str,
        code: str = "INTERNAL",
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code or "INTERNAL")
        self.detail: dict[str, Any] = dict(detail or {})

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": str(self)}
        if self.detail:
            payload["detail"] = dict(self.detail)
        return payload


@dataclass
class Progress:
    """一次进度快照。字段名与顺序按验收标准第 3 节，别改名。"""

    stage: str = "plan"
    done: int = 0
    total: int = 0
    speed_bps: float = 0.0
    eta_s: float = 0.0
    message: str = ""
    error: str = ""

    @property
    def percent(self) -> float:
        """0–100；``total`` 未知时按 0 算，绝不除零。"""
        if self.total <= 0:
            return 0.0
        return max(0.0, min(100.0, 100.0 * self.done / self.total))

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "done": int(self.done),
            "total": int(self.total),
            "speed_bps": round(float(self.speed_bps), 1),
            "eta_s": round(float(self.eta_s), 1),
            "message": self.message,
            "error": self.error,
            "percent": round(self.percent, 2),
        }


@dataclass
class BootstrapPlan:
    """下载计划。``need_download``/``urls``/``size``/``sha256``/``dest``/``reason``
    是验收标准点名的字段，其余是给命令行与 HTTP 层用的补充。
    """

    need_download: bool
    urls: list[str]
    size: int
    sha256: str
    dest: Path
    reason: str
    model_id: str = ""
    part: Path | None = None
    present_bytes: int = 0

    def __post_init__(self) -> None:
        self.dest = Path(self.dest)
        if self.part is None:
            self.part = self.dest.with_name(self.dest.name + ".part")
        else:
            self.part = Path(self.part)

    def as_dict(self) -> dict[str, Any]:
        return {
            "need_download": bool(self.need_download),
            "urls": list(self.urls),
            "size": int(self.size),
            "sha256": self.sha256,
            "dest": str(self.dest),
            "part": str(self.part),
            "reason": self.reason,
            "model_id": self.model_id,
            "present_bytes": int(self.present_bytes),
        }


# --------------------------------------------------------------------- 读 lock

def read_lock(lock_path: str | os.PathLike[str]) -> dict[str, Any]:
    """读 ``MODEL.lock`` 并校验必需字段；任何问题都转 :class:`BootstrapError`。

    返回**原样**的 dict（含 ``runtime.decode`` 等），调用方要用什么自己取。
    """
    path = Path(lock_path)
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise BootstrapError(
            f"读不到 MODEL.lock：{path}（{exc}）",
            "BAD_LOCK",
            detail={"path": str(path), "reason": type(exc).__name__},
        ) from exc
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BootstrapError(
            f"MODEL.lock 不是合法 JSON：{path}（第 {exc.lineno} 行）",
            "BAD_LOCK",
            detail={"path": str(path), "reason": "JSONDecodeError"},
        ) from exc
    if not isinstance(doc, dict):
        raise BootstrapError(
            f"MODEL.lock 顶层必须是对象，实际是 {type(doc).__name__}",
            "BAD_LOCK",
            detail={"path": str(path)},
        )

    missing = [key for key in REQUIRED_LOCK_FIELDS if not doc.get(key)]
    if missing:
        raise BootstrapError(
            f"MODEL.lock 缺字段：{', '.join(missing)}",
            "BAD_LOCK",
            detail={"path": str(path), "missing": missing},
        )

    sha = str(doc["sha256"])
    if not _SHA256_RE.match(sha):
        raise BootstrapError(
            f"MODEL.lock 的 sha256 不是 64 位十六进制：{sha!r}",
            "BAD_LOCK",
            detail={"path": str(path), "sha256": sha},
        )
    try:
        size = int(doc["size_bytes"])
    except (TypeError, ValueError) as exc:
        raise BootstrapError(
            f"MODEL.lock 的 size_bytes 不是整数：{doc['size_bytes']!r}",
            "BAD_LOCK",
            detail={"path": str(path)},
        ) from exc
    if size <= 0:
        raise BootstrapError(
            f"MODEL.lock 的 size_bytes 必须为正：{size}",
            "BAD_LOCK",
            detail={"path": str(path), "size_bytes": size},
        )
    normalized = dict(doc)
    normalized["sha256"] = sha.lower()
    normalized["size_bytes"] = size
    return normalized


# --------------------------------------------------------------------- 计划

def _split_mirrors(raw: str) -> list[str]:
    return [part.strip().rstrip("/") for part in raw.split(",") if part.strip()]


def _mirrors_from(
    lock: Mapping[str, Any],
    override: Iterable[str] | None,
) -> list[str]:
    """镜像优先级：参数 > 环境变量 > lock.mirrors > 默认。"""
    if override is not None:
        return [str(m).rstrip("/") for m in override if str(m).strip()]
    env = os.environ.get("MIXAI_MODEL_MIRRORS", "")
    if env.strip():
        parsed = _split_mirrors(env)
        if parsed:
            return parsed
    locked = lock.get("mirrors")
    if isinstance(locked, list):
        parsed = [str(m).rstrip("/") for m in locked if str(m).strip()]
        if parsed:
            return parsed
    return list(DEFAULT_MIRRORS)


def _url_paths(lock: Mapping[str, Any], url_path: str | None) -> list[str]:
    """远端路径候选：显式参数 > lock.url_path > 实测可用名 > 标准原文名。

    标准第 3 节把远端文件名写成小写 b，但 hf-mirror 实际只认大写 B；
    两条都留着，能用的排前面，标准原文那条永远兜底。
    """
    explicit = url_path or lock.get("url_path")
    paths: list[str] = []
    for raw in (explicit, REMOTE_PATH_CANONICAL, REMOTE_PATH):
        if not raw:
            continue
        path = str(raw)
        if not path.startswith("/"):
            path = "/" + path
        if path not in paths:
            paths.append(path)
    return paths


def _build_urls(
    lock: Mapping[str, Any],
    mirrors: Iterable[str] | None,
    url_path: str | None,
) -> list[str]:
    explicit = lock.get("urls")
    if isinstance(explicit, list) and explicit:
        return [str(url) for url in explicit if str(url).strip()]
    paths = _url_paths(lock, url_path)
    urls: list[str] = []
    for base in _mirrors_from(lock, mirrors):
        for path in paths:
            url = base + path
            if url not in urls:
                urls.append(url)
    return urls


def plan(
    models_dir: str | os.PathLike[str],
    lock_path: str | os.PathLike[str],
    *,
    force: bool = False,
    mirrors: Iterable[str] | None = None,
    url_path: str | None = None,
) -> BootstrapPlan:
    """算下载计划。**不发任何网络请求**（``--dry-run`` 靠这条）。

    ``need_download`` 只看本地事实：目标在且大小与 lock 一致就算"不用下"；
    哈希对不对由 :func:`download` 在真正落地前校验（见那里的"已存在"分支）。
    """
    lock = read_lock(lock_path)
    models = Path(models_dir)
    filename = Path(str(lock["file"]).replace("\\", "/")).name
    if not filename:
        raise BootstrapError(
            f"MODEL.lock 的 file 字段取不出文件名：{lock['file']!r}",
            "BAD_LOCK",
            detail={"file": str(lock["file"])},
        )
    dest = models / filename
    part = dest.with_name(dest.name + ".part")
    size = int(lock["size_bytes"])
    sha = str(lock["sha256"]).lower()

    present = dest.stat().st_size if dest.is_file() else 0
    part_bytes = part.stat().st_size if part.is_file() else 0
    if force:
        need, reason = True, "指定 force，强制重新下载"
    elif dest.is_file() and present == size:
        need, reason = False, f"母体已存在且大小吻合（{size} 字节），无需下载"
    elif part.is_file() and 0 < part_bytes < size:
        need, reason = True, f"发现未完成的 .part（{part_bytes}/{size} 字节），将断点续传"
    elif dest.is_file():
        need, reason = True, f"现有文件 {present} 字节与 MODEL.lock 的 {size} 不符，需要重下"
    else:
        need, reason = True, "母体缺失，需要下载"

    return BootstrapPlan(
        need_download=need,
        urls=_build_urls(lock, mirrors, url_path),
        size=size,
        sha256=sha,
        dest=dest,
        reason=reason,
        model_id=str(lock.get("id") or ""),
        part=part,
        present_bytes=present,
    )


# --------------------------------------------------------------------- 下载

def sha256_file(path: str | os.PathLike[str], *, chunk: int = _HASH_CHUNK) -> str:
    """流式算 sha256（795 MB 也不会把内存吃满）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).netloc or url
    except ValueError:  # pragma: no cover - 正常 URL 不会走到
        return url


def _part_bytes(part: Path) -> int:
    try:
        return part.stat().st_size
    except OSError:
        return 0


def _is_timeout(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return True
    text = str(exc).lower()
    return "timed out" in text or "timeout" in text


def _code_for_http(status: int) -> str:
    if status == 404:
        return "NOT_FOUND"
    if status in (401, 403):
        return "FORBIDDEN"
    return "NETWORK_ERROR"


def _range_starts_at(content_range: str, offset: int) -> bool:
    """``Content-Range: bytes 1048576-833590239/833590240`` 的起点是否为 offset。"""
    match = re.match(r"\s*bytes\s+(\d+)-", content_range or "")
    return bool(match) and int(match.group(1)) == offset


#: 这些异常都算"这次没下完，但 .part 还有效，可以续"。
_NETWORK_ERRORS: tuple[type[BaseException], ...] = (
    urllib.error.URLError,
    http.client.HTTPException,
    OSError,
)


class _SpeedMeter:
    """滑动平均测速：最近 ``window`` 秒的吞吐，首次采样退化为全程平均。"""

    def __init__(self, total: int, start: int, *, window: float = 5.0) -> None:
        self.total = total
        self.window = window
        self._started = time.monotonic()
        self._start = start
        self._samples: deque[tuple[float, int]] = deque([(self._started, start)])

    def tick(self, done: int, *, stage: str = "download", message: str = "") -> Progress:
        now = time.monotonic()
        self._samples.append((now, done))
        while len(self._samples) > 2 and now - self._samples[0][0] > self.window:
            self._samples.popleft()
        base_t, base_done = self._samples[0]
        dt = now - base_t
        if len(self._samples) == 1 or dt < 0.2:
            # 刚开始时窗口太短，用全程平均，避免第一块就报出 800 MB/s。
            dt = max(now - self._started, 1e-6)
            base_done = self._start
        speed = max(0.0, (done - base_done) / dt) if dt > 0 else 0.0
        remaining = max(0, self.total - done)
        eta = remaining / speed if speed > 1.0 else 0.0
        return Progress(
            stage=stage,
            done=done,
            total=self.total,
            speed_bps=round(speed, 1),
            eta_s=round(eta, 1),
            message=message,
        )


def _open_url(url: str, *, start: int, timeout: float):
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    request = urllib.request.Request(url, headers=headers)
    if start > 0:
        request.add_header("Range", f"bytes={start}-")
    return urllib.request.urlopen(request, timeout=timeout)


def _download_once(
    target: BootstrapPlan,
    emit: Callable[[Progress], None],
    *,
    chunk: int,
    timeout: float,
) -> None:
    """跑一轮镜像；成功返回，失败抛 :class:`BootstrapError`（``.part`` 尽量保留）。"""
    dest = Path(target.dest)
    part = Path(target.part)  # type: ignore[arg-type]
    total = int(target.size)
    want = target.sha256.lower()
    failures: list[str] = []

    for url in target.urls:
        existing = _part_bytes(part)
        if existing >= total:
            # 比目标还大/刚好相等，说明 .part 是坏的前一次残留，重来更安全。
            _unlink(part)
            existing = 0

        emit(
            Progress(
                stage="connect",
                done=existing,
                total=total,
                message=f"连接 {_host(url)}"
                + (f"（续传 {existing}/{total}）" if existing else ""),
            )
        )

        response = None
        try:
            try:
                response = _open_url(url, start=existing, timeout=timeout)
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and existing:
                    _unlink(part)
                    existing = 0
                    emit(
                        Progress(
                            stage="connect",
                            done=0,
                            total=total,
                            message="服务端不认这个续传位置，改为从头下载",
                        )
                    )
                    response = _open_url(url, start=0, timeout=timeout)
                else:
                    raise BootstrapError(
                        f"{_host(url)} 返回 HTTP {exc.code}",
                        _code_for_http(exc.code),
                        detail={"url": url, "status": exc.code},
                    ) from exc

            status = getattr(response, "status", None) or response.getcode()
            if existing and status == 206:
                content_range = response.headers.get("Content-Range") or ""
                if _range_starts_at(content_range, existing):
                    mode, start = "ab", existing
                else:
                    # 起点对不上就别拼，拼出来的是错位文件。
                    _unlink(part)
                    mode, start = "wb", 0
                    emit(
                        Progress(
                            stage="connect",
                            done=0,
                            total=total,
                            message="Content-Range 与续传位置不符，改为从头下载",
                        )
                    )
            elif status == 200:
                mode, start = "wb", 0
                if existing:
                    emit(
                        Progress(
                            stage="connect",
                            done=0,
                            total=total,
                            message="服务端不支持 Range（回 200），改为从头下载",
                        )
                    )
            else:
                raise BootstrapError(
                    f"{_host(url)} 返回意外的 HTTP {status}",
                    "NETWORK_ERROR",
                    detail={"url": url, "status": status},
                )

            meter = _SpeedMeter(total, start)
            part.parent.mkdir(parents=True, exist_ok=True)
            with open(part, mode) as fh:
                done = start
                while True:
                    block = response.read(chunk)
                    if not block:
                        break
                    fh.write(block)
                    done += len(block)
                    emit(meter.tick(done))
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:  # pragma: no cover - 某些文件系统不支持
                    pass

            got_size = _part_bytes(part)
            if got_size != total:
                raise BootstrapError(
                    f"下载大小不符：{got_size} != MODEL.lock 的 {total}",
                    "SIZE_MISMATCH",
                    detail={"url": url, "got": got_size, "want": total},
                )

            emit(
                Progress(
                    stage="verify",
                    done=total,
                    total=total,
                    message="校验 sha256…",
                )
            )
            actual = sha256_file(part)
            if actual != want:
                _unlink(part)
                _unlink(dest)
                raise BootstrapError(
                    "sha256 与 MODEL.lock 不符，已删除 .part 与目标文件",
                    "CHECKSUM_MISMATCH",
                    detail={"url": url, "expected": want, "actual": actual},
                )
            os.replace(part, dest)
            return
        except BootstrapError as exc:
            if exc.code == "CHECKSUM_MISMATCH":
                raise
            failures.append(f"{_host(url)}: {exc.code} {exc}")
            emit(
                Progress(
                    stage="download",
                    done=_part_bytes(part),
                    total=total,
                    error=exc.code,
                    message=str(exc),
                )
            )
        except _NETWORK_ERRORS as exc:
            code = "TIMEOUT" if _is_timeout(exc) else "NETWORK_ERROR"
            failures.append(f"{_host(url)}: {code} {exc}")
            emit(
                Progress(
                    stage="download",
                    done=_part_bytes(part),
                    total=total,
                    error=code,
                    message=f"{_host(url)} 中断（{type(exc).__name__}），.part 已保留可续传",
                )
            )
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:  # noqa: BLE001 - 关连接失败不该盖住真错误
                    pass

    raise BootstrapError(
        "所有镜像都失败：" + "；".join(failures),
        "NETWORK_ERROR",
        detail={"failures": failures, "urls": list(target.urls)},
    )


def download(
    target: BootstrapPlan,
    on_progress: Callable[[Progress], None] | None = None,
    *,
    chunk: int = 1 << 20,
    timeout: float = 30.0,
    max_attempts: int = 3,
    backoff: Sequence[float] = _RETRY_BACKOFF,
) -> Path:
    """把母体下到 ``target.dest`` 并返回它。

    - 目标已存在且哈希对：直接返回（不发请求）；
    - 目标已存在但哈希错：删掉重下；
    - 下载中断：``.part`` 留着，下次带 ``Range`` 续传；
    - sha256 不符：删 ``.part`` 与目标，重试**一次**，再不符抛
      ``CHECKSUM_MISMATCH``。
    """
    if chunk <= 0:
        raise ValueError("chunk 必须为正整数")
    total = int(target.size)
    dest = Path(target.dest)
    part = Path(target.part)  # type: ignore[arg-type]

    def emit(progress: Progress) -> None:
        if on_progress is None:
            return
        try:
            on_progress(progress)
        except Exception:  # noqa: BLE001 - 回调只负责显示，坏了不能拖垮下载
            pass

    if not target.need_download and dest.is_file() and dest.stat().st_size == total:
        emit(Progress(stage="verify", done=total, total=total, message="母体已存在，校验 sha256…"))
        actual = sha256_file(dest)
        if actual == target.sha256.lower():
            emit(Progress(stage="done", done=total, total=total, message=f"母体已就绪：{dest}"))
            return dest
        # 大小对但内容不对：当成坏文件重下，而不是报告"已就绪"。
        _unlink(dest)
        emit(
            Progress(
                stage="download",
                done=0,
                total=total,
                error="CHECKSUM_MISMATCH",
                message="已存在的母体哈希不符，删除后重新下载",
            )
        )

    attempts = 0
    last: BootstrapError | None = None
    network_retries = max(0, int(max_attempts) - 1)
    while attempts <= network_retries:
        attempts += 1
        try:
            _download_once(target, emit, chunk=chunk, timeout=timeout)
            emit(Progress(stage="done", done=total, total=total, message=f"母体已就绪：{dest}"))
            return dest
        except BootstrapError as exc:
            last = exc
            # 网络断了再试一次是值得的：.part 还在，Range 续传不会白下。
            # 12-01 实测：镜像在 65 MB 处掐流，一次重试就能续完。
            if exc.code not in _CHECKSUM_CODES and attempts <= network_retries:
                wait = backoff[min(attempts - 1, len(backoff) - 1)]
                emit(
                    Progress(
                        stage="download",
                        done=_part_bytes(part),
                        total=total,
                        error=exc.code,
                        message=f"{exc}；{wait:.0f} s 后第 {attempts + 1} 次尝试（续传）",
                    )
                )
                time.sleep(wait)
                continue
            if exc.code == "CHECKSUM_MISMATCH" and attempts < 2:
                emit(
                    Progress(
                        stage="verify",
                        done=0,
                        total=total,
                        error=exc.code,
                        message="sha256 不符，已清空并重试一次",
                    )
                )
                continue
            emit(
                Progress(
                    stage="error",
                    done=_part_bytes(part),
                    total=total,
                    error=exc.code,
                    message=str(exc),
                )
            )
            raise
    # 理论到不了这里；留着防"循环退出却没抛"。
    raise last or BootstrapError("下载失败", "INTERNAL")


# --------------------------------------------------------------------- HTTP 接线

class BootstrapJob:
    """后台下载任务：给 ``/api/bootstrap/*`` 用的最小状态机。

    一个进程一个 job 就够（母体只有一份），需要并发就自己多建几个。
    """

    def __init__(
        self,
        target: BootstrapPlan,
        *,
        chunk: int = 1 << 20,
        timeout: float = 30.0,
    ) -> None:
        self.plan = target
        self._chunk = chunk
        self._timeout = timeout
        self._lock = threading.Lock()
        self._progress = Progress(
            stage="plan",
            done=int(target.present_bytes),
            total=int(target.size),
            message=target.reason,
        )
        self._thread: threading.Thread | None = None
        self._error = ""

    # ------------------------------------------------------------------ 读
    def snapshot(self) -> Progress:
        with self._lock:
            p = self._progress
            return Progress(
                stage=p.stage,
                done=p.done,
                total=p.total,
                speed_bps=p.speed_bps,
                eta_s=p.eta_s,
                message=p.message,
                error=p.error,
            )

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    @property
    def error(self) -> str:
        with self._lock:
            return self._error

    def status(self) -> dict[str, Any]:
        progress = self.snapshot()
        return {
            "ok": not progress.error or progress.stage == "done",
            "running": self.running,
            "need_download": bool(self.plan.need_download),
            "plan": self.plan.as_dict(),
            "progress": progress.as_dict(),
        }

    # ------------------------------------------------------------------ 写
    def start(self) -> bool:
        """起线程；已经在跑返回 ``False``，不重复起。"""
        if self.running:
            return False
        self._thread = threading.Thread(
            target=self._run,
            name="mixai-bootstrap",
            daemon=True,
        )
        self._thread.start()
        return True

    def join(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _record(self, progress: Progress) -> None:
        with self._lock:
            self._progress = progress
            if progress.error:
                self._error = progress.error

    def _run(self) -> None:
        try:
            download(
                self.plan,
                self._record,
                chunk=self._chunk,
                timeout=self._timeout,
            )
        except BootstrapError:
            # 具体错误已经通过 stage="error" 的 Progress 记下来了。
            pass
        except Exception as exc:  # noqa: BLE001 - 线程里不能把异常抛给无人接
            self._record(
                Progress(
                    stage="error",
                    done=self.snapshot().done,
                    total=int(self.plan.size),
                    error="INTERNAL",
                    message=f"{type(exc).__name__}: {exc}",
                )
            )
