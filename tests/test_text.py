import pytest

from atlas.retrieval.text import (
    code_query_terms,
    code_terms,
    identifier_parts,
    is_test_path,
    keyword_header,
)


@pytest.mark.parametrize(
    ("identifier", "parts"),
    [
        ("parse_config", ["parse", "config"]),
        ("HttpRequest", ["http", "request"]),
        ("HTTPResponse", ["http", "response"]),
        ("_get_response_async", ["get", "response", "async"]),
        ("sha256", ["sha", "256"]),
        ("plain", ["plain"]),
    ],
)
def test_identifier_parts(identifier, parts):
    assert identifier_parts(identifier) == parts


def test_identifiers_are_split_and_also_kept_whole():
    assert code_terms("def get_host(self):") == ["def", "get_host", "get", "host", "self"]
    assert code_terms("HttpRequest") == ["httprequest", "http", "request"]


def test_words_are_stemmed_so_inflections_meet():
    assert code_terms("hashed hashing hashes") == ["hash", "hash", "hash"]
    assert code_terms("validated") == code_terms("validates")
    # parts of an identifier are stemmed too, the whole identifier is not
    assert code_terms("cleaned_values") == ["cleaned_values", "clean", "valu"]


def test_query_terms_drop_filler_and_repeats():
    assert code_query_terms("Where is the Host header of a request checked?") == [
        "host",
        "header",
        "request",
        "check",
    ]
    assert code_query_terms("how does it do that") == []


def test_identifier_in_a_question_is_searched_whole_and_in_parts():
    assert code_query_terms("what calls get_host") == ["call", "get_host", "get", "host"]


def test_question_and_code_meet_on_the_same_terms():
    code = set(code_terms("def get_available_name(self, name): return clean_filename(name)"))

    assert {"avail", "name", "clean", "filenam"} <= code
    assert set(code_query_terms("available names")) <= code


def test_keyword_header_repeats_the_end_of_the_name():
    header = keyword_header("django/http/request.py", "django.http.request.HttpRequest.get_host")

    terms = code_terms(header)
    assert terms.count("host") == 2
    assert terms.count("request") == 4  # path, module, class twice
    assert terms.count("django") == 2


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/auth_tests/models.py", True),
        ("pkg/tests/helpers.py", True),
        ("pkg/test_views.py", True),
        ("pkg/views_test.py", True),
        ("pkg/tests.py", True),
        ("conftest.py", True),
        ("django/test/testcases.py", False),
        ("pkg/contest.py", False),
        ("pkg/latest_news.py", False),
        ("src/router.test.ts", True),
        ("src/components/Button.spec.tsx", True),
        ("src/__tests__/router.ts", True),
        ("src/testing.ts", False),
        ("src/contest.ts", False),
    ],
)
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected
