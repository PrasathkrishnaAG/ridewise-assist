"""Structured policy store, section parser, and BM25 retriever with citations.

Designed for adaptability: policy documents live as section-annotated Markdown
files in `policies/docs/`. Updating or adding a policy version automatically
rebuilds the section index without modifying application logic.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

DEFAULT_DOCS_DIR = Path(__file__).resolve().parent.parent / "policies" / "docs"
DEFAULT_INDEX_PATH = Path(__file__).resolve().parent.parent / "policies" / "policy_chunks.json"

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "in", "is", "it", "of", "on", "or", "that", "the", "to", "was", "were",
    "will", "with", "what", "when", "where", "which", "who", "how", "can",
    "do", "does", "if", "my", "i", "me", "we", "you", "your", "their",
}


@dataclass
class PolicyChunk:
    chunk_id: str
    doc_id: str
    title: str
    version: str
    effective_from_ist: str
    effective_until_ist: str | None
    source_file: str
    section: str
    content: str

    def citation(self) -> str:
        return f"{self.doc_id} (v{self.version}) — {self.section}"


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", text.lower())
    expanded: list[str] = []
    for tok in tokens:
        if tok not in STOPWORDS:
            expanded.append(tok)
        if "-" in tok or "_" in tok:
            for part in re.split(r"[-_]", tok):
                if part and part not in STOPWORDS:
                    expanded.append(part)
    return expanded


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    if not raw.startswith("---"):
        return {}, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw
    meta: dict[str, str] = {}
    for line in parts[1].strip().splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, parts[2].strip()


def parse_policy_markdown(path: Path) -> list[PolicyChunk]:
    """Parse a single policy Markdown file into section-level PolicyChunks."""
    raw = path.read_text(encoding="utf-8")
    meta, body = _parse_frontmatter(raw)
    doc_id = meta.get("doc_id", path.stem)
    title = meta.get("title", path.stem)
    version = meta.get("version", "1.0")
    effective_from = meta.get("effective_from_ist", "")
    effective_until = meta.get("effective_until_ist") or None
    source_file = meta.get("source_file", str(path))

    sections = re.split(r"(?m)^##\s+", body)
    chunks: list[PolicyChunk] = []
    for idx, sec in enumerate(sections):
        sec = sec.strip()
        if not sec:
            continue
        lines = sec.splitlines()
        heading = lines[0].strip()
        content = "\n".join(lines[1:]).strip() if len(lines) > 1 else heading
        chunk_id = f"{doc_id}::sec-{idx}"
        chunks.append(
            PolicyChunk(
                chunk_id=chunk_id,
                doc_id=doc_id,
                title=title,
                version=version,
                effective_from_ist=effective_from,
                effective_until_ist=effective_until,
                source_file=source_file,
                section=heading,
                content=content,
            )
        )
    return chunks


class PolicyRetriever:
    """In-memory BM25 retriever over structured RideWise policy sections."""

    def __init__(
        self,
        docs_dir: Path = DEFAULT_DOCS_DIR,
        index_path: Path = DEFAULT_INDEX_PATH,
    ) -> None:
        self.docs_dir = Path(docs_dir)
        self.index_path = Path(index_path)
        self.chunks: list[PolicyChunk] = []
        self._doc_tokens: list[list[str]] = []
        self._doc_tf: list[Counter[str]] = []
        self._idf: dict[str, float] = {}
        self._avgdl: float = 1.0
        self.reload()

    def reload(self) -> int:
        """Reload all markdown policy files and rebuild the JSON index + BM25 stats."""
        chunks: list[PolicyChunk] = []
        if self.docs_dir.exists():
            for md_file in sorted(self.docs_dir.glob("*.md")):
                chunks.extend(parse_policy_markdown(md_file))
        self.chunks = chunks
        self._build_bm25()
        if self.chunks:
            self.index_path.parent.mkdir(parents=True, exist_ok=True)
            self.index_path.write_text(
                json.dumps([asdict(c) for c in self.chunks], indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        return len(self.chunks)

    def _build_bm25(self) -> None:
        self._doc_tokens = []
        self._doc_tf = []
        df: Counter[str] = Counter()
        for chunk in self.chunks:
            combined = f"{chunk.doc_id} {chunk.title} v{chunk.version} {chunk.section} {chunk.content}"
            toks = _tokenize(combined)
            self._doc_tokens.append(toks)
            tf = Counter(toks)
            self._doc_tf.append(tf)
            for term in tf:
                df[term] += 1

        n_docs = len(self.chunks)
        self._avgdl = (
            sum(len(t) for t in self._doc_tokens) / n_docs if n_docs > 0 else 1.0
        )
        self._idf = {
            term: math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def list_policies(self) -> list[dict[str, Any]]:
        """Return summary metadata of all loaded policy documents."""
        seen: dict[str, dict[str, Any]] = {}
        for c in self.chunks:
            if c.doc_id not in seen:
                seen[c.doc_id] = {
                    "doc_id": c.doc_id,
                    "title": c.title,
                    "version": c.version,
                    "effective_from_ist": c.effective_from_ist,
                    "effective_until_ist": c.effective_until_ist,
                    "source_file": c.source_file,
                    "sections": [],
                }
            seen[c.doc_id]["sections"].append(c.section)
        return list(seen.values())

    def search(
        self,
        query: str,
        top_k: int = 5,
        doc_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search policy sections using BM25 + optional doc_id filter."""
        if not self.chunks:
            return []

        q_tokens = _tokenize(query)
        q_lower = query.lower()
        k1, b = 1.5, 0.75
        scored: list[tuple[float, PolicyChunk]] = []

        for idx, chunk in enumerate(self.chunks):
            if doc_id and chunk.doc_id.lower() != doc_id.lower():
                continue
            tf = self._doc_tf[idx]
            dl = len(self._doc_tokens[idx]) or 1
            score = 0.0
            for term in q_tokens:
                if term not in tf:
                    continue
                freq = tf[term]
                idf = self._idf.get(term, 0.0)
                denom = freq + k1 * (1.0 - b + b * (dl / self._avgdl))
                score += idf * (freq * (k1 + 1.0)) / denom

            # Exact doc_id or heading phrase boost
            if chunk.doc_id.lower() in q_lower:
                score += 4.0
            if any(w in chunk.section.lower() for w in q_tokens):
                score += 1.0

            if score > 0 or doc_id:
                scored.append((score, chunk))

        scored.sort(key=lambda x: x[0], reverse=True)
        results: list[dict[str, Any]] = []
        for score, chunk in scored[:top_k]:
            results.append(
                {
                    "citation": chunk.citation(),
                    "doc_id": chunk.doc_id,
                    "title": chunk.title,
                    "version": chunk.version,
                    "effective_from_ist": chunk.effective_from_ist,
                    "effective_until_ist": chunk.effective_until_ist,
                    "section": chunk.section,
                    "content": chunk.content,
                    "score": round(score, 3),
                }
            )
        return results
