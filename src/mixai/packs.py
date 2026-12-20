"""多 pack 运行时注册表（M6-A）：发现、按 pack 建库、Runner 缓存。

为什么要这一层：``Runner`` 是"一个 pack + 一个库"的绑定，而 M6 的形态是同一
进程里多个 pack 并存——每个 pack 一个独立 SQLite 文件
(``<data_dir>/packs/<name>.db``)，切换只是换一个 Runner 指针。这里只做
"扫目录 / 按需建库 / 缓存 / 线程安全"，规则语义仍归 ``runner`` / ``rules``。

设计约束：

* **只读 pack**：只读 ``manifest.json`` / ``schema.sql`` / ``rules/*.json``，
  不写 pack 目录；库文件一律落在 ``data_dir`` 下。
* **发现要容错**：``/api/packs`` 不能因为一个坏目录就整体 500，坏包跳过。
  另一个原因：并行施工时 pack 目录可能正在被别的进程写，轻量读 manifest
  比整包 ``load_pack`` 更不容易被半写入的文件带崩。
* **一 pack 一库**：不同 pack 的 Runner 各自持有连接，写各自的库；两个
  pack 的 run 可以同时进行（SQLite WAL + busy_timeout）。
* **同 pack 只建一次 Runner**：重复 ``switch`` 复用同一个对象，避免每次
  切换都重新迁移库。
* **线程安全**：``threading.RLock`` 保护 ``_runners`` / ``_current`` /
  发现缓存；请求线程可以并发地取 ``runner`` 与跑表。

演示数据说明：``ensure_demo()`` 只对 ``demo`` 包生效（演示用的本地体验数据，
不属于引擎语义；其它 pack 的库保持为空，由各自的数据导入负责）。
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Mapping

from .contracts import ErrorCode
from .pack.errors import PackError
from .runner import Runner

__all__ = [
    "PackRegistry",
    "DEFAULT_PACK",
    "DEMO_PACK",
    "DEMO_TABLE",
    "DEMO_ROWS",
    "DEMO_SCHEMA",
]

MANIFEST_FILE = "manifest.json"
SCHEMA_FILE = "schema.sql"
RULES_DIR = "rules"
DB_DIR = "packs"

#: 默认 pack 永远是 demo（见 M6 施工标准「零、不可动摇的约束」第 2 条）。
DEFAULT_PACK = "demo"
DEMO_PACK = DEFAULT_PACK
DEMO_TABLE = "orders"

#: 演示数据：与 ``app.py`` 历史上的 ``DEMO_ROWS`` 保持一致（前端六面板的默认观感）。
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

#: pack 名会进文件名（``<name>.db``），必须是安全的单段名字。
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"'`\[]?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)


# --------------------------------------------------------------------- 轻量读取

def _read_json(path: Path) -> Any:
    """读 JSON；读不了/不是 JSON 返回 ``None``（发现阶段用来跳过坏包）。"""
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _declared_tables(raw: Mapping[str, Any]) -> list[str]:
    value = raw.get("tables")
    if isinstance(value, str):
        value = [value]
    out: list[str] = []
    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, Mapping) and isinstance(item.get("name"), str):
                out.append(item["name"].strip())
    return out


def _schema_tables(root: Path) -> list[str]:
    try:
        text = (root / SCHEMA_FILE).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    return list(dict.fromkeys(_CREATE_TABLE_RE.findall(text)))


def _rule_files(root: Path, declared: Any) -> list[Path]:
    """按 manifest 声明的规则文件（支持通配符）；没声明就扫 ``rules/*.json``。"""
    entries = [item for item in declared if isinstance(item, str) and item.strip()] \
        if isinstance(declared, (list, tuple)) else []
    files: list[Path] = []
    seen: set[Path] = set()
    for entry in entries:
        entry = entry.strip()
        if any(ch in entry for ch in "*?["):
            pattern = entry if ("/" in entry or "\\" in entry) else f"{RULES_DIR}/{entry}"
            matches = sorted(root.glob(pattern))
        else:
            candidate = root / entry
            if not candidate.is_file() and not any(ch in entry for ch in "/\\"):
                candidate = root / RULES_DIR / entry
            matches = [candidate] if candidate.is_file() else []
        for path in matches:
            if path.is_file() and path not in seen:
                seen.add(path)
                files.append(path)
    if not entries:
        directory = root / RULES_DIR
        if directory.is_dir():
            files = sorted(path for path in directory.glob("*.json") if path.is_file())
    return files


def _count_rules_in(path: Path) -> int:
    payload = _read_json(path)
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, Mapping):
        rules = payload.get("rules")
        if isinstance(rules, list):
            return len(rules)
        if "id" in payload:
            return 1
    # 读不出来的文件至少按一条算：发现阶段不因半写入的文件报 0。
    return 1


def _discover_entry(root: Path) -> dict[str, Any] | None:
    """读一个 pack 目录的 manifest，捏成 ``/api/packs`` 的一项；坏包返回 ``None``。"""
    raw = _read_json(root / MANIFEST_FILE)
    if not isinstance(raw, Mapping):
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not _SAFE_NAME_RE.match(name.strip()):
        return None
    name = name.strip()
    version = raw.get("version")
    version = version.strip() if isinstance(version, str) else ""
    tables = _declared_tables(raw) or _schema_tables(root)
    rules = sum(_count_rules_in(path) for path in _rule_files(root, raw.get("rules")))
    return {
        "name": name,
        "version": version,
        "path": str(root),
        "tables": tables,
        "rules": rules,
        # 施工标准里写的是 rules_count；两个名字都给，app 直接转发哪个都行。
        "rules_count": rules,
    }


def _copy_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    copied = dict(entry)
    copied["tables"] = list(entry.get("tables") or [])
    return copied


# --------------------------------------------------------------------- 注册表

class PackRegistry:
    """进程内的多 pack 注册表：按名切换、各自建库、缓存 Runner。

    典型用法::

        registry = PackRegistry(packs_dir, data_dir, model=supervisor)
        registry.ensure_demo()               # demo 包首次使用时建库并种演示数据
        report = registry.runner.run_table("orders")

        other = registry.switch("medical")   # 首次切换时建 medical.db
        other.run_table("some_table")

        registry.close()
    """

    def __init__(
        self,
        packs_dir: str | Path,
        data_dir: str | Path,
        model: Any = None,
    ) -> None:
        self.packs_dir = Path(packs_dir)
        self.data_dir = Path(data_dir)
        self.model = model
        self._lock = threading.RLock()
        self._runners: dict[str, Runner] = {}
        self._packs: dict[str, dict[str, Any]] | None = None
        self._current: str | None = None
        self._closed = False

    # -- 发现 ------------------------------------------------------------
    def discover(self) -> list[dict[str, Any]]:
        """扫 ``packs/*/manifest.json``，按 name 排序返回可用 pack 的摘要。

        每项：``{name, version, path, tables, rules, rules_count}``。
        坏目录（没有 manifest、JSON 非法、name 不安全）直接跳过。
        """
        with self._lock:
            self._ensure_open()
            self._scan_locked()
            assert self._packs is not None
            return [
                _copy_entry(entry)
                for entry in sorted(self._packs.values(), key=lambda item: item["name"])
            ]

    # -- 当前 pack -------------------------------------------------------
    @property
    def current(self) -> str:
        """当前 pack 名；默认 demo（没有 demo 时取按名排序的第一个）。"""
        with self._lock:
            self._ensure_open()
            return self._ensure_default_locked()

    @property
    def runner(self) -> Runner:
        """当前 pack 的 Runner（首次访问时才建库/建 Runner）。"""
        with self._lock:
            self._ensure_open()
            name = self._ensure_default_locked()
            return self._runner_locked(name)

    def switch(self, name: str) -> Runner:
        """切到 ``name`` 包并返回它的 Runner；首次使用会建 ``<data_dir>/packs/<name>.db``。"""
        with self._lock:
            self._ensure_open()
            entry = self._lookup_locked(name)
            if entry is None:
                known = sorted((self._packs or {}).keys())
                raise PackError(
                    f"unknown pack: {name!r}",
                    ErrorCode.NOT_FOUND,
                    detail={"pack": str(name), "known": known,
                            "packs_dir": str(self.packs_dir)},
                )
            runner = self._runner_locked(entry["name"])
            self._current = entry["name"]
            return runner

    # -- 演示数据 --------------------------------------------------------
    def ensure_demo(self) -> bool:
        """给当前包种演示数据；只有 ``demo`` 包有演示表，其它包直接跳过。

        返回是否真的插入了记录（幂等：表已在就不重复种）。
        """
        with self._lock:
            self._ensure_open()
            name = self._current if self._current is not None else self._ensure_default_locked()
            if name != DEMO_PACK:
                return False
            runner = self._runner_locked(DEMO_PACK)
            if DEMO_TABLE not in runner.pack.tables:
                return False
            existing = {str(meta["id"]) for meta in runner.repo.list_tables()}
            if DEMO_TABLE in existing:
                return False
            runner.seed(DEMO_TABLE, DEMO_ROWS, DEMO_SCHEMA)
            return True

    # -- 库路径 / 生命周期 -----------------------------------------------
    def db_path(self, name: str) -> Path:
        """某个 pack 的独立库路径（不建库、不检查是否已存在）。"""
        if not isinstance(name, str) or not _SAFE_NAME_RE.match(name.strip()):
            raise PackError(
                f"invalid pack name: {name!r}",
                ErrorCode.INVALID,
                detail={"pack": repr(name)},
            )
        return self.data_dir / DB_DIR / f"{name.strip()}.db"

    def close(self) -> None:
        """关闭所有 Runner；幂等，且保证每个都被尝试关闭。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            runners = list(self._runners.values())
            self._runners.clear()
        for runner in runners:
            try:
                runner.close()
            except Exception:  # noqa: BLE001 - 退出路径不再抛错，避免漏关后面的库
                pass

    def __enter__(self) -> "PackRegistry":
        return self

    def __exit__(self, *exc: object) -> bool:
        self.close()
        return False

    # -- 内部（调用方已持锁） --------------------------------------------
    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("PackRegistry 已关闭，不能再使用")

    def _scan_locked(self) -> None:
        found: dict[str, dict[str, Any]] = {}
        if self.packs_dir.is_dir():
            children = sorted(
                (path for path in self.packs_dir.iterdir() if path.is_dir()),
                key=lambda path: path.name,
            )
            for child in children:
                if not (child / MANIFEST_FILE).is_file():
                    continue
                resolved = child
                try:
                    resolved = child.resolve()
                except OSError:
                    pass
                entry = _discover_entry(resolved)
                if entry is None:
                    continue
                # 同名 pack 只认排序后的第一个目录，避免两份库文件互相覆盖。
                found.setdefault(entry["name"], entry)
        self._packs = found

    def _ensure_packs_locked(self) -> dict[str, dict[str, Any]]:
        if not self._packs:
            self._scan_locked()
        assert self._packs is not None
        return self._packs

    def _ensure_default_locked(self) -> str:
        if self._current is not None:
            return self._current
        packs = self._ensure_packs_locked()
        if not packs:
            raise PackError(
                f"no pack found under {self.packs_dir}",
                ErrorCode.NOT_FOUND,
                detail={"packs_dir": str(self.packs_dir)},
            )
        names = sorted(packs)
        self._current = DEFAULT_PACK if DEFAULT_PACK in packs else names[0]
        return self._current

    def _lookup_locked(self, name: str) -> dict[str, Any] | None:
        if not isinstance(name, str) or not name.strip():
            return None
        key = name.strip()
        packs = self._ensure_packs_locked()
        entry = packs.get(key)
        if entry is None:
            # pack 目录可能刚被加进来：重扫一次再判未知。
            self._scan_locked()
            assert self._packs is not None
            entry = self._packs.get(key)
        return entry

    def _runner_locked(self, name: str) -> Runner:
        runner = self._runners.get(name)
        if runner is not None:
            return runner
        packs = self._ensure_packs_locked()
        entry = packs.get(name)
        if entry is None:
            raise PackError(
                f"unknown pack: {name!r}",
                ErrorCode.NOT_FOUND,
                detail={"pack": name, "known": sorted(packs)},
            )
        db = self.db_path(name)
        db.parent.mkdir(parents=True, exist_ok=True)
        runner = Runner(Path(entry["path"]), db, model=self.model)
        self._runners[name] = runner
        return runner
