import os

import pytest

os.environ.setdefault("ENGINE_NO_BG_INDEX", "1")   # no background indexing threads outliving a test


@pytest.fixture(autouse=True)
def fake_embedder():
    """Tests never load the real 1 GB embedding model."""
    from lengine import embed
    from tests.fake_llm import FakeEmbedder
    embed.set_embedder(FakeEmbedder())
    yield
    embed.set_embedder(None)
