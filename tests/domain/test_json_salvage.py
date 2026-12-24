from studio.domain.text.json_salvage import extract_json, salvage_truncated_json


def test_extract_plain_and_fenced():
    assert extract_json('前言 {"a": 1} 后记') == {"a": 1}
    assert extract_json('```json\n{"shots": [{"id": "SH01"}]}\n```') == {"shots": [{"id": "SH01"}]}
    assert extract_json('```\n{"a": [1, 2]}\n```') == {"a": [1, 2]}


def test_extract_no_json_raises():
    try:
        extract_json("没有对象")
    except ValueError as exc:
        assert "JSON" in str(exc)
    else:
        raise AssertionError("应当抛出 ValueError")


def test_salvage_truncated_shots():
    text = '{"title": "x", "shots": [{"id": "SH01", "prompt": "含 } 括号"}, {"id": "SH02", "prompt": "截断'
    fixed = salvage_truncated_json(text)
    assert fixed["title"] == "x"
    assert [s["id"] for s in fixed["shots"]] == ["SH01"]
    assert fixed["shots"][0]["prompt"] == "含 } 括号"


def test_extract_uses_salvage_on_truncated():
    text = '{"title": "t", "shots": [{"id": "SH01"}, {"id": "SH02"'
    got = extract_json(text)
    assert got["shots"] == [{"id": "SH01"}]


def test_salvage_without_shots_returns_none():
    assert salvage_truncated_json('{"title": "x", "shots": []') is None
    assert salvage_truncated_json("not json") is None