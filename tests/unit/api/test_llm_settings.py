import pytest

from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.errors import ProviderError, ValidationFailed
from docthread.providers import llm_settings

KEY = "test-key-" + "abcdef123456"


class Stub:
    name = "stub-model"
    fail = False

    def complete(self, messages, **kw):
        if self.fail:
            raise ProviderError("m: HTTP 400", details={"body": f"unknown model, key {KEY}"})
        return None


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_settings, "make_llm", lambda *a: Stub())
    return DocThread(Settings(env="test", mode="live", llm_provider="fake", database_url=f"sqlite:///{tmp_path}/d.db"))


def test_saved_key_is_encrypted_switches_the_model_and_can_be_removed(c):
    assert c.llm.name == "fake"
    llm_settings.save(c, "gemini", KEY)
    c.llm.refresh()
    assert c.llm.name == "stub-model"
    stored = c.db.one("SELECT * FROM llm_config")
    assert KEY not in str(stored)
    st = llm_settings.status(c)
    assert (st["provider"], st["model"], st["key_hint"]) == ("gemini", "gemini-flash-latest", "…3456")
    assert KEY not in str(st)
    llm_settings.clear(c)
    c.llm.refresh()
    assert c.llm.name == "fake"


def test_rejected_key_is_not_stored_or_echoed(c, monkeypatch):
    monkeypatch.setattr(Stub, "fail", True)
    with pytest.raises(ValidationFailed) as err:
        llm_settings.save(c, "gemini", KEY)
    assert KEY not in str(err.value) and "unknown model" in str(err.value)
    assert llm_settings.status(c)["source"] == "environment"


def test_custom_provider_needs_https(c):
    with pytest.raises(ValidationFailed):
        llm_settings.save(c, "custom", KEY, "m", "http://10.0.0.1/v1")
