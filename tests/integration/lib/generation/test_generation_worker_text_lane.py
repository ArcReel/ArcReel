from lib.generation.generation_queue import GenerationQueue


async def test_upgrade_retires_queued_legacy_text_before_claim(file_db_factory, monkeypatch):
    from lib.db.repositories.task_repo import TaskRepository
    from lib.generation.task_failure import parse_failure
    from tests.fakes import bind_session_factory

    bind_session_factory(monkeypatch, file_db_factory)
    queue = GenerationQueue(session_factory=file_db_factory)
    # 旧类型已从入队契约移除，直接预置升级前数据库里的排队记录。
    async with file_db_factory() as session:
        repository = TaskRepository(session)
        legacy = [
            await repository.enqueue(
                project_name="book", resource_id=str(index), task_type=kind, media_type="text", payload=payload
            )
            for index, (kind, payload) in enumerate(
                [
                    ("text_drama_script_plan", {}),
                    ("text_narration_script_plan", {}),
                    ("text_reference_script_plan", {}),
                    ("text_episode_script", {"episode": 1}),
                    ("text_episode_plan", {}),
                    ("text_script_writing", {}),
                    ("text_episode_plan", {"replan": "candidate"}),
                    ("text_episode_plan", {"gap": {"source_file": "source/book.txt", "end": 42}}),
                ]
            )
        ]
    await queue.retire_queued_text_tasks()
    for task in legacy:
        receipt = await queue.get_task(task["task_id"])
        assert receipt
        assert receipt["status"] == "failed"
        assert receipt["finished_at"]
        assert receipt["started_at"] is None
        assert parse_failure(receipt["error_message"]) == ("legacy_text_task_retired", {})
