import pytest

@pytest.fixture
def accept_identity(monkeypatch):
    """Isolate routing-only tests whose downloaders return fake/nonexistent PDFs."""
    monkeypatch.setattr("paperman.downloaders.pipeline.verify_candidate", lambda *a: True)
