"""文档入口（core 2.5.0）：上传 PDF / DOCX → 本地解析 → 模型预填六问 → 人确认 → 现有规则。

这个模块只做“感知”：把文档里的原话翻成 cases 的字段候选（带逐字引用与页号）。
判定仍然交给 /api/run 与 87 条规则——模型不写 verdict、不评问题。
没有新增判定链，也没有第二条推理出口：抽取直接调 ProviderManager.infer(capability="extract")。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
from xml.etree import ElementTree as ET

SUPPORTED = (".pdf", ".docx", ".txt", ".md")
MAX_BYTES = 20 * 1024 * 1024
CHUNK_CHARS = 1100
MAX_CHUNKS = 8

#: 让模型预填的字段（六问 + 泄漏 / 基准层级 / 划分）。
FIELDS: tuple[str, ...] = (
    "goal_type",
    "modality",
    "metric",
    "task_use",
    "sample_unit",
    "n_eff",
    "prior",
    "leakage",
    "benchmark_level",
    "split_rule",
    "delivery",
    "data_provenance",
)

_FIELD_HELP = {
    "goal_type": "任务类型，如 classification、regression、ranking、generation、detection、segmentation",
    "modality": "主数据模态，取 table / image / text / graph / sequence 之一",
    "metric": "评估指标与口径（原文怎么写的）",
    "task_use": "谁在什么场景用、怎么用（原文的说法）",
    "sample_unit": "一个独立样本是什么（受试者 / 图像 / 文档 / 时间窗…）",
    "n_eff": "有效（独立）样本数，整数；原文没有就 null",
    "prior": "结构先验或先验假设（原文的说法）",
    "leakage": "数据泄漏情况，取 none / same_system / same_batch / same_field / same_time / preprocess_full / aug_before_split / unknown；原文没说就 null",
    "benchmark_level": "对照层级，取 L0 / L1 / L2；原文没说就 null",
    "split_rule": "训练 / 验证的划分规则（原文的说法）",
    "delivery": "交付物形态 / 交付什么（原文的说法）",
    "data_provenance": "数据来源与标注信息：数据集名 / DOI / URL / 谁标、一致性等（原文的说法）",
}

EXTRACT_SYSTEM = (
    "你是科研方案的字段抽取器。只从给定的这一段文本里找字段，不得猜测、不得补全。\n"
    "只输出一个 JSON 对象，键固定是下面 12 个；每个字段的格式都是 "
    '{"value": <值或null>, "quote": <逐字原文或null>}：\n'
    + json.dumps({k: {"value": None, "quote": None} for k in FIELDS}, ensure_ascii=False)
    + "\n字段含义：\n"
    + "\n".join(f"- {k}：{_FIELD_HELP[k]}" for k in FIELDS)
    + "\n规则：文本里没写就写 null，不要编；quote 必须是这段文本里逐字出现的连续原句（不超过 40 字），否则 null。"
    "不要解释，不要输出 JSON 以外的字。"
)


# --------------------------------------------------------------------- 解析

def _docx_text(raw: bytes) -> str:
    """用标准库读 docx（zip + word/document.xml），不依赖 lxml。"""
    with zipfile_zip(raw) as zf:
        names = zf.namelist()
        if "word/document.xml" not in names:
            raise ValueError("不是有效的 DOCX：缺少 word/document.xml")
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines: list[str] = []
    for para in root.iter(w + "p"):
        text = "".join((node.text or "") for node in para.iter(w + "t"))
        if text.strip():
            lines.append(text.strip())
    return "\n".join(lines)


class zipfile_zip:
    """薄包装：把 zipfile.ZipFile 的上下文包成单参调用。"""

    def __init__(self, raw: bytes) -> None:
        import zipfile

        self._zf = zipfile.ZipFile(io.BytesIO(raw))

    def __enter__(self):
        return self._zf

    def __exit__(self, *exc):
        self._zf.close()
        return False


def parse_document(name: str, raw: bytes) -> dict[str, Any]:
    """把上传的字节解析成 pages=[{no, text}]。失败返回 {ok:false,error,message}。"""
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED:
        return {
            "ok": False,
            "error": "UNSUPPORTED",
            "message": "只支持 PDF / DOCX / TXT / MD（旧版 .doc 请另存为 .docx）",
        }
    if not raw:
        return {"ok": False, "error": "EMPTY", "message": "文件是空的"}
    if len(raw) > MAX_BYTES:
        return {"ok": False, "error": "TOO_LARGE", "message": "文件超过 20 MB 上限"}
    notes: list[str] = []
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(raw))
            pages = []
            for index, page in enumerate(reader.pages, 1):
                try:
                    text = page.extract_text() or ""
                except Exception:  # noqa: BLE001 - 单页坏不影响其它页
                    text = ""
                pages.append({"no": index, "text": text})
            if not any((p["text"] or "").strip() for p in pages):
                return {
                    "ok": False,
                    "error": "NO_TEXT_LAYER",
                    "message": "这份 PDF 没有可读的文本层（可能是扫描件/图片版；未做 OCR）",
                }
            notes.append("PDF 按页给出，页号即原文页码。")
        elif suffix == ".docx":
            text = _docx_text(raw)
            pages = [{"no": 1, "text": text}]
            notes.append("DOCX 没有页号概念：按段落抽出，统一记第 1 页。")
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace")
            pages = [{"no": 1, "text": text}]
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "PARSE_FAILED", "message": f"解析失败：{type(exc).__name__}: {exc}"[:300]}

    chars = sum(len(p["text"] or "") for p in pages)
    if chars < 20:
        return {"ok": False, "error": "TOO_SHORT", "message": "读到的文字太短（< 20 字），没法抽字段"}
    return {"ok": True, "name": name, "kind": suffix[1:], "pages": pages, "chars": chars, "notes": notes}


def chunks_of(pages: list[Mapping[str, Any]], limit: int = CHUNK_CHARS) -> list[dict[str, Any]]:
    """按段落切块（优先在换行处断），保留页号；超过 MAX_CHUNKS 的截掉并注明。"""
    out: list[dict[str, Any]] = []
    for page in pages:
        no = int(page.get("no") or 1)
        text = str(page.get("text") or "")
        parts = [s.strip() for s in re.split(r"\n+", text) if s.strip()]
        cur = ""
        for para in parts:
            if len(cur) + len(para) + 1 <= limit:
                cur = cur + "\n" + para if cur else para
                continue
            if cur:
                out.append({"no": no, "text": cur})
                cur = ""
            while len(para) > limit:
                out.append({"no": no, "text": para[:limit]})
                para = para[limit:]
            cur = para
        if cur:
            out.append({"no": no, "text": cur})
    return out[:MAX_CHUNKS], max(0, len(out) - MAX_CHUNKS)


# --------------------------------------------------------------------- 抽取

def _norm_quote(text: str) -> str:
    """比较引用时去掉空白与常见引号，容忍排版差异。"""
    return re.sub(r"[\s“”\"'『』「」]+", "", text or "")


def _quote_ok(quote: str, chunk: str) -> bool:
    q = _norm_quote(quote)
    if len(q) < 2:
        return False
    return q in _norm_quote(chunk)


def extract_fields(providers: Any, chunks: list[Mapping[str, Any]], provider: str | None = None) -> dict[str, Any]:
    """逐块让模型抽字段；返回 {fields:{name:[候选…]}, meta:{…}}。只读，不写库。"""
    started = time.time()
    candidates: dict[str, list[dict[str, Any]]] = {name: [] for name in FIELDS}
    seen: dict[str, set] = {name: set() for name in FIELDS}
    meta: dict[str, Any] = {
        "provider": provider or getattr(providers, "current_id", ""),
        "chunks": len(chunks),
        "calls": 0,
        "errors": [],
        "dropped_unquoted": 0,
        "elapsed_s": 0.0,
    }
    for index, chunk in enumerate(chunks):
        text = str(chunk.get("text") or "")
        no = int(chunk.get("no") or 1)
        try:
            result = providers.infer(
                capability="extract",
                inputs={"page": no, "text": text},
                persona=EXTRACT_SYSTEM,
                params={"max_tokens": 1100, "top_logprobs": 2},
                subagent_id="doc_extract",
                provider=provider,
            )
            payload = result.to_dict()
        except Exception as exc:  # noqa: BLE001
            payload = {"status": "unavailable", "detail": {"reason": str(exc)}}
            meta["errors"].append(f"块 {index + 1}: {type(exc).__name__}: {exc}"[:200])
        meta["calls"] += 1
        detail = payload.get("detail") or {}
        raw = detail.get("raw")
        if not isinstance(raw, Mapping):
            meta["errors"].append(f"块 {index + 1}: 模型没返回合法 JSON（{payload.get('status')}）")
            continue
        for name in FIELDS:
            item = raw.get(name)
            if isinstance(item, Mapping):
                value = item.get("value")
                quote = item.get("quote")
            else:
                value, quote = item, None
            if value is None or (isinstance(value, str) and not value.strip()):
                continue
            if isinstance(value, (dict, list)):
                continue
            if isinstance(value, str):
                value = value.strip()
            quote = str(quote).strip() if quote is not None else ""
            ok = _quote_ok(quote, text) if quote else False
            if not quote or not ok:
                meta["dropped_unquoted"] += 1
                continue
            if name == "n_eff":
                try:
                    value = int(str(value).strip())
                except ValueError:
                    continue
            key = (str(value), _norm_quote(quote))
            if key in seen[name]:
                continue
            seen[name].add(key)
            candidates[name].append(
                {"value": value, "quote": quote, "page": no, "chunk": index + 1}
            )
    meta["elapsed_s"] = round(time.time() - started, 1)
    return {"fields": candidates, "meta": meta, "status": "ok" if any(candidates.values()) else "empty"}


# --------------------------------------------------------------------- 存取

def store_dir(state: Any) -> Path:
    """文档库目录：与 SQLite 放一起（<data>/packs/documents），内存库退回 <包>/data/documents。"""
    try:
        rows = state.runner.repo.conn.execute("PRAGMA database_list").fetchall()
        for row in rows:
            if len(row) >= 3 and row[2]:
                path = Path(row[2]).parent / "documents"
                path.mkdir(parents=True, exist_ok=True)
                return path
    except Exception:  # noqa: BLE001
        pass
    path = Path(__file__).resolve().parents[2] / "data" / "documents"
    path.mkdir(parents=True, exist_ok=True)
    return path


def new_document(name: str, raw: bytes, parsed: Mapping[str, Any]) -> dict[str, Any]:
    now = datetime.now()
    doc_id = "d" + now.strftime("%m%d%H%M%S") + secrets.token_hex(2)
    return {
        "id": doc_id,
        "name": name,
        "kind": parsed.get("kind"),
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "uploaded_at": now.isoformat(timespec="seconds"),
        "chars": parsed.get("chars", 0),
        "pages": list(parsed.get("pages") or []),
        "notes": list(parsed.get("notes") or []),
        "extraction": None,
    }


def save_document(store: Path, doc: Mapping[str, Any]) -> None:
    store = Path(store)
    store.mkdir(parents=True, exist_ok=True)
    target = store / f"{doc['id']}.json"
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)


def load_document(store: Path, doc_id: str) -> dict[str, Any] | None:
    safe = re.sub(r"[^0-9A-Za-z_\-]", "", doc_id or "")
    if not safe or safe != doc_id:
        return None
    path = Path(store) / f"{safe}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def list_documents(store: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted(Path(store).glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        ex = doc.get("extraction") or {}
        out.append(
            {
                "id": doc.get("id"),
                "name": doc.get("name"),
                "kind": doc.get("kind"),
                "size": doc.get("size"),
                "chars": doc.get("chars"),
                "uploaded_at": doc.get("uploaded_at"),
                "has_extraction": bool(ex.get("fields")),
            }
        )
    return out


def delete_document(store: Path, doc_id: str) -> bool:
    safe = re.sub(r"[^0-9A-Za-z_\-]", "", doc_id or "")
    if not safe or safe != doc_id:
        return False
    path = Path(store) / f"{safe}.json"
    if path.is_file():
        path.unlink()
        return True
    return False


def decode_upload(value: str) -> bytes:
    """接受 data URL 或裸 base64。"""
    text = str(value or "").strip()
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    text = re.sub(r"\s+", "", text)
    return base64.b64decode(text, validate=False)
