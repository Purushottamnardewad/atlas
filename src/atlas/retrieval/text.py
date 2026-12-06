import re

import snowballstemmer

_WORD = re.compile(r"\w+")
_JS_TEST_FILE = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")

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


# -- code-aware terms ------------------------------------------------------------
#
# What the real keyword search uses. Three things on top of plain words, each
# of which earned its place on the dev split of the benchmark:
#
#   identifiers are split   get_host also yields get and host, and the whole
#                           name is kept so an exact identifier still wins
#   stemming                "hashed" in a question meets `hash` in the code
#   a path and name header  see keyword_header below

_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_stemmer = snowballstemmer.stemmer("english")
_stems: dict[str, str] = {}


def identifier_parts(identifier: str) -> list[str]:
    """parse_config -> [parse, config], HttpRequest -> [http, request]."""
    return [part.lower() for chunk in identifier.split("_") for part in _CAMEL.findall(chunk)]


def _stem(word: str) -> str:
    stem = _stems.get(word)
    if stem is None:
        # a repo has far fewer distinct words than words, so this cache does
        # nearly all the work
        stem = _stems[word] = _stemmer.stemWord(word)
    return stem


def code_terms(text: str) -> list[str]:
    """Search terms for a piece of code or a question about code."""
    terms = []
    for word in _WORD.findall(text):
        parts = identifier_parts(word)
        if len(parts) > 1:
            terms.append(word.lower())
            terms.extend(_stem(part) for part in parts)
        else:
            terms.append(_stem(word.lower()))
    return terms


def code_query_terms(query: str) -> list[str]:
    """Terms of a question, in order, without filler words or repeats."""
    seen: dict[str, None] = {}
    for word in _WORD.findall(query):
        if word.lower() in STOPWORDS or len(word) < 2:
            continue
        for term in code_terms(word):
            seen.setdefault(term)
    return list(seen)


def keyword_header(path: str, qualified_name: str) -> str:
    """Text put in front of a chunk before it is turned into terms.

    The body of a function often never says what it is called or where it
    lives, and that is frequently what a question is about. The last two parts
    of the name are repeated once so a match on `Class.method` counts for a bit
    more than a match on the package it sits in.
    """
    short = " ".join(qualified_name.split(".")[-2:])
    return f"{path} {qualified_name} {short}"


def is_test_path(path: str) -> bool:
    """Whether a file looks like test code, going by common naming."""
    *folders, filename = path.split("/")
    return (
        "tests" in folders
        or "__tests__" in folders
        or filename.startswith("test_")
        or filename.endswith("_test.py")
        or filename in ("tests.py", "conftest.py")
        # app.test.ts, app.spec.tsx
        or _JS_TEST_FILE.search(filename) is not None
    )
