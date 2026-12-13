import pytest
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from app.ai.checkpointing import CheckpointUnreadable, _Text, checkpoint_serializer

KEY = b"k" * 32


def test_values_round_trip_and_are_not_readable_at_rest():
    serde = checkpoint_serializer(KEY)
    state = {"evidence": [{"text": "checkout returns 500 since the deploy"}], "report": {"summary": "a bad migration"}}
    typ, blob = serde.dumps_typed(state)
    assert typ.endswith("+aesgcm")
    assert b"checkout" not in blob and b"migration" not in blob
    assert serde.loads_typed((typ, blob)) == state


def test_wrapped_text_is_encrypted_and_reads_back_as_a_plain_string():
    serde = checkpoint_serializer(KEY)
    typ, blob = serde.dumps_typed(_Text("why does checkout fail?"))
    assert b"checkout" not in blob
    assert serde.loads_typed((typ, blob)) == "why does checkout fail?"


def test_the_same_value_encrypts_differently_each_time():
    serde = checkpoint_serializer(KEY)
    assert serde.dumps_typed("same")[1] != serde.dumps_typed("same")[1]  # fresh nonce


def test_a_different_key_is_refused_cleanly():
    typ, blob = checkpoint_serializer(KEY).dumps_typed({"a": 1})
    with pytest.raises(CheckpointUnreadable):
        checkpoint_serializer(b"x" * 32).loads_typed((typ, blob))


def test_checkpoints_saved_before_encryption_still_load():
    old = JsonPlusSerializer().dumps_typed({"question": "q", "evidence": []})
    assert checkpoint_serializer(KEY).loads_typed(old) == {"question": "q", "evidence": []}
