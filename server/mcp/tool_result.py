"""MCP content blocks shared by the remote and session hosts."""

from typing import Any

from mcp import types

from server.agent_toolset.declaration import AgentToolDeclaration
from server.agent_toolset.envelope import ToolEnvelope, encode_outcome
from server.services.runtime import ToolOutcome


def mcp_result(declaration: AgentToolDeclaration, outcome: ToolOutcome[Any]) -> types.CallToolResult:
    return mcp_call_result(encode_outcome(declaration, outcome))


def mcp_call_result(envelope: ToolEnvelope) -> types.CallToolResult:
    return types.CallToolResult(
        content=[
            *(types.TextContent(type="text", text=text) for text in envelope.texts),
            *(
                types.ImageContent(type="image", data=image.base64_data, mime_type=image.mime_type)
                for image in envelope.images
            ),
            *(
                types.AudioContent(type="audio", data=clip.base64_data, mime_type=clip.mime_type)
                for clip in envelope.audio
            ),
        ],
        structured_content=envelope.structured,
        is_error=envelope.is_error,
    )
