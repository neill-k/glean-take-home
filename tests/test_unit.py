from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from glean.api_client import models

import server
from utils import citations, search


def _msg(author, message_type, fragments):
    return SimpleNamespace(author=author, message_type=message_type, fragments=fragments)


def _frag(*, text=None, citation=None, structured_results=None):
    return SimpleNamespace(text=text, citation=citation, structured_results=structured_results)


def _doc(*, id="", url="", title=""):
    return SimpleNamespace(id=id, url=url, title=title)


def _citation(*, doc=None, file=None, tracking_token=""):
    return SimpleNamespace(source_document=doc, source_file=file, tracking_token=tracking_token)


# ---------- build_document_specs ----------


class TestBuildDocumentSpecs:
    def test_prefers_doc_id_over_url(self):
        specs = citations.build_document_specs(
            [{"doc_id": "abc", "url": "https://x"}]
        )
        assert len(specs) == 1
        assert isinstance(specs[0], models.DocumentSpec2)
        assert specs[0].id == "abc"

    def test_falls_back_to_url_when_no_doc_id(self):
        specs = citations.build_document_specs([{"doc_id": "", "url": "https://x"}])
        assert len(specs) == 1
        assert isinstance(specs[0], models.DocumentSpec1)
        assert specs[0].url == "https://x"

    def test_deduplicates_by_doc_id(self):
        specs = citations.build_document_specs(
            [
                {"doc_id": "abc", "url": "https://a"},
                {"doc_id": "abc", "url": "https://b"},
                {"doc_id": "xyz", "url": ""},
            ]
        )
        assert len(specs) == 2

    def test_skips_hits_with_no_key(self):
        specs = citations.build_document_specs(
            [{"doc_id": "", "url": ""}, {"doc_id": "real", "url": ""}]
        )
        assert len(specs) == 1
        assert specs[0].id == "real"

    def test_empty_hits(self):
        assert citations.build_document_specs([]) == []


# ---------- render_answer_with_citations ----------


class TestRenderAnswerWithCitations:
    def test_empty_response_returns_empty_body_and_no_citations(self):
        response = SimpleNamespace(messages=None)
        body, cites = citations.render_answer_with_citations(response)
        assert body == ""
        assert cites == []

    def test_plain_text_without_citations(self):
        response = SimpleNamespace(
            messages=[
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.CONTENT,
                    [_frag(text="hello world")],
                )
            ]
        )
        body, cites = citations.render_answer_with_citations(response)
        assert body == "hello world"
        assert cites == []

    def test_skips_user_messages_and_non_content_types(self):
        response = SimpleNamespace(
            messages=[
                _msg(models.Author.USER, models.MessageType.CONTENT, [_frag(text="ignored")]),
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.UPDATE,
                    [_frag(text="also ignored")],
                ),
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.CONTENT,
                    [_frag(text="kept")],
                ),
            ]
        )
        body, _ = citations.render_answer_with_citations(response)
        assert body == "kept"

    def test_inline_citations_are_numbered_and_listed(self):
        doc_a = _doc(id="a", url="https://a", title="Paper A")
        doc_b = _doc(id="b", url="https://b", title="Paper B")
        response = SimpleNamespace(
            messages=[
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.CONTENT,
                    [
                        _frag(text="Foo "),
                        _frag(citation=_citation(doc=doc_a, tracking_token="tok-a")),
                        _frag(text=" and bar "),
                        _frag(citation=_citation(doc=doc_b)),
                        _frag(text="."),
                    ],
                )
            ]
        )
        body, cites = citations.render_answer_with_citations(response)
        assert "Foo [1] and bar [2]." in body
        assert "Sources:" in body
        assert "[1] Paper A — https://a" in body
        assert "[2] Paper B — https://b" in body
        assert cites[0]["tracking_token"] == "tok-a"
        assert cites[1]["doc_id"] == "b"

    def test_duplicate_citations_reuse_same_number(self):
        doc_a = _doc(id="a", url="https://a", title="Paper A")
        response = SimpleNamespace(
            messages=[
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.CONTENT,
                    [
                        _frag(citation=_citation(doc=doc_a)),
                        _frag(text=" see also "),
                        _frag(citation=_citation(doc=doc_a)),
                    ],
                )
            ]
        )
        body, cites = citations.render_answer_with_citations(response)
        prose = body.split("Sources:")[0]
        assert prose.count("[1]") == 2
        assert "[2]" not in prose
        assert len(cites) == 1

    def test_include_footer_false_omits_sources_list(self):
        doc_a = _doc(id="a", url="https://a", title="Paper A")
        response = SimpleNamespace(
            messages=[
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.CONTENT,
                    [_frag(text="x "), _frag(citation=_citation(doc=doc_a))],
                )
            ]
        )
        body, cites = citations.render_answer_with_citations(response, include_footer=False)
        assert "Sources:" not in body
        assert body.strip() == "x [1]"
        assert len(cites) == 1

    def test_citation_with_only_source_file_uses_file_name(self):
        file_ref = SimpleNamespace(name="file.pdf")
        response = SimpleNamespace(
            messages=[
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.CONTENT,
                    [_frag(citation=_citation(doc=None, file=file_ref))],
                )
            ]
        )
        body, cites = citations.render_answer_with_citations(response)
        assert cites[0]["title"] == "file.pdf"
        assert "[1] file.pdf" in body

    def test_citation_with_nothing_falls_back_to_untitled(self):
        response = SimpleNamespace(
            messages=[
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.CONTENT,
                    [_frag(citation=_citation(doc=None, file=None))],
                )
            ]
        )
        _, cites = citations.render_answer_with_citations(response)
        assert cites[0]["title"] == "(untitled)"

    def test_structured_results_fallback_when_no_inline_citations(self):
        doc_a = _doc(id="a", url="https://a", title="Paper A")
        sr = SimpleNamespace(document=doc_a, tracking_token="tok")
        response = SimpleNamespace(
            messages=[
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.CONTENT,
                    [_frag(text="answer text")],
                ),
                _msg(
                    models.Author.GLEAN_AI,
                    models.MessageType.UPDATE,
                    [_frag(structured_results=[sr])],
                ),
            ]
        )
        body, cites = citations.render_answer_with_citations(response)
        assert body.startswith("answer text")
        assert "Sources:" in body
        assert cites[0]["doc_id"] == "a"
        assert cites[0]["tracking_token"] == "tok"


