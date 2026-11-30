import pytest


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    """mmdc starts a browser (seconds to half a minute); unit tests check the Mermaid text instead."""
    from spec2md import render
    monkeypatch.setattr(render, "mmdc_path", lambda: None)
