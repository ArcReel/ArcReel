from typing import Any

from arcreel_catalog_core import DecisionFacts
from lib.config.url_utils import OFFICIAL_OPENAI_BASE_URL, ensure_openai_base_url

from .base import BinaryQuestion, ChoiceQuestion, DecisionBackend, DecisionRequest, ScoreQuestion


class OpenAIDecisionBackend(DecisionBackend):
    default_provider = "openai"
    default_base_url = OFFICIAL_OPENAI_BASE_URL
    path = "/decisions"
    default_facts = DecisionFacts(
        image_input=True,
        score_confidence=True,
        max_questions_per_request=400,
        resolutions=("low", "high", "auto", "original"),
    )

    async def destination(self) -> tuple[str, dict[str, str]]:
        _, headers = await super().destination()
        return f"{ensure_openai_base_url(self.base_url)}{self.path}", headers

    def payload(self, request: DecisionRequest) -> dict[str, Any]:
        images = {}
        for slot in request.media_slots:
            if slot.kind != "image":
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
