from typing import Any, ClassVar

from lib.backends.providers import OPENAI_DECISION_FACTS
from lib.config.url_utils import OFFICIAL_OPENAI_BASE_URL, ensure_openai_base_url

from .base import BinaryQuestion, ChoiceQuestion, DecisionBackend, DecisionRequest, ScoreQuestion


class OpenAIDecisionBackend(DecisionBackend):
    default_provider = "openai"
    path = "/decisions"
    default_facts = OPENAI_DECISION_FACTS
    supported_inputs: ClassVar[frozenset[str]] = frozenset({"image"})

    async def destination(self) -> tuple[str, dict[str, str]]:
        url = (ensure_openai_base_url(self.base_url) or OFFICIAL_OPENAI_BASE_URL) + self.path
        return url, {"Authorization": f"Bearer {self._api_key}"}

    def payload(self, request: DecisionRequest) -> dict[str, Any]:
        images = {}
        for slot in request.media_slots:
            if slot.kind not in self.supported_inputs:
                raise ValueError("OpenAI Decisions requires image inputs")
            image = {"type": "input_image", "image_url": f"data:{slot.mime_type};base64,{slot.encoded()}"}
            if request.resolution:
                image["detail"] = request.resolution
            images[slot.slot_id] = image
        questions = []
        for key, q in request.questions.items():
            item: dict[str, Any] = {
                "name": key,
                "type": "predicate" if isinstance(q, BinaryQuestion) else q.kind,
                "instructions": q.instructions,
            }
            if q.media_ids:
                item["instructions"] = [
                    {"type": "input_text", "text": q.instructions},
                    *(images[ref] for ref in q.media_ids),
                ]
            if isinstance(q, ChoiceQuestion):
                item["choices"] = [{"value": name, "description": desc} for name, desc in q.choices.items()]
            elif isinstance(q, ScoreQuestion):
                item["levels"] = [{"label": label} for label in q.levels]
            questions.append(item)
        return {"model": self.model, "input": request.shared_text, "questions": questions}
