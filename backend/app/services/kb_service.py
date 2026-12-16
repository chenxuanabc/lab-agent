import hashlib
from pathlib import Path
import re

import chromadb
from chromadb.api.models.Collection import Collection
from chromadb.utils import embedding_functions

from app.config import BASE_DIR

KB_DIR = BASE_DIR / "data" / "kb"
CHROMA_DIR = BASE_DIR / "data" / "chroma"

DEFAULT_COLLECTION_NAME = "lab_kb"
DEFAULT_CHUNK_SIZE = 220
DEFAULT_CHUNK_OVERLAP = 40
DEFAULT_TOP_K = 3
DEFAULT_MIN_SCORE = 0.45

_collection: Collection | None = None
_embedding_fn = None


def get_embedding_fn():
    """懒加载 embedding 模型：优先使用本地缓存，缺失时再在线拉取。"""
    global _embedding_fn
    if _embedding_fn is not None:
        return _embedding_fn
    try:
        _embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="BAAI/bge-small-zh-v1.5",
            local_files_only=True,
        )
    except Exception:
        _embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name="BAAI/bge-small-zh-v1.5"
        )
    return _embedding_fn


def _split_long_text(text: str, chunk_size: int, overlap: int) -> list[str]:
    """按段落/句子优先切分长文本，超长段落再按字符滑窗切分并保留重叠。"""
    text = text.strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    # 先按换行拆成自然段，再对超长自然段按中文句末标点细分
    raw_units: list[str] = []
    for para in [p.strip() for p in text.splitlines() if p.strip()]:
        if len(para) <= chunk_size:
            raw_units.append(para)
        else:
            sentences = [
                s.strip()
                for s in re.split(r"(?<=[。！？；;!?])", para)
                if s.strip()
            ]
            for sent in sentences:
                if len(sent) <= chunk_size:
                    raw_units.append(sent)
                else:
                    step = max(1, chunk_size - overlap)
                    for i in range(0, len(sent), step):
                        piece = sent[i : i + chunk_size].strip()
                        if piece:
                            raw_units.append(piece)

    chunks: list[str] = []
    current = ""
    for unit in raw_units:
        candidate = f"{current}\n{unit}" if current else unit
        if len(candidate) <= chunk_size:
            current = candidate
            continue

        if current:
            chunks.append(current)
            tail = current[-overlap:].strip() if overlap > 0 else ""
            if tail and len(tail) + 1 + len(unit) <= chunk_size:
                current = f"{tail}\n{unit}"
            else:
                current = unit
        else:
            current = unit

    if current:
        chunks.append(current)
    return chunks


