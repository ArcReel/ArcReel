import pytest

from lib.backends.connectivity import run_builtin_connectivity_check
from lib.backends.decision_backends.base import BinaryQuestion, ScoreQuestion, parse_answer
from lib.backends.kling_shared import extract_kling_model_path_draft_output
from lib.backends.providers import parse_provider_id
from tests.http_capture import capture_http


@pytest.mark.parametrize("value", ["3", "custom-+3", "custom-1_2", "custom- 3", "custom-٣"])
def test_provider_id_requires_prefix_and_ascii_digits(value):
    with pytest.raises(ValueError, match="custom provider ID"):
        parse_provider_id(value)


@pytest.mark.parametrize(
    ("question", "raw"),
    [
        (BinaryQuestion("ok?"), {"probability": True}),
        (ScoreQuestion("grade", ("yes", "no")), {"score": False}),
        (ScoreQuestion("grade", ("yes", "no")), {"score": 1, "confidence": True}),
        (ScoreQuestion("grade", ("yes", "no")), {"score": 1, "probabilities": {"yes": False}}),
    ],
)
def test_decision_numbers_reject_json_booleans(question, raw):
    with pytest.raises(ValueError, match="invalid"):
        parse_answer(question, raw)


def test_kling_draft_survives_out_of_range_expiry():
    output = {"type": "video", "id": "draft-42", "expires_at": 1700000000000000}
    draft = extract_kling_model_path_draft_output({"data": [{"outputs": [output]}]}, resolution="720p")
    assert draft
    assert draft.provider_draft_id == "draft-42"
    assert draft.expires_at is None
    assert draft.expires_at_source == "unknown"


@pytest.mark.parametrize(
    ("content_type", "body", "expected"),
    [
        ("text/html", "<html>login</html>", "invalid_endpoint"),
        ("application/json", "{", "invalid_endpoint"),
        ("application/json", '{"code":0,"data":{"code":1001}}', "auth_failed"),
        ("application/json", '{"code":0,"data":{"code":0}}', None),
    ],
)
async def test_kling_probe_validates_account_response(content_type, body, expected):
    with capture_http() as router:
        router.get(host="relay.test", path="/account/costs").respond(
            200, headers={"content-type": content_type}, text=body
        )
        result = await run_builtin_connectivity_check(
            "kling", {"api_key": "sk", "base_url": "https://relay.test"}, lambda key, **kwargs: key
        )
    assert result
    assert result.error_code == expected
    assert result.success == (expected is None)


async def test_kling_invalid_url_reports_endpoint_error():
    result = await run_builtin_connectivity_check(
        "kling", {"api_key": "sk", "base_url": "https://[bad"}, lambda key, **kwargs: key
    )
    assert result
    assert result.error_code == "invalid_endpoint"
