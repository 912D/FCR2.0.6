"""DLC 模型获取：按 ``dlc.json`` 的 ``model_url`` 把 GGUF 下到位（断点续传 + SHA-256）。

用法（在 ``支撑包体`` 或任意目录，设好 PYTHONPATH 后）::

    python -m mixai.dlc.pull dlc/demo-4b --root <支撑包体> [--force]

设计取舍：
  * 只用标准库（urllib），不引 requests —— 便携包里没有第三方依赖；
  * 边下边算 sha256，下完即校验；不校验的文件名后缀是 ``.part``，失败不会污染正式路径；
  * 断点续传用 HTTP Range；服务器不认 Range（回 200）时自动从头下，不会拼出坏文件；
  * 读超时 / 连接重置 / 5xx 自动重试（最多 8 次，指数退避），每次从 .part 续传；
  * 不 import 项目内其它模块，可以单独跑。
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

__all__ = ["pull", "main"]

_CHUNK = 1 << 20  # 1 MiB
_USER_AGENT = "mixai-dlc-pull/1.0"


class PullError(Exception):
    """下载失败。message 是能直接给用户看的中文说明。"""


def pull(
    manifest: Path | str,
    *,
    root: Path | str | None = None,
    force: bool = False,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """把一份 DLC 声明的模型下到 ``model`` 路径，返回该路径。"""
    say = progress or (lambda message: None)
    manifest_path = Path(manifest)
    if manifest_path.is_dir():
        manifest_path = manifest_path / "dlc.json"
    if not manifest_path.is_file():
        raise PullError(f"找不到 DLC 清单：{manifest_path}")
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise PullError("dlc.json 顶层必须是 JSON 对象")

    model_rel = raw.get("model")
    url = raw.get("model_url")
    if not model_rel:
        raise PullError("dlc.json 没有 model 字段，无法确定下到哪里")
    if not url:
        raise PullError("dlc.json 没有 model_url，无法确定从哪下载（可手填，或直接放模型文件）")
    if not str(url).startswith(("http://", "https://")):
        raise PullError(f"model_url 必须是 http(s) 地址（当前 “{url}”）")
    expect_sha = raw.get("sha256")
    if expect_sha is not None:
        expect_sha = str(expect_sha).strip().lower()
        if len(expect_sha) != 64 or any(c not in "0123456789abcdef" for c in expect_sha):
            raise PullError(f"sha256 必须是 64 位十六进制（当前 “{expect_sha}”）")

    base = Path(root) if root else manifest_path.parent
    target = Path(model_rel)
    if not target.is_absolute():
        target = base / target
    target = target.resolve()
    part = target.with_name(target.name + ".part")

    if target.is_file() and not force:
        if expect_sha is None:
            say(f"已存在，跳过：{target}")
            return target
        actual = _sha256_file(target)
        if actual == expect_sha:
            say(f"已存在且校验通过：{target}")
            return target
        say(f"已存在但 SHA-256 不符，重新下载：{target}")
        target.unlink()

    target.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    attempts = 0
    while True:
        attempts += 1
        resume_from = part.stat().st_size if part.is_file() else 0
        if resume_from:
            say(f"续传：已有 {_human(resume_from)}，从该处接着下")
        try:
            written, total, digest = _stream(url, part, resume_from, say, started)
            if total is not None and written < total:
                raise _Retryable(f"连接提前结束（{written}/{total}）")
            return _finish(part, target, digest, expect_sha, say, started, written)
        except _Retryable as exc:
            if attempts >= _MAX_ATTEMPTS:
                raise PullError(
                    f"下载中断（已尝试 {attempts} 次）：{exc}"
                    f"（{part.name} 已保留，重跑会续传）"
                ) from exc
            delay = min(2 * attempts, 20)
            say(f"中断（{exc}），{delay}s 后重试（第 {attempts + 1}/{_MAX_ATTEMPTS} 次）…")
            time.sleep(delay)


_MAX_ATTEMPTS = 8


class _Retryable(RuntimeError):
    """可重试的下载中断（读超时 / 连接重置 / 5xx）。"""


def _digest_part(part: Path) -> "hashlib._Hash":
    digest = hashlib.sha256()
    with open(part, "rb") as handle:
        while True:
            block = handle.read(_CHUNK)
            if not block:
                break
            digest.update(block)
    return digest


def _stream(
    url: str,
    part: Path,
    resume_from: int,
    say: Callable[[str], None],
    started: float,
) -> "tuple[int, int | None, hashlib._Hash]":
    headers = {"User-Agent": _USER_AGENT}
    if resume_from:
        headers["Range"] = f"bytes={resume_from}-"
    request = urllib.request.Request(str(url), headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and resume_from:
            # 服务器说范围越界：多半是 .part 已完整，直接校验去。
            return resume_from, resume_from, _digest_part(part)
        if 500 <= int(exc.code) < 600:
            raise _Retryable(f"HTTP {exc.code}") from exc
        raise PullError(f"下载失败：HTTP {exc.code} {exc.reason}（{url}）") from exc
    except urllib.error.URLError as exc:
        raise _Retryable(f"连接失败：{exc.reason}") from exc

    mode = "ab" if resume_from and response.status == 206 else "wb"
    if mode == "wb" and resume_from:
        say("服务器不支持断点续传，从头下载")
    digest = _digest_part(part) if mode == "ab" else hashlib.sha256()
    total: int | None = None
    length = response.headers.get("Content-Length")
    if length and str(length).isdigit():
        total = int(length) + (resume_from if response.status == 206 else 0)
    written = 0 if mode == "wb" else resume_from
    last_report = 0.0
    try:
        with response, open(part, mode) as handle:
            while True:
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
                written += len(chunk)
                now = time.perf_counter()
                if now - last_report >= 0.5:
                    last_report = now
                    say(_progress_text(written, total, now - started))
    except (TimeoutError, ConnectionResetError, http.client.IncompleteRead, OSError) as exc:
        raise _Retryable(f"{exc.__class__.__name__}: {exc}") from exc
    return written, total, digest


def _finish(
    part: Path,
    target: Path,
    digest: "hashlib._Hash",
    expect_sha: str | None,
    say: Callable[[str], None],
    started: float,
    written: int,
) -> Path:
    elapsed = max(time.perf_counter() - started, 1e-6)
    actual = digest.hexdigest()
    if expect_sha is not None and actual != expect_sha:
        # 完整但内容不对的 .part 留着只会让下次 416 反复校验失败，直接删掉重下。
        try:
            part.unlink()
        except OSError:
            pass
        raise PullError(
            f"SHA-256 不符：期望 {expect_sha}，实际 {actual}"
            f"（已删除 {part.name}，重跑会重新下载）"
        )
    os.replace(part, target)
    say(f"完成：{target}（{_human(written)}，{_speed(written / elapsed)}，SHA-256 {actual[:12]}…）")
    return target


def _progress_text(written: int, total: int | None, seconds: float) -> str:
    speed = _speed(written / max(seconds, 1e-6))
    if total:
        percent = written * 100.0 / total
        return f"下载中 {percent:5.1f}%  {_human(written)} / {_human(total)}  {speed}"
    return f"下载中 {_human(written)}  {speed}"


def _human(size: float) -> str:
    units = ("B", "KB", "MB", "GB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.1f} GB"


def _speed(bytes_per_second: float) -> str:
    return _human(bytes_per_second) + "/s"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mixai.dlc.pull",
        description="按 dlc.json 的 model_url 下载模型（断点续传 + SHA-256 校验）。",
    )
    parser.add_argument("manifest", help="DLC 目录或 dlc.json 路径")
    parser.add_argument("--root", default=None, help="支撑包体根（默认取 dlc.json 所在目录）")
    parser.add_argument("--force", action="store_true", help="即使已存在也重新下载")
    args = parser.parse_args(argv)
    try:
        target = pull(args.manifest, root=args.root, force=args.force, progress=_print)
    except PullError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 2
    print(f"[PASS] {target}")
    return 0


def _print(message: str) -> None:
    print(message, flush=True)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
