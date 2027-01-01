from lib.billing.metering import Usage, token_usage
from lib.db.repositories.usage_repo import AgentModelCall


def agent_call(model: str, *, input_tokens: int = 1_000_000, output_tokens: int = 0) -> AgentModelCall:
    """一个模型一轮一次请求、默认 100 万未缓存输入 token。"""
    return AgentModelCall(
        model=model,
        requests=(Usage(quantities=token_usage(input_tokens=input_tokens, output_tokens=output_tokens)),),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=0,
        cache_write_5m_tokens=0,
        cache_write_1h_tokens=0,
    )
