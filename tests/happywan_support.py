import json
from pathlib import Path

from arcreel_catalog_core import CatalogEntry, parse_catalog
from arcreel_market_core.video_backend_contract import VideoCapabilityError
from lib.generation.generation_result import GenerationAction, problem_from_task_failure
from lib.generation.task_failure import render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import _ as translate_key
from lib.i18n.display_names import DisplayNames

BASE = "https://ws-test.cn-beijing.maas.aliyuncs.com/api/v1"
VIDEO = "https://cdn.example.invalid/happywan.mp4"
FIXTURES = Path(__file__).resolve().parent / "fixtures/provider_contracts"
CATALOG_PATH = FIXTURES / "dashscope-happywan.catalog.json"


def catalog_entry(name: str = "happywan") -> CatalogEntry:
    data = parse_catalog(json.loads(CATALOG_PATH.read_text()))
    return next(entry for entry in data.entries if entry.name == name)


def assert_structured_failure_renders(
    error: VideoCapabilityError, code: str, expected_action: GenerationAction
) -> None:
    encoded = encode_task_failure_message(error)
    assert encoded.startswith(f"[{code}]")
    problem = problem_from_task_failure(encoded)
    assert problem.code == code
    assert problem.action == expected_action
    for locale in ("zh", "en", "ru", "vi"):
        rendered = render_failure(
            encoded,
            lambda key, loc=locale, **kw: translate_key(key, locale=loc, **kw),
            DisplayNames(providers={}, models={}, deleted_provider="deleted"),
        )
        assert rendered is not None
        assert code not in rendered