# ---------- _answer_sync / no-results path ----------


class TestAnswerSyncNoResults:
    def test_returns_fallback_when_no_hits(self):
        bundle = {
            "question": "q",
            "queries": ["q1", "q2"],
            "results": [],
            "unique_hits": [],
        }
        with patch.object(server, "perform_searches", return_value=bundle) as mock_search, \
             patch.object(server, "_chat_with_inclusions") as mock_chat:
            result = server._answer_sync("q", n_queries=2, top_k=10)

        mock_search.assert_called_once_with("q", n_queries=2, top_k=10)
        mock_chat.assert_not_called()
        assert result == {
            "question": "q",
            "answer": "No relevant documents were found.",
            "queries": ["q1", "q2"],
            "citations": [],
        }

    def test_returns_answer_when_hits_present(self):
        bundle = {
            "question": "q",
            "queries": ["q1"],
            "results": [],
            "unique_hits": [{"doc_id": "a", "title": "A", "url": "", "rank": "1"}],
        }
        fake_response = SimpleNamespace(messages=[])
        with patch.object(server, "perform_searches", return_value=bundle), \
             patch.object(server, "_chat_with_inclusions", return_value=fake_response) as mock_chat:
            result = server._answer_sync("q", n_queries=1, top_k=10)

        mock_chat.assert_called_once()
        # Body is empty but the helper replaces it with a placeholder.
        assert result["answer"] == "(no answer produced)"
        assert result["queries"] == ["q1"]
        assert result["citations"] == []


# ---------- parameter validation ----------


class TestParameterValidation:
    def test_top_k_too_low_returns_error_message(self):
        with patch.object(server, "perform_searches") as mock_search, \
             patch.object(server, "_chat_with_inclusions") as mock_chat:
            result = server._answer_sync("q", n_queries=3, top_k=4)
        mock_search.assert_not_called()
        mock_chat.assert_not_called()
        assert "top_k=4" in result["answer"]
        assert "5" in result["answer"] and "15" in result["answer"]
        assert result["queries"] == []
        assert result["citations"] == []

    def test_top_k_too_high_returns_error_message(self):
        with patch.object(server, "perform_searches") as mock_search:
            result = server._answer_sync("q", n_queries=3, top_k=16)
        mock_search.assert_not_called()
        assert "top_k=16" in result["answer"]

    def test_n_queries_too_low_returns_error_message(self):
        with patch.object(server, "perform_searches") as mock_search:
            result = server._answer_sync("q", n_queries=0, top_k=10)
        mock_search.assert_not_called()
        assert "n_queries=0" in result["answer"]
        assert "1" in result["answer"] and "6" in result["answer"]

    def test_n_queries_too_high_returns_error_message(self):
        with patch.object(server, "perform_searches") as mock_search:
            result = server._answer_sync("q", n_queries=7, top_k=10)
        mock_search.assert_not_called()
        assert "n_queries=7" in result["answer"]

    def test_boundary_values_are_accepted(self):
        bundle = {"question": "q", "queries": ["x"], "results": [], "unique_hits": []}
        with patch.object(server, "perform_searches", return_value=bundle) as mock_search:
            for n_queries, top_k in [(1, 5), (6, 15)]:
                server._answer_sync("q", n_queries=n_queries, top_k=top_k)
        assert mock_search.call_count == 2

    def test_validate_params_returns_none_for_valid(self):
        assert server._validate_params(n_queries=3, top_k=10) is None
        assert server._validate_params(n_queries=1, top_k=5) is None
        assert server._validate_params(n_queries=6, top_k=15) is None

    def test_validate_params_returns_message_for_invalid(self):
        assert server._validate_params(n_queries=3, top_k=4) is not None
        assert server._validate_params(n_queries=3, top_k=16) is not None
        assert server._validate_params(n_queries=0, top_k=10) is not None
        assert server._validate_params(n_queries=7, top_k=10) is not None


