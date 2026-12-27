from io import BytesIO
from math import log2

import pytest

from docwatcher.documents.validation import inspect_file
from docwatcher.ingestion.text import extract
from tests.support.retrieval_quality import QUERIES, Scores, corpus, score_at_five


def test_retrieval_corpus_has_valid_documents_and_page_labels() -> None:
    docs = corpus()
    assert len(docs) == 24
    pages = {}
    for filename, data in docs.items():
        inspect_file(filename, BytesIO(data))
        for page in extract(filename, data):
            pages[filename, page.number] = page.text
    for sources in QUERIES.values():
        assert sources and sources <= pages.keys()
    assert "OPS-402" in pages["ops.pdf", 2]
    assert sum(name.endswith(".pdf") for name, _ in pages) == 6


def test_retrieval_scores_use_rank_cutoff_and_distinct_sources() -> None:
    assert score_at_five(["a", "b"], {"a", "b"}) == Scores(1, 0.4, 1, 1)
    assert score_at_five(["x"] * 5 + ["a"], {"a"}) == Scores(0, 0, 0, 0)
    scores = score_at_five(["x", "a", "a", "b"], {"a", "b"})
    assert scores.recall == 1 and scores.precision == 0.4 and scores.reciprocal_rank == 0.5
    assert scores.ndcg == pytest.approx((1 / log2(3) + 1 / log2(5)) / (1 + 1 / log2(3)))
    with pytest.raises(ValueError):
        score_at_five([], set())
