import json

import pytest

from mmem.eval.datasets import (
    DatasetError,
    load_falsification,
    load_temporal,
    load_transfer,
)
from mmem.ingest.corpus import iter_jsonl, parse_row


def test_demo_transfer_suite_is_valid():
    tasks = load_transfer()
    assert len(tasks) == 12
    assert all(t.expected_action for t in tasks)


def test_demo_temporal_suite_is_valid():
    assert len(load_temporal()) == 6


def test_falsification_distinguishes_real_from_false_alarm():
    """证伪集必须同时包含"真失效"与"其实仍有效"两类，否则测不出误杀。"""
    cases = load_falsification()
    assert any(c.truly_invalid for c in cases)
    assert any(not c.truly_invalid for c in cases)
    assert all(c.as_of for c in cases)


def test_missing_required_field_raises(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"task_id": "X", "query": "q"}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(DatasetError, match="expected"):
        load_transfer(bad)


def test_corpus_rows_parse_with_timezone():
    from mmem.eval.datasets import DATA_DIR

    rows = [parse_row(r) for r in iter_jsonl(DATA_DIR / "demo" / "corpus.jsonl")]
    assert len(rows) == 24
    assert rows[0].occurred_at.tzinfo is not None