# ---------- configuration errors ----------


class TestConfigErrors:
    def test_load_env_missing_file(self, tmp_path):
        missing = tmp_path / "nope.env"
        with pytest.raises(SystemExit, match="Env file not found"):
            search._load_env(env_file=missing)

    def test_build_client_missing_token(self, monkeypatch):
        monkeypatch.delenv("GLEAN_SEARCH_TOKEN", raising=False)
        monkeypatch.delenv("GLEAN_CLIENT_TOKEN", raising=False)
        monkeypatch.setenv("GLEAN_INSTANCE_NAME", "acme")
        with pytest.raises(SystemExit, match="GLEAN_SEARCH_TOKEN"):
            search._build_client()

    def test_build_client_missing_instance_and_url(self, monkeypatch):
        monkeypatch.setenv("GLEAN_SEARCH_TOKEN", "tok")
        monkeypatch.delenv("GLEAN_INSTANCE_NAME", raising=False)
        monkeypatch.delenv("GLEAN_SERVER_URL", raising=False)
        with pytest.raises(SystemExit, match="GLEAN_INSTANCE_NAME or GLEAN_SERVER_URL"):
            search._build_client()

    def test_search_build_chat_client_missing_token(self, monkeypatch):
        monkeypatch.delenv("GLEAN_CLIENT_TOKEN", raising=False)
        monkeypatch.setenv("GLEAN_INSTANCE_NAME", "acme")
        with pytest.raises(SystemExit, match="GLEAN_CLIENT_TOKEN"):
            search._build_chat_client()

    def test_search_build_chat_client_missing_instance_and_url(self, monkeypatch):
        monkeypatch.setenv("GLEAN_CLIENT_TOKEN", "tok")
        monkeypatch.delenv("GLEAN_INSTANCE_NAME", raising=False)
        monkeypatch.delenv("GLEAN_SERVER_URL", raising=False)
        with pytest.raises(SystemExit, match="GLEAN_INSTANCE_NAME or GLEAN_SERVER_URL"):
            search._build_chat_client()

    def test_search_act_as_headers_missing(self, monkeypatch):
        monkeypatch.delenv("GLEAN_ACT_AS", raising=False)
        with pytest.raises(SystemExit, match="GLEAN_ACT_AS"):
            search._act_as_headers()

    def test_search_act_as_headers_strips_whitespace(self, monkeypatch):
        monkeypatch.setenv("GLEAN_ACT_AS", "  user@example.com  ")
        assert search._act_as_headers() == {"X-Glean-ActAs": "user@example.com"}

    def test_build_chat_client_missing_token(self, monkeypatch):
        monkeypatch.delenv("GLEAN_CLIENT_TOKEN", raising=False)
        monkeypatch.setenv("GLEAN_INSTANCE_NAME", "acme")
        with pytest.raises(SystemExit, match="GLEAN_CLIENT_TOKEN"):
            server._build_chat_client()

    def test_build_chat_client_missing_instance_and_url(self, monkeypatch):
        monkeypatch.setenv("GLEAN_CLIENT_TOKEN", "tok")
        monkeypatch.delenv("GLEAN_INSTANCE_NAME", raising=False)
        monkeypatch.delenv("GLEAN_SERVER_URL", raising=False)
        with pytest.raises(SystemExit, match="GLEAN_INSTANCE_NAME or GLEAN_SERVER_URL"):
            server._build_chat_client()

    def test_act_as_headers_missing(self, monkeypatch):
        monkeypatch.delenv("GLEAN_ACT_AS", raising=False)
        with pytest.raises(SystemExit, match="GLEAN_ACT_AS"):
            server._act_as_headers()

    def test_act_as_headers_strips_whitespace(self, monkeypatch):
        monkeypatch.setenv("GLEAN_ACT_AS", "  user@example.com  ")
        assert server._act_as_headers() == {"X-Glean-ActAs": "user@example.com"}


