import re

_WORD = re.compile(r"\w+")

# closed-class words only. nothing here is tuned to a particular codebase, and
# words like "get" or "set" stay in because they mean something in code
STOPWORDS = frozenset(
    {
        "a", "an", "the", "this", "that", "these", "those", "it", "its",
        "is", "are", "was", "were", "be", "been", "being", "am",
        "do", "does", "did", "done", "doing",
        "has", "have", "had", "having",
        "i", "we", "you", "they", "he", "she", "me", "us", "them",
        "my", "our", "your", "their",
        "and", "or", "but", "nor", "so", "if", "then", "than", "as", "while",
        "of", "in", "on", "at", "to", "for", "from", "with", "by",
        "into", "onto", "about", "over", "under", "between", "through",
        "how", "where", "what", "which", "when", "who", "whom", "whose", "why",
        "can", "could", "should", "would", "will", "shall", "may", "might", "must",
        "not", "no", "yes", "there", "here",
    }
)  # fmt: skip


def words(text: str) -> list[str]:
    """Lowercased word tokens. An identifier like parse_config stays whole."""
    return _WORD.findall(text.lower())


def query_terms(query: str) -> list[str]:
    """The words of a question worth searching for, in order, without repeats."""
    seen: dict[str, None] = {}
    for word in words(query):
        if word not in STOPWORDS and len(word) > 1:
            seen.setdefault(word)
    return list(seen)
