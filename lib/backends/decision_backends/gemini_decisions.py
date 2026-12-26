import asyncio
from typing import Any

import httpx2

from arcreel_catalog_core import DecisionFacts
from lib.backends.gemini_shared import (
    OFFICIAL_GOOGLE_AISTUDIO_BASE_URL,
    load_vertex_credentials,
    resolve_google_vertex_base_url,
)
from lib.config.url_utils import strip_base_url_version

from .base import DecisionBackend, DecisionRequest, keyed_questions


class GeminiDecisionBackend(DecisionBackend):
    default_provider = "gemini-aistudio"
    default_base_url = OFFICIAL_GOOGLE_AISTUDIO_BASE_URL
    path = "/v1beta/decisions"
    default_facts = DecisionFacts(
        image_input=True,
        video_input=True,
        audio_input=True,
        document_input=True,
        score_confidence=True,
        max_questions_per_request=1000,
        resolutions=("low", "medium", "high", "ultra_high"),
    )

    async def destination(self) -> tuple[str, dict[str, str]]:
        return strip_base_url_version(self.base_url) + self.path, {"x-goog-api-key": self._api_key}

    def payload(self, request: DecisionRequest) -> dict[str, Any]:
        parts = [{"type": "text", "text": request.shared_text}] if request.shared_text else []
        for slot in request.media_slots:
            parts.append({"type": "text", "text": slot.slot_id})
            media = {"type": slot.kind, "mime_type": slot.mime_type, "data": slot.encoded()}
            if request.resolution and slot.kind != "audio":
                media["resolution"] = request.resolution
            parts.append(media)
        return {"model": self.model, "input": parts, "questions": keyed_questions(request, assets=False)}

    def blocked_reason(self, response: httpx2.Response) -> str | None:
        if response.status_code == 400:
            try:
                code = response.json()["error"]["code"]
            except ValueError, KeyError, TypeError:
                return None
            if isinstance(code, str) and code.lower() in {
                "safety",
                "prohibited_content",
                "blocklist",
                "image_safety",
                "content_blocked",
            }:
                return code.lower()
        return None


class VertexDecisionBackend(GeminiDecisionBackend):
    default_provider = "gemini-vertex"
    default_base_url = resolve_google_vertex_base_url()

    def __init__(
        self,
        *,
        model: str,
        credentials_path: str | None = None,
        base_url: str | None = None,
        facts: DecisionFacts | None = None,
    ):
        super().__init__(model=model, api_key="", base_url=base_url, facts=facts)
        self.credentials_path = credentials_path

    async def destination(self) -> tuple[str, dict[str, str]]:
        from google.auth.transport.requests import Request

        project, credentials = await asyncio.to_thread(load_vertex_credentials, self.credentials_path)
        await asyncio.to_thread(credentials.refresh, Request())
        url = f"{self.base_url}/v1beta1/projects/{project}/locations/global/decisions"
        return url, {"Authorization": f"Bearer {credentials.token}"}

    def blocked_reason(self, response: httpx2.Response) -> str | None:
        if response.status_code == 200:
            body = response.json()
            if not body.get("answers"):
                feedback = body.get("prompt_feedback") or body.get("promptFeedback") or {}
                return str(feedback.get("block_reason") or feedback.get("blockReason") or "safety").lower()
        return None
