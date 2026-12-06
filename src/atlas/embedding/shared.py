import threading
from collections.abc import Callable


class SharedEmbedder:
    """One embedding model for every thread that needs it, loaded when first needed.

    A local model on the GPU is not something several threads should call at
    once, and loading a copy per thread would cost more than waiting a few
    milliseconds for a turn.
    """

    def __init__(self, build: Callable[[], object]) -> None:
        self._build = build
        self._embedder = None
        self._lock = threading.Lock()

    def get(self) -> "SharedEmbedder":
        with self._lock:
            if self._embedder is None:
                self._embedder = self._build()
        return self

    @property
    def name(self) -> str:
        return self.get()._embedder.name

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            return self._embedder.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        with self._lock:
            return self._embedder.embed_query(text)
