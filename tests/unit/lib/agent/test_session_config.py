"""Agent 选模时区分目录已知档位、明确无档位与未知能力。"""

from lib.agent.session_config import DEFAULT_AGENT_REASONING_EFFORTS, evaluate_agent_model_capability


def test_neon_offers_extra_high_reasoning():
    capability = evaluate_agent_model_capability(model="gemini-4-neon")

    assert capability.reasoning_efforts_known
    assert capability.allowed_reasoning_efforts == ("low", "medium", "high", "xhigh")


def test_model_without_reasoning_hides_effort_selector():
    capability = evaluate_agent_model_capability(model="gpt-4o")

    assert capability.reasoning_efforts_known
    assert capability.allowed_reasoning_efforts == ()
    assert capability.hide_reasoning_effort
    assert capability.default_effort is None


def test_unknown_model_keeps_default_reasoning_choices():
    capability = evaluate_agent_model_capability(model="custom-unknown-model")

    assert not capability.reasoning_efforts_known
    assert capability.allowed_reasoning_efforts == DEFAULT_AGENT_REASONING_EFFORTS
    assert capability.default_effort == "medium"
