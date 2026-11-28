"""Embedding models run on this machine through sentence-transformers.

Needs the optional dependencies: `uv sync --extra local`.
"""

from atlas.embedding.base import EmbedderError

# some models were trained with an instruction in front of the question (and
# nothing in front of the passage). leaving it out costs accuracy
QUERY_PREFIXES = {
    "BAAI/bge-": "Represent this sentence for searching relevant passages: ",
}


def _pick_device() -> str:
    import torch

    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


class LocalEmbedder:
    def __init__(self, model: str, device: str | None = None, batch_size: int = 64) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise EmbedderError(
                "local embedding models need extra packages, install them with"
                " `uv sync --extra local`"
            ) from exc
        self.name = f"local:{model}"
        self.device = device or _pick_device()
        self._batch_size = batch_size
        self._model = SentenceTransformer(model, device=self.device)
        self._query_prefix = next(
            (prefix for start, prefix in QUERY_PREFIXES.items() if model.startswith(start)), ""
        )

    def _encode(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(
            texts,
            batch_size=self._batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return vectors.tolist()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._encode([self._query_prefix + text])[0]
