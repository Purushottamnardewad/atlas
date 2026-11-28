from typing import Protocol


class EmbedderError(Exception):
    pass


class Embedder(Protocol):
    """Turns text into vectors.

    `name` is stored next to every vector. Vectors from different models live
    in different spaces, so search only ever compares ones with the same name.
    """

    name: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def get_embedder(spec: str, base_url: str | None = None, api_key: str | None = None) -> Embedder:
    """Build an embedder from a spec like `local:BAAI/bge-small-en-v1.5`.

    local:<model>     a sentence-transformers model run on this machine
    openai:<model>    any server that speaks the OpenAI embeddings API
    hashing[:<size>]  no model at all, see HashingEmbedder
    """
    kind, _, rest = spec.partition(":")
    if kind == "hashing":
        from atlas.embedding.hashing import HashingEmbedder

        return HashingEmbedder(int(rest)) if rest else HashingEmbedder()
    if kind == "local" and rest:
        from atlas.embedding.local import LocalEmbedder

        return LocalEmbedder(rest)
    if kind == "openai" and rest:
        from atlas.embedding.remote import OpenAICompatibleEmbedder

        return OpenAICompatibleEmbedder(rest, base_url=base_url, api_key=api_key)
    raise EmbedderError(
        f"don't know how to build embedder {spec!r}, "
        "expected local:<model>, openai:<model> or hashing"
    )
