# -*- coding: utf-8 -*-
"""模型按需下载：便携版不自带 GGUF，用户点「下载模型」并同意后才拉取。

只有一个模型，来源按顺序尝试；断点续传（.part + Range），完成后校验 SHA-256。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "models"
LOCK = MODELS / "MODEL.lock"

# 与 models/MODEL.lock 对齐；改模型时两处一起改。
FILE = "qwen3.5-0.8b-Q8_0.gguf"
SHA256 = "49738991d8d1441056f9048043a518bf61ff8c83bb51eed9b621358f7797da30"
SIZE = 833590240
SOURCES = [
    # ModelScope 实测 6.4 MB/s，hf-mirror 约 1.3 MB/s，快的放前面。
    ("modelscope", "https://modelscope.cn/models/ggml-org/Qwen3.5-0.8B-GGUF/resolve/master/Qwen3.5-0.8B-Q8_0.gguf"),
    ("hf-mirror", "https://hf-mirror.com/ggml-org/Qwen3.5-0.8B-GGUF/resolve/main/Qwen3.5-0.8B-Q8_0.gguf"),
]

_LOCK = threading.Lock()
_STATE: dict[str, Any] = {
    "state": "idle",          # idle | downloading | verifying | done | error | canceled
    "bytes": 0,
    "total": SIZE,
    "percent": 0.0,
    "message": "",
    "source": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "error": "",
}
_THREAD: threading.Thread | None = None
_CANCEL = threading.Event()


def target() -> Path:
    return MODELS / FILE


def is_present() -> bool:
    p = target()
    try:
        return p.is_file() and p.stat().st_size == SIZE
    except OSError:
        return False


def status() -> dict[str, Any]:
    with _LOCK:
        snap = dict(_STATE)
    snap["present"] = is_present()
    snap["file"] = FILE
    snap["size"] = SIZE
    snap["dest"] = str(target())
    return snap


def cancel() -> dict[str, Any]:
    _CANCEL.set()
    return {"ok": True, "state": _STATE["state"]}


def start() -> dict[str, Any]:
    global _THREAD
    with _LOCK:
        if _STATE["state"] == "downloading":
            return {"ok": True, "already": True, "state": _STATE["state"]}
        if is_present():
            _STATE.update(state="done", percent=100.0, bytes=SIZE, total=SIZE, message="模型已就位")
            return {"ok": True, "already": True, "present": True}
        _CANCEL.clear()
        _STATE.update(state="downloading", bytes=0, total=SIZE, percent=0.0,
                      message="开始下载", source="", started_at=time.time(),
                      finished_at=0.0, error="")
    _THREAD = threading.Thread(target=_run, name="mixai-model-fetch", daemon=True)
    _THREAD.start()
    return {"ok": True, "already": False, "state": "downloading"}


def _set(**kw: Any) -> None:
    with _LOCK:
        _STATE.update(kw)
        total = _STATE.get("total") or SIZE
        _STATE["percent"] = round(min(100.0, 100.0 * _STATE.get("bytes", 0) / total), 1)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, part: Path, offset: int) -> int:
    req = urllib.request.Request(url, headers={"Range": f"bytes={offset}-", "User-Agent": "MixAI/2.0.4"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        code = resp.getcode()
        if code not in (200, 206):
            raise RuntimeError(f"HTTP {code}")
        total = SIZE
        cr = resp.headers.get("Content-Range") or ""
        if "/" in cr:
            try:
                total = int(cr.rsplit("/", 1)[1])
            except ValueError:
                pass
        if total:
            _set(total=total)
        mode = "ab" if offset else "wb"
        with part.open(mode) as out:
            while True:
                if _CANCEL.is_set():
                    raise _Canceled()
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                offset += len(chunk)
                _set(bytes=offset)
    return offset


class _Canceled(Exception):
    pass


def _run() -> None:
    part = target().with_suffix(target().suffix + ".part")
    try:
        for name, url in SOURCES:
            if _CANCEL.is_set():
                raise _Canceled()
            offset = part.stat().st_size if part.exists() else 0
            _set(source=name, message=f"从 {name} 下载")
            try:
                _download(url, part, offset)
            except _Canceled:
                raise
            except Exception:  # noqa: BLE001 - 换源
                try:
                    offset = part.stat().st_size if part.exists() else 0
                    if offset >= SIZE:
                        break
                except OSError:
                    pass
                continue
            if part.stat().st_size >= SIZE:
                break
        size = part.stat().st_size if part.exists() else 0
        if size != SIZE:
            raise RuntimeError(f"下载不完整：{size}/{SIZE}")
        _set(state="verifying", message="校验 SHA-256")
        digest = _sha256(part)
        if digest != SHA256:
            raise RuntimeError(f"SHA-256 不匹配：{digest[:12]}…")
        os.replace(part, target())
        _set(state="done", percent=100.0, bytes=SIZE, total=SIZE,
             message="模型已就位，刷新后引擎会在下一次推理时加载",
             finished_at=time.time(), error="")
    except _Canceled:
        _set(state="canceled", message="已取消，可重新下载（支持断点续传）")
    except Exception as exc:  # noqa: BLE001
        _set(state="error", message=f"{type(exc).__name__}: {exc}", error=str(exc))
