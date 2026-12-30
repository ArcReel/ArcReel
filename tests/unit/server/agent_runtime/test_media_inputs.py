import asyncio
from unittest.mock import AsyncMock

import pytest

from server.agent_runtime.driver import EngineSessionSpec
from server.agent_runtime.drivers.acp import _content_to_acp_blocks, negotiate_acp_capabilities
from server.agent_runtime.drivers.claude_code import ClaudeCodeSessionHandle
from server.agent_runtime.drivers.pi import _split_content_for_pi
from server.agent_runtime.turn_schema import normalize_block


@pytest.mark.parametrize(("kind", "mime"), [("audio", "audio/wav"), ("video", "video/mp4")])
async def test_media_wire_formats(tmp_path, kind, mime):
    path = tmp_path / ".arcreel/attachments" / ("a" * 32) / ("media." + mime.split("/")[1])
    path.parent.mkdir(parents=True)
    path.write_bytes(b"clip")
    relative = path.relative_to(tmp_path).as_posix()
    block = {
        "type": kind,
        "name": path.name,
        "media_type": mime,
        "size_bytes": 4,
        "attachment_id": "a" * 32,
        "relative_path": relative,
        "url": "/preview",
    }
    assert normalize_block({**block, "data": "large", "source": {"data": "large"}}) == block
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
    content = [image, block]
    text, images = _split_content_for_pi(content)
    assert images == [{"type": "image", "data": "AAAA", "mimeType": "image/png"}]
    assert relative in text
    assert mime in text
    assert '"size_bytes": 4' in text
    spec = EngineSessionSpec(
        session_id="one", project_name="demo", project_cwd=tmp_path, data_root=tmp_path, user_id="default", model="test"
    )
    handle = ClaudeCodeSessionHandle(spec=spec, cli_path=None, limits_cache={})
    write = AsyncMock()
    handle._write_json_line = write
    await handle.send_message(content, message_uuid="one")
    assert write.call_args.args[0]["message"]["content"] == [image, {"type": "text", "text": text}]
    link, notice = await asyncio.to_thread(_content_to_acp_blocks, [block], project_cwd=tmp_path)
    assert link["type"] == "resource_link"
    assert link["uri"] == path.as_uri()
    assert notice["text"] == text
    _, features = negotiate_acp_capabilities({"agentCapabilities": {"promptCapabilities": {"audio": True}}})

    async def acp():
        return await asyncio.to_thread(
            _content_to_acp_blocks, [block], project_cwd=tmp_path, supports_audio=features.supports_audio
        )

    if kind == "audio":
        assert await acp() == [{"type": "audio", "data": "Y2xpcA==", "mimeType": "audio/wav"}]
        path.write_bytes(b"x" * (1024 * 1024 + 1))
    assert (await acp())[0]["type"] == "resource_link"
