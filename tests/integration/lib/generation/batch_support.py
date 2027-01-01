from lib.generation.generation_batch import GenerationBatchRequestedItem, GenerationBatchRequestSnapshot
from lib.generation.generation_result import GenerationSelectionMode


def explicit_snapshot(*unit_ids: str) -> GenerationBatchRequestSnapshot:
    return GenerationBatchRequestSnapshot(
        selection=GenerationSelectionMode.EXPLICIT,
        requested=[GenerationBatchRequestedItem(unit_id=unit_id) for unit_id in unit_ids],
    )
