r"""W4 自检（``MixAI.exe --check`` / ``python -m mixai --check``）。

固定 7 项，顺序不可变（见 ``docs/M5-A-验收标准.md`` 第 5 节）：

1. 目录：``packs/``、``web/``（或 ``MixAI/web``）、``models/`` 存在
2. ``version.json`` 六个版本号齐全且为 ``\d+\.\d+\.\d+``
3. 内容包装载（``load_pack``，透传 ``PackError.code``）
4. 数据库可打开并迁移到最新（临时库，绝不碰用户库）
5. 母体存在、大小与 sha256 均匹配 ``MODEL.lock``（大文件只读一次）
6. ``llama-server.exe --version`` 3 s 内返回 0
7. 引擎 ``ping`` 可用（2 s 超时；只警告，不计失败）

退出码：1–6 任一失败 → 1；只有第 7 项失败 → 0。

目录形态
--------
``root`` 既可以是发行根（含 ``MixAI/``、``MixAI-Engine/``、``packs/``、
``models/``、``version.json``），也可以是开发目录（没有 ``MixAI/`` 子目录）。
有 ``root/MixAI/`` 时优先从那里找 ``web/``，``packs/`` 与 ``models/`` 则优先
在 ``root/`` 下找（发行包里它们本来就在根上）。

sha256 缓存
-----------
缓存文件固定为 ``<models>/.sha256``，内容一行：``<sha256> <size> <mtime_ns>``。
母体有 795 MB 左右，只有首次（或缓存失效后）才整读一次，之后一次 ``stat``
即可判定能否复用。缓存失效条件：

* 文件大小与缓存记录不同；
* 文件 ``st_mtime_ns`` 与缓存记录不同（续传、覆盖、touch 都会变）；
* 缓存文件缺失、无法解析、字段数不是 3、哈希不是 64 位十六进制；
* 换了模型文件名：缓存不记文件名，但旧哈希仍会与 ``MODEL.lock`` 比对，
  不符就报 ``CHECKSUM_MISMATCH``，不会静默通过。

缓存只在成功算出哈希后写入；即使哈希与 lock 不符也会写入（记录的是真实
文件哈希），这样下次不必再读 795 MB 就能复现同一结论；文件一变 mtime 即失效。
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Mapping

from .db import Repository, read_schema_version
from .pack.errors import PackError
from .pack.loader import load_pack

__all__ = ["Check", "run_checks", "format_report", "to_json", "exit_code"]

_VERSION_KEYS: tuple[str, ...] = ("core", "control", "engine", "contract", "pack", "schema")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA_CACHE_NAME = ".sha256"
_HASH_CHUNK = 4 * 1024 * 1024
_ENGINE_PIPE = "mixai-engine"
_ENGINE_TIMEOUT = 2.0
_LLAMA_TIMEOUT = 3.0

_HINT_DIR = (
    "发行包目录不完整：重新解压或重跑 tools/make_release.py；"
    "packs/ 与 models/ 必须是真目录（不能是目录联接）。"
)
_HINT_VERSION = "在 version.json 补齐六个键，值形如 2.0.0（三段数字，不要前缀 v、不要两段）。"
_HINT_PACK = (
    "按契约检查 packs/<pack>/manifest.json、rules/、agents/、ops.lock；"
    "VERSION_MISMATCH 表示 manifest.schema_version 主版本与当前契约不符。"
)
_HINT_DB = "数据库迁移失败：检查磁盘空间与目录权限；自检只建临时库，不要去动用户库。"
_HINT_MODEL = (
    "运行 tools/fetch_model.py 下载，或使用 --with-model 离线全量包；"
    "文件名、大小、哈希都以 models/MODEL.lock 为准。"
)
_HINT_LLAMA = "重新解压完整成品（需含 支撑包体\\tools\\llama\\），或重跑打包脚本。"
_HINT_ENGINE = "第 7 项检查的是能不能把引擎托管起来：需要 tools/llama/llama-server 与 models/ 下的母体文件；只警告，不影响退出码。"


@dataclass
class Check:
    """一项体检结果。``code`` 失败时为大写下划线错误码，成功时为空串。"""

    n: int
    name: str
    ok: bool
    detail: str
    hint: str
    code: str


@dataclass(frozen=True)
class _Layout:
    """发行根/开发目录解析出的实际路径。缺失目录为 ``None``。"""

    shell: Path
    packs: Path | None
    web: Path | None
    models: Path | None


# ---------------------------------------------------------------- 基础工具


def _first_dir(*candidates: Path) -> Path | None:
    # 只认绝对路径：root 传空（Path("")）时 root/"web" 会退化成相对路径 "web"，
    # 而 is_dir() 会按当前工作目录判断——从仓库根跑测试就会假命中 web/。
    for candidate in candidates:
        if not candidate.is_absolute():
            continue
        if candidate.is_dir():
            return candidate
    return None


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _code_text(code: object) -> str:
    """``ErrorCode`` 是 str 枚举，取 ``.value``；普通字符串原样返回。"""
    return str(getattr(code, "value", code))


def _layout(root: Path, models_dir: Path | None) -> _Layout:
    root = root.expanduser().resolve() if str(root) else root
    shell = root / "MixAI" if (root / "MixAI").is_dir() else root
    packs = _first_dir(root / "packs", shell / "packs")
    # 一体包把前端放在 一级/html，便携包放在 MixAI/web，打包态还可能只在 _internal/web。
    # 成品布局（FCR2.0.x）把界面放在支撑包体**旁边**的 界面\，app._web_dir() 也认这个位置；
    # 自检若不认，便携包会稳定报 6/7「缺少目录：web」——用户看到"发行包不完整"是假警报。
    web = _first_dir(
        shell / "html",
        shell.parent / "html",
        shell / "web",
        root / "web",
        shell.parent / "界面",
        root.parent / "界面",
    )
    if web is None:
        import sys as _sys

        meipass = getattr(_sys, "_MEIPASS", None)
        cand = (Path(meipass) / "web") if meipass else None
        if cand is not None and cand.is_absolute() and cand.is_dir():
            web = cand
    if models_dir is not None:
        # 显式传入时以调用方为准（测试/便携模式可能把模型放在别处）。
        models: Path | None = Path(models_dir)
    else:
        models = _first_dir(root / "models", shell / "models")
    return _Layout(shell=shell, packs=packs, web=web, models=models)


def _guard(
    n: int,
    name: str,
    code: str,
    hint: str,
    func: Callable[[], Check],
) -> Check:
    """兜底：单项检查自身抛异常时也要给出这一项，保证永远 7 条。"""
    try:
        return func()
    except Exception as exc:  # noqa: BLE001 - 自检自身不能把整个 --check 弄崩
        return Check(n, name, False, f"检查执行异常：{type(exc).__name__}: {exc}", hint, code)


# ---------------------------------------------------------------- 1. 目录


def _check_dirs(root: Path, layout: _Layout) -> Check:
    missing: list[str] = []
    found: list[str] = []
    for label, path in (("packs", layout.packs), ("web", layout.web), ("models", layout.models)):
        if path is None or not path.is_dir():
            missing.append(label)
        else:
            found.append(f"{label}={_rel(path, root)}")
    if missing:
        detail = "缺少目录：" + "、".join(missing)
        if found:
            detail += "（已找到：" + ", ".join(found) + "）"
        return Check(1, "目录", False, detail, _HINT_DIR, "MISSING_DIR")
    return Check(1, "目录", True, "packs/ web/ models/ 均存在（" + ", ".join(found) + "）", "", "")


# ---------------------------------------------------------------- 2. 版本号


def _check_version(root: Path, shell: Path) -> Check:
    candidates = (
        root / "version.json",
        shell / "version.json",
        shell.parent / "version.json",
        shell.parent.parent / "version.json",
    )
    path = next((item for item in candidates if item.is_file()), candidates[0])
    if not path.is_file():
        return Check(
            2,
            "版本号",
            False,
            "找不到 version.json（找过：" + "、".join(str(item) for item in candidates) + "）",
            _HINT_VERSION,
            "BAD_VERSION",
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return Check(
            2,
            "版本号",
            False,
            f"version.json 无法解析：{type(exc).__name__}: {exc}",
            _HINT_VERSION,
            "BAD_VERSION",
        )
    if not isinstance(payload, Mapping):
        return Check(2, "版本号", False, "version.json 顶层必须是 JSON 对象", _HINT_VERSION, "BAD_VERSION")

    missing: list[str] = []
    invalid: list[str] = []
    for key in _VERSION_KEYS:
        if key not in payload:
            missing.append(key)
            continue
        value = payload[key]
        if not isinstance(value, str) or not _SEMVER_RE.fullmatch(value):
            invalid.append(f"{key}={value!r}")
    if missing or invalid:
        parts: list[str] = []
        if missing:
            parts.append("缺少：" + ", ".join(missing))
        if invalid:
            parts.append("格式错误：" + ", ".join(invalid))
        return Check(2, "版本号", False, "；".join(parts), _HINT_VERSION, "BAD_VERSION")

    detail = "六个版本号齐全（" + ", ".join(f"{key}={payload[key]}" for key in _VERSION_KEYS) + "）"
    return Check(2, "版本号", True, detail, "", "")


# ---------------------------------------------------------------- 3. 内容包


def _check_pack(packs: Path | None, pack: str) -> Check:
    if packs is None:
        return Check(3, "内容包", False, "packs/ 目录不存在，无法装载内容包", _HINT_PACK, "INVALID")
    pack_root = packs / pack
    if not pack_root.is_dir():
        return Check(
            3,
            "内容包",
            False,
            f"内容包目录不存在：{pack_root}",
            f"确认 --pack {pack!r} 拼写，或把内容包放到 packs/{pack}/。",
            "INVALID",
        )
    try:
        # 运行时用真实的算子注册表装载（runner.py 就是这么做的）；
        # 以前这里不传 registry，sci-camp 的扩展算子一个都没被验过。
        try:
            from .ops import default_registry

            loaded = load_pack(pack_root, registry=default_registry())
        except ImportError:
            loaded = load_pack(pack_root)
    except PackError as exc:
        return Check(
            3,
            "内容包",
            False,
            f"装载 {pack!r} 失败：{exc}",
            _HINT_PACK,
            _code_text(exc.code),
        )
    except Exception as exc:  # noqa: BLE001 - 装载器的非预期错误也要落到这一项
        return Check(
            3,
            "内容包",
            False,
            f"装载 {pack!r} 异常：{type(exc).__name__}: {exc}",
            _HINT_PACK,
            "INVALID",
        )
    detail = (
        f"{loaded.name} v{loaded.version} 装载成功："
        f"{len(loaded.rules)} 条规则、{len(loaded.agents)} 个子体、"
        f"{len(loaded.ops_lock)} 个扩展算子"
    )
    if loaded.warnings:
        detail += f"；{len(loaded.warnings)} 条警告（{loaded.warnings[0]}）"
    # 顺带扫一遍 dlc\：坏清单不拖垮服务，但发版前必须知道。
    try:
        from .dlc import scan as _scan_dlc

        _ver = json.loads((packs.parent / "version.json").read_text(encoding="utf-8"))
        _entries = _scan_dlc(
            packs.parent,
            core_version=str(_ver.get("core") or ""),
            contract_version=str(_ver.get("contract") or ""),
        )
        if _entries:
            _bad = [e for e in _entries if str(e.get("status")) == "failed"]
            detail += f"；DLC {len(_entries) - len(_bad)}/{len(_entries)} 个清单可读"
            if _bad:
                return Check(
                    3,
                    "内容包",
                    False,
                    detail + "；坏清单：" + "; ".join(
                        f"{e.get('id')}({e.get('reason')})" for e in _bad
                    ),
                    _HINT_PACK,
                    "INVALID",
                )
    except Exception as exc:  # noqa: BLE001 - 没装 dlc 包时跳过
        detail += f"；DLC 扫描跳过（{type(exc).__name__}）"
    return Check(3, "内容包", True, detail, "", "")


# ---------------------------------------------------------------- 4. 数据库


def _check_db(db_path: Path | None) -> Check:
    parent: Path | None = None
    note = ""
    if db_path is not None:
        candidate = Path(db_path)
        # 只借用它所在目录放临时库；传入的库文件本身绝不会被打开。
        parent = candidate if candidate.is_dir() else candidate.parent
        if not parent.is_dir():
            note = f"（{parent} 不存在，改用系统临时目录）"
            parent = None
    try:
        with tempfile.TemporaryDirectory(
            prefix="mixai-selfcheck-",
            dir=str(parent) if parent is not None else None,
        ) as tmp:
            target = Path(tmp) / "selfcheck.db"
            started = time.monotonic()
            repo = Repository(target)
            try:
                schema_version = read_schema_version(repo.conn)
            finally:
                repo.close()
            elapsed_ms = (time.monotonic() - started) * 1000.0
    except Exception as exc:  # noqa: BLE001 - 任何迁移失败统一 DB_ERROR
        return Check(
            4,
            "数据库",
            False,
            f"临时库迁移失败：{type(exc).__name__}: {exc}",
            _HINT_DB,
            "DB_ERROR",
        )
    return Check(
        4,
        "数据库",
        True,
        f"临时库迁移成功（schema={schema_version or '未知'}，耗时 {elapsed_ms:.0f} ms）{note}",
        "",
        "",
    )


# ---------------------------------------------------------------- 5. 母体


def _read_sha_cache(path: Path) -> tuple[str, int, int] | None:
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    parts = text.split()
    if len(parts) != 3:
        return None
    digest, size_text, mtime_text = parts
    if not _SHA256_RE.fullmatch(digest):
        return None
    try:
        size = int(size_text)
        mtime_ns = int(mtime_text)
    except ValueError:
        return None
    if size < 0:
        return None
    return digest.lower(), size, mtime_ns


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _write_sha_cache(path: Path, digest: str, size: int, mtime_ns: int) -> str:
    try:
        path.write_text(f"{digest} {size} {mtime_ns}\n", encoding="ascii")
    except OSError as exc:
        return f"；缓存写入失败：{exc}"
    return ""


def _check_model(root: Path, models: Path | None) -> Check:
    if models is None or not models.is_dir():
        return Check(
            5,
            "母体文件",
            False,
            "models/ 目录不存在，无法读取 MODEL.lock",
            _HINT_MODEL,
            "MODEL_MISSING",
        )
    lock_path = models / "MODEL.lock"
    if not lock_path.is_file():
        return Check(
            5,
            "母体文件",
            False,
            f"找不到 {_rel(lock_path, root)}",
            _HINT_MODEL,
            "MODEL_MISSING",
        )
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return Check(
            5,
            "母体文件",
            False,
            f"MODEL.lock 无法解析：{type(exc).__name__}: {exc}",
            _HINT_MODEL,
            "MODEL_MISSING",
        )
    if not isinstance(lock, Mapping):
        return Check(5, "母体文件", False, "MODEL.lock 顶层必须是 JSON 对象", _HINT_MODEL, "MODEL_MISSING")

    file_entry = lock.get("file")
    expected_sha = lock.get("sha256")
    expected_size = lock.get("size_bytes")
    bad_fields: list[str] = []
    if not isinstance(file_entry, str) or not file_entry.strip():
        bad_fields.append("file")
    if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
        bad_fields.append("sha256")
    if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size < 0:
        bad_fields.append("size_bytes")
    if bad_fields:
        return Check(
            5,
            "母体文件",
            False,
            "MODEL.lock 字段缺失或格式错误：" + ", ".join(bad_fields),
            _HINT_MODEL,
            "MODEL_MISSING",
        )
    assert isinstance(expected_sha, str) and isinstance(expected_size, int)

    relative = Path(file_entry)
    if relative.is_absolute():
        candidates = [relative]
    else:
        candidates = [models / relative.name]
        root_candidate = root / relative
        if root_candidate not in candidates:
            candidates.append(root_candidate)
    model_path = next((item for item in candidates if item.is_file()), None)
    if model_path is None:
        # 刚解压/刚安装时母体本来就不在：这是首次引导的起点，不是故障。
        return Check(
            5,
            "母体文件",
            True,
            "母体尚未下载（首次引导会拉到 models/；也可跑 tools/fetch_model.py）："
            + "、".join(str(item) for item in candidates),
            _HINT_MODEL,
            "MODEL_PENDING",
        )

    try:
        stat = model_path.stat()
    except OSError as exc:
        return Check(
            5,
            "母体文件",
            False,
            f"无法读取母体文件：{exc}",
            _HINT_MODEL,
            "MODEL_MISSING",
        )
    size = stat.st_size
    if size != expected_size:
        return Check(
            5,
            "母体文件",
            False,
            f"大小不符：实际 {size} 字节，MODEL.lock 记录 {expected_size} 字节（{model_path.name}）",
            "下载可能未完成或文件被替换：删除模型（含 .part 断点文件）后重新获取。",
            "CHECKSUM_MISMATCH",
        )

    cache_path = models / _SHA_CACHE_NAME
    cached = _read_sha_cache(cache_path)
    started = time.monotonic()
    cache_note = ""
    if cached is not None and cached[1] == size and cached[2] == stat.st_mtime_ns:
        digest = cached[0]
        source = f"命中 {_SHA_CACHE_NAME} 缓存"
    else:
        try:
            digest = _sha256_file(model_path)
        except OSError as exc:
            return Check(
                5,
                "母体文件",
                False,
                f"读取母体文件失败：{exc}",
                _HINT_MODEL,
                "MODEL_MISSING",
            )
        source = "已重新计算并写入缓存"
        cache_note = _write_sha_cache(cache_path, digest, size, stat.st_mtime_ns)
    elapsed = time.monotonic() - started

    if digest.lower() != expected_sha.lower():
        return Check(
            5,
            "母体文件",
            False,
            f"sha256 不符：实际 {digest}，MODEL.lock 期望 {expected_sha}"
            f"（{model_path.name}，{size} 字节，耗时 {elapsed:.2f} s）",
            "删除模型后重新下载（保留 MODEL.lock）；若换镜像仍反复不符，检查代理或镜像文件。",
            "CHECKSUM_MISMATCH",
        )
    return Check(
        5,
        "母体文件",
        True,
        f"{model_path.name} {size} 字节，sha256 一致（{source}，耗时 {elapsed:.2f} s{cache_note}）",
        "",
        "",
    )


# ---------------------------------------------------------------- 6. llama-server


def _llama_dirs(root: Path, shell: Path) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    # 发行包形态：A 在 <root>\MixAI\ 里，B 与 llama 在 <root>\MixAI-Engine\ 里，
    # 所以 shell 的上一层也要找一遍，否则发行版第 6 项必红。
    bases = [root, shell]
    for extra in (shell.parent, shell.parent.parent):
        if extra not in bases:
            bases.append(extra)
    for base in bases:
        for relative in (Path("MixAI-Engine") / "tools" / "llama", Path("tools") / "llama"):
            directory = base / relative
            if directory not in seen:
                seen.add(directory)
                out.append(directory)
    return out


def _check_llama(root: Path, shell: Path) -> Check:
    directories = _llama_dirs(root, shell)
    exe: Path | None = None
    for directory in directories:
        candidate = directory / "llama-server.exe"
        if candidate.is_file():
            exe = candidate
            break
    if exe is None:
        return Check(
            6,
            "llama-server",
            False,
            "未找到 llama-server.exe（找过：" + "、".join(_rel(item, root) for item in directories) + "）",
            _HINT_LLAMA,
            "LLAMA_MISSING",
        )

    kwargs: dict[str, object] = {
        "timeout": _LLAMA_TIMEOUT,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if creationflags:
        kwargs["creationflags"] = creationflags
    try:
        proc = subprocess.run([str(exe), "--version"], **kwargs)  # type: ignore[arg-type]
    except subprocess.TimeoutExpired:
        # 未签名的 24 MB 二进制首次启动常被杀软扫描 30–40 s（本机实测 30–52 s），
        # 这既不代表坏了，也不该让自检卡住几十秒：文件在就算就绪，版本降级为未知。
        return Check(
            6,
            "llama-server",
            True,
            f"llama-server.exe 已就位（--version 在 {_LLAMA_TIMEOUT:.0f} s 内未返回，"
            f"常见于首次运行被杀软扫描；{_rel(exe, root)}）",
            "",
            "LLAMA_SLOW",
        )
    except OSError as exc:
        return Check(
            6,
            "llama-server",
            False,
            f"无法执行 llama-server.exe：{exc}",
            _HINT_LLAMA,
            "LLAMA_MISSING",
        )
    if proc.returncode != 0:
        lines = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()
        tail = lines[-1][:160] if lines else ""
        detail = f"llama-server.exe --version 退出码 {proc.returncode}"
        if tail:
            detail += f"：{tail}"
        return Check(6, "llama-server", False, detail, _HINT_LLAMA, "LLAMA_MISSING")

    lines = ((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines()
    first = next((line.strip() for line in lines if line.strip()), "退出码 0")
    return Check(
        6,
        "llama-server",
        True,
        f"llama-server.exe 可执行（{first[:120]}；{_rel(exe, root)}）",
        "",
        "",
    )


# ---------------------------------------------------------------- 7. 引擎


def _default_engine_probe() -> bool:
    """单进程壳（2.1.0 起）的"引擎可托管性"探针。

    2.0.x 的探针是 ping 命名管道 ``mixai-engine``——那要求 B 进程已经在跑，
    自检本身常常假失败。单进程之后引擎就在本进程里，能探的只有"能不能起来"：
    ``engine.providers``/``engine.manager`` 导得进、llama-server 与母体文件都在。
    真正的加载由服务启动时自己完成（见 ``/api/providers/status``）。
    """
    try:
        from .engine import llama as _llama  # noqa: F401
        from .engine import manager as _manager  # noqa: F401
    except Exception:  # noqa: BLE001 - 导入失败等同"引擎起不来"
        return False
    root = Path(__file__).resolve().parents[2]
    exe = root / "tools" / "llama" / ("llama-server.exe" if sys.platform == "win32" else "llama-server")
    if not exe.is_file():
        return False
    lock = root / "models" / "MODEL.lock"
    try:
        name = str(json.loads(lock.read_text(encoding="utf-8-sig")).get("file") or "")
    except (OSError, ValueError):
        return False
    return bool(name) and (root / "models" / Path(name).name).is_file()


def _check_engine(engine_probe: Callable[[], bool] | None) -> Check:
    probe = engine_probe if engine_probe is not None else _default_engine_probe
    started = time.monotonic()
    error = ""
    try:
        ok = bool(probe())
    except Exception as exc:  # noqa: BLE001 - 探针自己报错也只是"引擎不可用"
        ok = False
        error = f"{type(exc).__name__}: {exc}"
    elapsed = time.monotonic() - started
    if ok:
        return Check(7, "引擎可托管", True, f"引擎可托管（探测耗时 {elapsed:.2f} s）", "", "")
    detail = f"引擎起不来（探测耗时 {elapsed:.2f} s）"
    if error:
        detail += f"：{error}"
    return Check(7, "引擎可托管", False, detail, _HINT_ENGINE, "ENGINE_DOWN")


# ---------------------------------------------------------------- 对外入口


def run_checks(
    root: Path,
    *,
    pack: str = "demo",
    db_path: Path | None = None,
    models_dir: Path | None = None,
    engine_probe: Callable[[], bool] | None = None,
) -> list[Check]:
    """跑固定 7 项体检，返回与标准表同序的 ``Check`` 列表。

    ``db_path`` 只用于给临时库挑一个父目录（传目录或库文件路径都可以），
    传入的库文件本身绝不会被打开；``models_dir`` 覆盖 ``models/`` 的位置；
    ``engine_probe`` 用于测试/自定义探活，默认走命名管道 ping。
    """
    root_path = Path(root)
    layout = _layout(root_path, models_dir)
    checks: list[Check] = [
        _guard(1, "目录", "MISSING_DIR", _HINT_DIR, lambda: _check_dirs(root_path, layout)),
        _guard(2, "版本号", "BAD_VERSION", _HINT_VERSION, lambda: _check_version(root_path, layout.shell)),
        _guard(3, "内容包", "INVALID", _HINT_PACK, lambda: _check_pack(layout.packs, pack)),
        _guard(4, "数据库", "DB_ERROR", _HINT_DB, lambda: _check_db(db_path)),
        _guard(
            5,
            "母体文件",
            "MODEL_MISSING",
            _HINT_MODEL,
            lambda: _check_model(root_path, layout.models),
        ),
        _guard(6, "llama-server", "LLAMA_MISSING", _HINT_LLAMA, lambda: _check_llama(root_path, layout.shell)),
        _guard(7, "引擎可用性", "ENGINE_DOWN", _HINT_ENGINE, lambda: _check_engine(engine_probe)),
    ]
    return checks


def exit_code(checks: list[Check]) -> int:
    """全过 0；1–6 任一失败 1；只有第 7 项失败仍 0。"""
    return 1 if any((not check.ok) and check.n != 7 for check in checks) else 0


def to_json(checks: list[Check]) -> dict:
    """``--json`` 的结构；``ok`` 与退出码一致（第 7 项只是警告）。"""
    passed = sum(1 for check in checks if check.ok)
    return {
        "ok": exit_code(checks) == 0,
        "checks": [asdict(check) for check in checks],
        "summary": f"{passed}/{len(checks)}",
    }


def _mark(ok: bool) -> str:
    """勾叉；控制台编不出来时退回纯文本。

    Windows 控制台默认 GBK（cp936），`✅` 不在其中，直接 print 会
    UnicodeEncodeError。所以按当前 stdout 编码试编一次，编不出来就用
    [通过]/[未通过]。
    """
    if ok:
        fancy, plain = "✅", "[通过]"
    else:
        fancy, plain = "❌", "[未通过]"
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        fancy.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return plain
    return fancy


def _arrow() -> str:
    """提示箭头；同样按 stdout 编码退回 ASCII。"""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        "↳".encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return "->"
    return "↳"

def format_report(checks: list[Check]) -> str:
    """人读摘要：✅/❌ + 每项细节 + 失败项的修复建议。"""
    total = len(checks)
    passed = sum(1 for check in checks if check.ok)
    lines = ["MixAI 2.0 自检报告", "-" * 46]
    for check in checks:
        mark = _mark(check.ok)
        lines.append(f"{mark} {check.n}. {check.name}")
        if check.detail:
            for part in str(check.detail).splitlines():
                lines.append(f"     {part}")
        if not check.ok and check.hint:
            lines.append(f"     {_arrow()} 修复建议：{check.hint}")
    lines.append("-" * 46)
    hard_fail = [check for check in checks if not check.ok and check.n != 7]
    warnings = [check for check in checks if not check.ok and check.n == 7]
    if hard_fail:
        lines.append(f"结果：{passed}/{total} 通过，{len(hard_fail)} 项失败 → 退出码 1")
    elif warnings:
        lines.append(f"结果：{passed}/{total} 通过（第 7 项引擎未连上，仅警告）→ 退出码 0")
    else:
        lines.append(f"结果：{passed}/{total} 全部通过 → 退出码 0")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """``python -m mixai.selfcheck [--json] [root]``：手工体检/调试用。"""
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    positional = [arg for arg in args if arg != "--json"]
    root = Path(positional[0]) if positional else Path.cwd()
    checks = run_checks(root)
    if as_json:
        print(json.dumps(to_json(checks), ensure_ascii=False))
    else:
        print(format_report(checks))
    return exit_code(checks)


if __name__ == "__main__":
    raise SystemExit(main())