# ---------- search helpers ----------


class TestParseQueryList:
    def test_parses_json_array(self):
        out = search._parse_query_list('["alpha", "beta", "gamma"]', n=5)
        assert out == ["alpha", "beta", "gamma"]

    def test_parses_json_array_with_surrounding_prose(self):
        text = 'Sure! Here are the queries:\n["a", "b"]\nHope that helps.'
        assert search._parse_query_list(text, n=5) == ["a", "b"]

    def test_truncates_to_n(self):
        out = search._parse_query_list('["a", "b", "c", "d"]', n=2)
        assert out == ["a", "b"]

    def test_falls_back_to_bullet_lines(self):
        text = "- alpha query\n* beta query\n1. gamma query"
        assert search._parse_query_list(text, n=5) == [
            "alpha query",
            "beta query",
            "gamma query",
        ]

    def test_drops_empty_lines_in_fallback(self):
        text = "\n\n- one\n\n- two\n"
        assert search._parse_query_list(text, n=5) == ["one", "two"]

    def test_invalid_json_falls_back_to_line_parsing(self):
        text = "[not valid json\nraw line one\nraw line two"
        out = search._parse_query_list(text, n=5)
        assert "raw line one" in out
        assert "raw line two" in out

    def test_empty_text_returns_empty(self):
        assert search._parse_query_list("", n=5) == []


class TestRRFFuse:
    def test_empty_input(self):
        assert search._rrf_fuse([], top_k=5) == []

    def test_single_list_ranks_preserved(self):
        hits = [
            {"doc_id": "a", "rank": "1", "title": "A", "url": ""},
            {"doc_id": "b", "rank": "2", "title": "B", "url": ""},
        ]
        fused = search._rrf_fuse([hits], top_k=5)
        assert [h["doc_id"] for h in fused] == ["a", "b"]
        assert [h["rank"] for h in fused] == ["1", "2"]

    def test_higher_rank_across_queries_wins(self):
        hits_q1 = [
            {"doc_id": "a", "rank": "3", "title": "A", "url": ""},
            {"doc_id": "b", "rank": "1", "title": "B", "url": ""},
        ]
        hits_q2 = [
            {"doc_id": "a", "rank": "1", "title": "A", "url": ""},
            {"doc_id": "c", "rank": "2", "title": "C", "url": ""},
        ]
        fused = search._rrf_fuse([hits_q1, hits_q2], top_k=5)
        # `a` appears in both with strong ranks, should win.
        assert fused[0]["doc_id"] == "a"
        assert "rrf_score" in fused[0]

    def test_top_k_limits_output(self):
        hits = [
            {"doc_id": f"d{i}", "rank": str(i), "title": "", "url": ""}
            for i in range(1, 6)
        ]
        assert len(search._rrf_fuse([hits], top_k=2)) == 2

    def test_hits_with_no_identifier_are_dropped(self):
        hits = [{"doc_id": "", "url": "", "title": "", "rank": "1"}]
        assert search._rrf_fuse([hits], top_k=5) == []

    def test_falls_back_to_url_then_title_as_key(self):
        hits = [
            {"doc_id": "", "url": "https://x", "title": "X", "rank": "1"},
            {"doc_id": "", "url": "", "title": "Y", "rank": "2"},
        ]
        fused = search._rrf_fuse([hits], top_k=5)
        assert {h.get("url") or h.get("title") for h in fused} == {"https://x", "Y"}


class TestObjectTypeFilter:
    def test_none_returns_none(self):
        assert search._build_object_type_filter(None) is None
        assert search._build_object_type_filter("") is None

    def test_builds_single_facet_filter(self):
        f = search._build_object_type_filter("arxivpaper")
        assert isinstance(f, list) and len(f) == 1
        assert f[0].field_name == "type"
        assert f[0].values[0].value == "arxivpaper"
        assert f[0].values[0].relation_type == models.RelationType.EQUALS


# ---------- generate_search_queries fallback ----------


class TestGenerateSearchQueriesFallback:
    def test_falls_back_to_question_when_llm_returns_nothing(self, monkeypatch):
        monkeypatch.setattr(search, "_load_env", lambda: None)

        class _FakeClient:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            class _Inner:
                class _Chat:
                    @staticmethod
                    def create(**kwargs):
                        return SimpleNamespace(messages=[])
                chat = _Chat()
            client = _Inner()

        monkeypatch.setattr(search, "_build_chat_client", lambda *a, **kw: _FakeClient())
        monkeypatch.setattr(search, "_act_as_headers", lambda: {"X-Glean-ActAs": "user@example.com"})
        out = search.generate_search_queries("  my question  ", n=3)
        assert out == ["my question"]
