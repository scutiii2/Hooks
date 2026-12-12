from core.py.hook_io import skip_reason
from core.py.privacy import is_private


def test_short_real_prompts_are_routed():
    assert skip_reason("Write a poem") is None
    assert skip_reason("Fix the bug") is None


def test_context_replies_are_skipped():
    assert skip_reason("yes")
    assert skip_reason("ok do it")
    assert skip_reason("")


def test_identifier_is_not_a_key():
    assert not is_private("rename CamelCaseIdentifierHere12 please")


def test_key_shaped_blob_is_private():
    assert is_private("use aB3dE9fG7hJ2kL5mN8pQ1rS4tU6vW0xY")


def test_concurrent_increments_are_not_lost(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from core.py.json_store import JsonStore

    class Counter(JsonStore):
        path = str(tmp_path / "c.json")
        defaults = {"n": 0}

    c = Counter()
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: c.increment("n"), range(100)))
    assert c.read()["n"] == 100


def test_skip_reason_names_the_cause_and_long_prompts_obey_the_limit():
    from core.py.hook_io import skip_reason
    assert skip_reason("") == "empty" and skip_reason("ok do it") == "short reply"
    long = "please review this " * 30
    assert skip_reason(long, "", 400) == "long" and skip_reason(long) is None and skip_reason("fix the bug", "", 400) is None
