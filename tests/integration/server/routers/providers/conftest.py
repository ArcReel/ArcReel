from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def provider_client(custom_providers_app) -> Generator[TestClient]:
    with TestClient(custom_providers_app) as client:
        yield client
