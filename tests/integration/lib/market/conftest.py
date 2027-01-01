from collections.abc import AsyncGenerator

import httpx2
import pytest


@pytest.fixture
async def http_client() -> AsyncGenerator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient() as client:
        yield client
