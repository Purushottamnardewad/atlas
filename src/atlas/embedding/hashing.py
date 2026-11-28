"""An embedder that needs no model.

Each term is hashed to a position in the vector and a sign, and the vector is
normalised. Two texts that share words end up close, and that is all it
knows: no synonyms, no meaning. It is here so the whole pipeline can run in
tests and on a machine with nothing downloaded, and as a floor that a real
model has to clear.
"""

import hashlib
import math

from atlas.retrieval.text import code_terms


class HashingEmbedder:
    def __init__(self, dimensions: int = 256) -> None:
        self.dimensions = dimensions
        self.name = f"hashing:{dimensions}"

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for term in code_terms(text):
            digest = hashlib.blake2b(term.encode(), digest_size=8).digest()
            position = int.from_bytes(digest[:4], "big") % self.dimensions
            # the sign keeps unrelated terms that collide from always adding up
            vector[position] += 1.0 if digest[4] & 1 else -1.0
        length = math.sqrt(sum(x * x for x in vector))
        return [x / length for x in vector] if length else vector

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)
