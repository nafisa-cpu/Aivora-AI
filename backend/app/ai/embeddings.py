import hashlib
import math
import re
from threading import Lock
import numpy as np

from app.config import get_settings

_DOC_WIDE_INTENT_RE = re.compile(
    r"\b(?:summar(?:y|ize|ise)|overview|key\s*points?|takeaways?|chapters?|all\s+sections?|what\s+is\s+(?:in\s+)?(?:this|the)\s+(?:document|file|pdf|docx|report|notes?))\b",
    re.IGNORECASE,
)

_QUERY_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for", "of",
    "with", "by", "from", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "this", "that", "these", "those",
    "it", "its", "as", "into", "about", "what", "which", "who", "whom", "when",
    "where", "why", "how", "can", "could", "should", "would", "will", "may",
    "please", "tell", "me", "give", "show", "create", "make", "draw", "explain",
}


def _meaningful_terms(text: str) -> list[str]:
    return [
        t
        for t in re.findall(r"[a-zA-Z0-9_]+", (text or "").lower())
        if len(t) > 1 and t not in _QUERY_STOPWORDS
    ]


class LocalEmbeddingEngine:
    """Lazy-loads SentenceTransformer; falls back to deterministic local n-gram hashing + lexical hybrid scoring."""

    def __init__(self):
        self._lock = Lock()
        self._model = None
        self._attempted_load = False
        self._mode = "uninitialized"
        self.dim = 384

    def _ensure_model(self):
        if self._attempted_load:
            return
        with self._lock:
            if self._attempted_load:
                return
            self._attempted_load = True
            settings = get_settings()
            try:
                from sentence_transformers import SentenceTransformer

                self._model = SentenceTransformer(settings.EMBEDDING_MODEL, local_files_only=True)
                self._mode = f"sentence-transformers:{settings.EMBEDDING_MODEL}"
            except Exception:
                if settings.EMBEDDING_AUTO_DOWNLOAD:
                    try:
                        from sentence_transformers import SentenceTransformer

                        self._model = SentenceTransformer(settings.EMBEDDING_MODEL)
                        self._mode = f"sentence-transformers:{settings.EMBEDDING_MODEL}"
                    except Exception:
                        self._model = None
                        self._mode = "local-hash-384d"
                else:
                    self._model = None
                    self._mode = "local-hash-384d"

    @property
    def mode(self) -> str:
        if not self._attempted_load:
            return "lazy-sentence-transformers"
        return self._mode

    def _hash_embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = re.findall(r"[a-zA-Z0-9_]+", (text or "").lower())
        if not tokens:
            return vec
        features = list(tokens)
        for tok in tokens:
            if len(tok) >= 3:
                for i in range(len(tok) - 2):
                    features.append(tok[i : i + 3])
        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [round(v / norm, 6) for v in vec]

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        self._ensure_model()
        if self._model is not None:
            vectors = self._model.encode(texts, normalize_embeddings=True)
            return [[float(x) for x in row] for row in vectors]
        return [self._hash_embed(t) for t in texts]

    def search_chunks(
        self,
        query: str,
        chunks: list,
        top_k: int = 5,
    ) -> list[tuple[object, float]]:
        if not chunks:
            return []
        q_vec = np.array(self.embed_texts([query]), dtype=np.float32)
        dim = q_vec.shape[1]

        valid_chunks = []
        matrix_rows = []
        for ch in chunks:
            emb = ch.embedding_json
            if emb and len(emb) == dim:
                valid_chunks.append(ch)
                matrix_rows.append(emb)

        if not valid_chunks:
            return []

        matrix = np.array(matrix_rows, dtype=np.float32)
        q_norm = np.linalg.norm(q_vec, axis=1, keepdims=True)
        q_norm[q_norm == 0] = 1.0
        q_vec = q_vec / q_norm

        m_norm = np.linalg.norm(matrix, axis=1, keepdims=True)
        m_norm[m_norm == 0] = 1.0
        matrix = matrix / m_norm

        n_candidates = min(len(valid_chunks), max(top_k * 3, 15))
        semantic_scores = [0.0] * len(valid_chunks)
        try:
            import faiss

            index = faiss.IndexFlatIP(dim)
            index.add(matrix)
            scores, indices = index.search(q_vec, n_candidates)
            candidate_pairs = [
                (int(idx), float(score))
                for score, idx in zip(scores[0], indices[0])
                if idx >= 0
            ]
        except Exception:
            sims = (matrix @ q_vec[0]).tolist()
            candidate_pairs = sorted(enumerate(sims), key=lambda x: x[1], reverse=True)[:n_candidates]

        for idx, sc in candidate_pairs:
            semantic_scores[idx] = sc

        q_terms = set(_meaningful_terms(query))
        is_doc_wide = bool(_DOC_WIDE_INTENT_RE.search(query or ""))
        lowered_q = (query or "").strip().lower()

        ranked: list[tuple[object, float, float]] = []
        for idx, sem_score in candidate_pairs:
            ch = valid_chunks[idx]
            content_lower = (ch.content or "").lower()
            c_terms = set(_meaningful_terms(content_lower))
            overlap_ratio = (len(q_terms & c_terms) / len(q_terms)) if q_terms else 0.0
            phrase_bonus = 0.2 if (len(lowered_q) >= 6 and lowered_q in content_lower) else 0.0
            hybrid = 0.65 * max(0.0, sem_score) + 0.35 * overlap_ratio + phrase_bonus
            ranked.append((ch, hybrid, overlap_ratio))

        ranked.sort(key=lambda item: item[1], reverse=True)

        if is_doc_wide or not q_terms:
            return [(ch, score) for ch, score, _ in ranked[:top_k]]

        # Require meaningful term overlap OR strong semantic similarity so unrelated docs aren't injected
        filtered = [
            (ch, score)
            for ch, score, overlap in ranked
            if overlap > 0 or score >= 0.30
        ]
        return filtered[:top_k]


embedding_engine = LocalEmbeddingEngine()