def split_markdown(
    text: str,
    source: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[dict]:
    """两级 Markdown 切分：先按二级标题分节，再对超长章节做滑窗切分。

    每个 chunk 头部自动拼接 `[source | 章节名]`，避免切分后丢失文档与主题上下文。
    """
    text = text.strip()
    if not text:
        return []

    stem = Path(source).stem
    doc_title = stem
    sections: list[tuple[str, list[str]]] = []
    current_section = "总览"
    current_lines: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# ") and not line.startswith("## "):
            doc_title = line[2:].strip() or stem
            continue
        if line.startswith("## "):
            if current_lines:
                sections.append((current_section, current_lines))
                current_lines = []
            current_section = line[3:].strip() or "未命名章节"
            continue
        current_lines.append(line)

    if current_lines:
        sections.append((current_section, current_lines))

    results: list[dict] = []
    chunk_idx = 0
    for section_title, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue
        pieces = _split_long_text(body, chunk_size=chunk_size, overlap=overlap)
        for piece in pieces:
            header = f"[{source} | {doc_title} - {section_title}]"
            results.append(
                {
                    "id": f"{stem}__c{chunk_idx}",
                    "text": f"{header}\n{piece}",
                    "source": source,
                    "section": section_title,
                    "chunk_index": chunk_idx,
                }
            )
            chunk_idx += 1
    return results


def load_kb_documents(
    kb_dir: Path = KB_DIR,
    use_chunking: bool = True,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[dict]:
    """从知识库目录加载 Markdown 文档，支持整篇模式与切分模式。"""
    records: list[dict] = []
    for path in sorted(kb_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            continue
        if use_chunking:
            records.extend(
                split_markdown(
                    text,
                    source=path.name,
                    chunk_size=chunk_size,
                    overlap=overlap,
                )
            )
        else:
            records.append(
                {
                    "id": path.stem,
                    "text": f"[{path.name}]\n{text}",
                    "source": path.name,
                    "section": "全文",
                    "chunk_index": 0,
                }
            )
    return records


def _compute_kb_fingerprint(
    kb_dir: Path, use_chunking: bool, chunk_size: int, overlap: int
) -> str:
    hasher = hashlib.sha256()
    hasher.update(
        f"v2|chunk={use_chunking}|size={chunk_size}|overlap={overlap}".encode("utf-8")
    )
    for path in sorted(kb_dir.glob("*.md")):
        hasher.update(path.name.encode("utf-8"))
        hasher.update(path.read_bytes())
    return hasher.hexdigest()[:16]


def build_collection(
    client=None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    use_chunking: bool = True,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
    kb_dir: Path = KB_DIR,
    force_rebuild: bool = False,
) -> Collection:
    """构建或复用指定 Chroma collection；当知识库内容或切分配置变化时自动重建。"""
    kb_dir.mkdir(parents=True, exist_ok=True)
    if client is None:
        CHROMA_DIR.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(path=str(CHROMA_DIR))

    fingerprint = _compute_kb_fingerprint(kb_dir, use_chunking, chunk_size, overlap)
    existing = None
    try:
        existing = client.get_collection(
            name=collection_name, embedding_function=get_embedding_fn()
        )
    except Exception:
        existing = None

    if existing is not None:
        meta = existing.metadata or {}
        same_fp = meta.get("kb_fingerprint") == fingerprint
        same_space = meta.get("hnsw:space") == "cosine"
        if not force_rebuild and same_fp and same_space and existing.count() > 0:
            return existing
        client.delete_collection(name=collection_name)

    col = client.create_collection(
        name=collection_name,
        embedding_function=get_embedding_fn(),
        metadata={
            "hnsw:space": "cosine",
            "kb_fingerprint": fingerprint,
            "use_chunking": str(use_chunking),
            "chunk_size": chunk_size,
            "overlap": overlap,
        },
    )
    records = load_kb_documents(
        kb_dir=kb_dir,
        use_chunking=use_chunking,
        chunk_size=chunk_size,
        overlap=overlap,
    )
    if records:
        col.add(
            ids=[r["id"] for r in records],
            documents=[r["text"] for r in records],
            metadatas=[
                {
                    "source": r["source"],
                    "section": r["section"],
                    "chunk_index": r["chunk_index"],
                }
                for r in records
            ],
        )
    return col


def get_collection(force_rebuild: bool = False) -> Collection:
    """获取默认持久化向量库（已启用 Markdown 切分）。"""
    global _collection
    if _collection is not None and not force_rebuild:
        return _collection
    _collection = build_collection(
        client=None,
        collection_name=DEFAULT_COLLECTION_NAME,
        use_chunking=True,
        chunk_size=DEFAULT_CHUNK_SIZE,
        overlap=DEFAULT_CHUNK_OVERLAP,
        kb_dir=KB_DIR,
        force_rebuild=force_rebuild,
    )
    return _collection


def rebuild_collection() -> Collection:
    """强制重建默认持久化知识库索引。"""
    return get_collection(force_rebuild=True)


_STOP_CHARS = set("的了吗呢啊吧呀哦嘛么什哪几怎能可要会是在有和与或把被让给我你他她它这那")


def _extract_lexical_terms(text: str) -> set[str]:
    """提取查询中的英文/数字词元与中文二元组，用于轻量关键词重排。"""
    lowered = text.lower()
    terms: set[str] = set()
    for token in re.findall(r"[a-z0-9][a-z0-9:._-]*", lowered):
        if len(token) >= 2:
            terms.add(token)
    for run in re.findall(r"[\u4e00-\u9fff]+", lowered):
        filtered = "".join(ch for ch in run if ch not in _STOP_CHARS)
        if len(filtered) >= 2:
            for i in range(len(filtered) - 1):
                terms.add(filtered[i : i + 2])
        elif filtered:
            terms.add(filtered)
    return terms


def _lexical_overlap_score(query: str, doc: str) -> float:
    terms = _extract_lexical_terms(query)
    if not terms:
        return 0.0
    doc_lower = doc.lower()
    matched = sum(1 for t in terms if t in doc_lower)
    return matched / len(terms)


def search_with_meta(
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    collection: Collection | None = None,
    use_hybrid: bool = True,
) -> list[dict]:
    """结构化检索知识库：向量余弦召回 + 轻量关键词重叠重排（Hybrid Rerank）。"""
    col = collection or get_collection()
    count = col.count()
    if count == 0:
        return []

    limit = min(max(top_k * 4, 12), count)
    res = col.query(query_texts=[query], n_results=limit)
    ids = (res.get("ids") or [[]])[0]
    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    distances = (res.get("distances") or [[]])[0]

    space = (col.metadata or {}).get("hnsw:space", "l2")
    hits: list[dict] = []
    for doc_id, doc, meta, dist in zip(ids, docs, metas, distances):
        meta = meta or {}
        dense_score = (
            max(0.0, 1.0 - float(dist))
            if space == "cosine"
            else 1.0 / (1.0 + float(dist))
        )
        lex_score = _lexical_overlap_score(query, doc) if use_hybrid else 0.0
        if dense_score < min_score and not (
            use_hybrid and dense_score >= min_score - 0.08 and lex_score >= 0.35
        ):
            continue
        final_score = (
            0.78 * dense_score + 0.22 * lex_score if use_hybrid else dense_score
        )
        hits.append(
            {
                "id": doc_id,
                "source": meta.get("source") or "",
                "section": meta.get("section") or "",
                "chunk_index": meta.get("chunk_index", 0),
                "dense_score": round(dense_score, 4),
                "lexical_score": round(lex_score, 4),
                "score": round(final_score, 4),
                "content": doc,
            }
        )

    hits.sort(key=lambda x: x["score"], reverse=True)
    return hits[:top_k]


def search(
    query: str,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    collection: Collection | None = None,
) -> str:
    """根据用户提问检索知识库，返回拼接后的高相关片段。"""
    hits = search_with_meta(
        query=query,
        top_k=top_k,
        min_score=min_score,
        collection=collection,
    )
    return "\n\n".join(item["content"] for item in hits)


def warmup():
    """启动时预热：把模型加载 + 首次检索的开销付在启动阶段，别落在第一个用户请求上。"""
    col = get_collection()
    if col.count() > 0:
        col.query(query_texts=["预热"], n_results=1)
