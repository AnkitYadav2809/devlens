from app.evals import retrieval


def test_rank_counts_distinct_documents():
    assert retrieval.first_rank("b", ["a", "a", "b", "c"]) == 2
    assert retrieval.first_rank("z", ["a", "b"]) is None


def test_recall_and_mrr():
    report = retrieval.summarize([1, 3, None, 7])
    assert report["questions"] == 4
    assert report["recall"] == {"@1": 0.25, "@3": 0.5, "@5": 0.5, "@10": 0.75}
    assert report["mrr"] == round((1 + 1 / 3 + 1 / 7) / 4, 3)
    assert retrieval.summarize([])["mrr"] is None
