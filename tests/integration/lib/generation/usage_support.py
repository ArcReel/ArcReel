from lib.db.repositories.usage_repo import UsageRepository


async def only_record(session_factory) -> dict:
    async with session_factory() as session:
        repository = UsageRepository(session)
        page = await repository.list_records()
        assert page["total"] == 1
        record = await repository.get_record(page["items"][0]["id"])
    assert record is not None
    return record
