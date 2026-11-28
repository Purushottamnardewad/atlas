"""Embeddings from any server that speaks the OpenAI embeddings API.

That covers OpenAI itself and most things that imitate it (local model
servers included), which is why this is the one hosted adapter.
"""

import time

import httpx

from atlas.embedding.base import EmbedderError

DEFAULT_BASE_URL = "https://api.openai.com/v1"

# worth another try: rate limits and the server having a bad moment
_RETRYABLE = {429, 500, 502, 503, 504}


class OpenAICompatibleEmbedder:
    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        batch_size: int = 128,
        retries: int = 3,
        backoff: float = 1.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.name = f"openai:{model}"
        self._model = model
        self._batch_size = batch_size
        self._retries = retries
        self._backoff = backoff
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.Client(
            base_url=base_url or DEFAULT_BASE_URL, headers=headers, timeout=60.0
        )

    def _request(self, texts: list[str]) -> list[list[float]]:
        for attempt in range(self._retries + 1):
            try:
                response = self._client.post(
                    "/embeddings", json={"model": self._model, "input": texts}
                )
            except httpx.TransportError as exc:
                if attempt == self._retries:
                    raise EmbedderError(f"could not reach the embedding server: {exc}") from exc
            else:
                if response.status_code == 200:
                    data = response.json()["data"]
                    # the API is allowed to answer out of order
                    return [item["embedding"] for item in sorted(data, key=lambda d: d["index"])]
                if response.status_code not in _RETRYABLE or attempt == self._retries:
                    raise EmbedderError(
                        f"embedding request failed with {response.status_code}:"
                        f" {response.text[:200]}"
                    )
            time.sleep(min(self._backoff * 2**attempt, 10))
        raise EmbedderError("embedding request failed")  # pragma: no cover

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            vectors.extend(self._request(texts[start : start + self._batch_size]))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._request([text])[0]
