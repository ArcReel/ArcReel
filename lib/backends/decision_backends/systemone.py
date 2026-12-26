from typing import Any

from arcreel_catalog_core import DecisionFacts

from .base import DecisionBackend, DecisionRequest, keyed_questions


class SystemOneBackend(DecisionBackend):
    default_provider = "dashscope"
    default_base_url = "https://dashscope.aliyuncs.com"
    path = "/compatible-mode/v1/systemone"
    default_facts = DecisionFacts(
        image_input=True,
        score_confidence=True,
        max_questions_per_request=16,
        max_images_per_request=16,
        max_images_per_question=4,
    )

    async def destination(self) -> tuple[str, dict[str, str]]:
        url, headers = await super().destination()
        if self.base_url.endswith("/v1"):
            url = self.base_url + "/systemone"
        elif self.provider_id == "agnes":
            url = self.base_url + "/v1/systemone"
        return url, headers

    def payload(self, request: DecisionRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "state": request.shared_text,
            "questions": keyed_questions(request, assets=True),
        }
        if request.media_slots:
            body["assets"] = {s.slot_id: {"type": s.kind, "data_base64": s.encoded()} for s in request.media_slots}
        return body
