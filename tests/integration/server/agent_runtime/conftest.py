import pytest


@pytest.fixture(autouse=True)
def offline_titles(monkeypatch):
    """Keep fake credentials offline and count only the engine calls made by the conversation."""
    from server.services.auxiliary_text import AuxiliaryTextService

    async def generate(self, *args, **kwargs):
        return ""

    monkeypatch.setattr(AuxiliaryTextService, "generate", generate)
