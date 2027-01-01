import pytest

from server.agent_runtime.usage_extraction import RequestTokens, TurnUsageMeter


@pytest.mark.parametrize("missing", [None, {}, {"model-b": {"inputTokens": 4}}])
def test_streamed_usage_is_counted_once_across_missing_cumulative_reports(missing: object) -> None:
    meter = TurnUsageMeter(resumed=False)
    meter.observe(
        {
            "type": "assistant",
            "model": "model-a",
            "message_id": "1",
            "usage": {"input_tokens": 10, "cache_creation": {"ephemeral_1h_input_tokens": 7}},
        }
    )
    assert meter.close_turn(missing)[0].total == RequestTokens(uncached_input=10, cache_write_1h=7)

    meter.observe({"type": "assistant", "model": "model-a", "message_id": "2", "usage": {"input_tokens": 5}})
    [second] = meter.close_turn({"model-a": {"inputTokens": 15, "cacheCreationInputTokens": 7, "outputTokens": 2}})
    assert second.requests == (RequestTokens(uncached_input=5), RequestTokens(output=2))
    [third] = meter.close_turn({"model-a": {"inputTokens": 18, "cacheCreationInputTokens": 7, "outputTokens": 2}})
    assert third.total == RequestTokens(uncached_input=3)


def test_missing_report_does_not_hide_reset_of_reported_counters() -> None:
    meter = TurnUsageMeter(resumed=False)
    meter.close_turn({"model-a": {"inputTokens": 100}})
    meter.observe({"type": "assistant", "model": "model-a", "message_id": "1", "usage": {"input_tokens": 10}})
    meter.close_turn(None)
    [after_reset] = meter.close_turn({"model-a": {"inputTokens": 5}})
    assert after_reset.total == RequestTokens(uncached_input=5)


def test_resumed_first_report_only_settles_models_it_contains() -> None:
    meter = TurnUsageMeter(resumed=True)
    meter.observe({"type": "assistant", "model": "model-a", "message_id": "1", "usage": {"input_tokens": 10}})
    [first] = meter.close_turn({"model-b": {"inputTokens": 200}})
    assert first.total == RequestTokens(uncached_input=10)
    [second] = meter.close_turn({"model-a": {"inputTokens": 15}, "model-b": {"inputTokens": 200}})
    assert second.total == RequestTokens(uncached_input=5)
