"""Driver setup and usage conversion shared by interactive sessions and isolated probes."""

from lib.agent.pricing import UpstreamApiBinding, build_anthropic_env
from lib.billing.metering import Usage, token_usage
from lib.config.env_keys import ANTHROPIC_ENV_KEYS, OTHER_PROVIDER_ENV_KEYS, PROVIDER_SECRET_KEYS
from lib.db.repositories.usage_repo import AgentModelCall
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.drivers.acp import AcpEngineDriver
from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
from server.agent_runtime.drivers.codex import CodexDriver
from server.agent_runtime.drivers.pi import PiDriver
from server.agent_runtime.usage_extraction import ModelTurnUsage


def agent_model_call(usage: ModelTurnUsage) -> AgentModelCall:
    total = usage.total
    return AgentModelCall(
        model=usage.model,
        requests=tuple(
            Usage(
                quantities=token_usage(
                    input_tokens=request.total_input,
                    output_tokens=request.output,
                    cache_read_tokens=request.cache_read,
                    cache_write_5m_tokens=request.cache_write_5m,
                    cache_write_1h_tokens=request.cache_write_1h,
                )
            )
            for request in usage.requests
        ),
        input_tokens=total.total_input,
        output_tokens=total.output,
        cache_read_tokens=total.cache_read,
        cache_write_5m_tokens=total.cache_write_5m,
        cache_write_1h_tokens=total.cache_write_1h,
    )


def default_driver_registry() -> DriverRegistry:
    registry = DriverRegistry()
    registry.register(ClaudeCodeDriver())
    registry.register(CodexDriver())
    registry.register(PiDriver())
    registry.register(AcpEngineDriver())
    return registry


def isolated_env_overrides(api_binding: UpstreamApiBinding | None, model: str | None) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in OTHER_PROVIDER_ENV_KEYS:
        env[key] = ""
    for key in PROVIDER_SECRET_KEYS:
        env[key] = ""
    for key in ANTHROPIC_ENV_KEYS:
        env[key] = ""
    env["ARCREEL_UPSTREAM_API_KEY"] = ""
    env["ARCREEL_UPSTREAM_BASE_URL"] = ""

    if api_binding is not None:
        if api_binding.wire_protocol == "anthropic":
            env.update(build_anthropic_env(api_binding, model))
        else:
            api_key = api_binding.api_key.strip()
            if api_key:
                env["ARCREEL_UPSTREAM_API_KEY"] = api_key
            if api_binding.base_url.strip():
                env["ARCREEL_UPSTREAM_BASE_URL"] = api_binding.base_url.strip()

    env["ARCREEL_API_TOKEN"] = ""
    return env
