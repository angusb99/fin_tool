"""AI category suggestions, with the Claude and OpenAI clients replaced by a fake."""
import json
import os
import re
from types import SimpleNamespace

import anthropic
import httpx
import openai
import pytest

from fin_tool import llm
from fin_tool.db import connect

from .test_web import loaded  # noqa: F401  (fixture)

KEY = "sk-ant-test-0123456789abcdefghij"


def _answer(text, pick):
    merchants = json.loads(text[text.index("Merchants:\n") + len("Merchants:\n"):text.rindex("\n\nReturn")])
    out = []
    for m in merchants:
        cat, conf = pick(m)
        out.append({"id": m["id"], "category": cat, "confidence": conf, "reason": "test reason"})
    return json.dumps({"suggestions": out})


class FakeClient:
    """Stands in for both SDK clients. Answers each merchant with `pick(merchant) -> (category, confidence)`."""

    def __init__(self, pick, stop_reason="end_turn", error=None, refusal=None, finish_reason="stop"):
        self.calls = []
        self.pick, self.stop_reason, self.error = pick, stop_reason, error
        self.refusal, self.finish_reason = refusal, finish_reason
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._anthropic))
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._openai))

    def _anthropic(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        text = _answer(kwargs["messages"][0]["content"], self.pick)
        return SimpleNamespace(stop_reason=self.stop_reason, content=[SimpleNamespace(type="text", text=text)])

    def _openai(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        text = None if self.refusal else _answer(kwargs["messages"][1]["content"], self.pick)
        msg = SimpleNamespace(content=text, refusal=self.refusal)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=self.finish_reason)])


@pytest.fixture
def fake(monkeypatch):
    def install(pick=lambda m: ("Groceries", "high"), **kw):
        client = FakeClient(pick, **kw)
        client.configs = []
        monkeypatch.setattr(llm, "_make_client", lambda cfg: client.configs.append(cfg) or client)
        return client

    return install


def claude(model="claude-opus-5-5"):
    return llm.LLMConfig(llm.ANTHROPIC, KEY, model)


def gpt(model="gpt-5-mini", base_url=None, key=KEY):
    return llm.LLMConfig(llm.OPENAI, key, model, base_url)


def _uncategorised_keys(app):
    with connect(app.config["DATABASE"]) as conn:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT merchant_key FROM transactions WHERE category_id IS NULL")]


# --- unit ------------------------------------------------------------------------------------

def test_build_request_sends_only_merchant_summary():
    m = [llm.Merchant("CIBI", "CIBI", "SQ *CIBI Collingwood", 3, -4500)]
    cats = [llm.Category(1, "Eating out", "expense"), llm.Category(2, "Salary", "income")]
    user, schema = llm.build_request(m, cats)
    assert '"merchant": "CIBI"' in user and '"typical_amount": "$15.00"' in user and "money out" in user
    enum = schema["properties"]["suggestions"]["items"]["properties"]["category"]["enum"]
    assert enum == ["Eating out", "Salary", llm.UNSURE]


def test_suggest_maps_names_and_drops_bad_items(fake):
    cats = [llm.Category(7, "Groceries", "expense")]
    merchants = [llm.Merchant("A", "A", "a", 1, -100), llm.Merchant("B", "B", "b", 1, -100)]
    client = fake(lambda m: ("Groceries", "high") if m["merchant"] == "A" else (llm.UNSURE, "low"))
    out = {s.merchant_key: s for s in llm.suggest(merchants, cats, claude())}
    assert out["A"].category_id == 7 and out["A"].confidence == "high"
    assert out["B"].category_id is None
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["fallbacks"] == "default"
    assert call["output_config"]["format"]["type"] == "json_schema"


def test_suggest_batches_and_skips_fallbacks_for_haiku(fake):
    cats = [llm.Category(1, "Groceries", "expense")]
    merchants = [llm.Merchant(f"M{i}", f"M{i}", "x", 1, -100) for i in range(llm.BATCH_SIZE + 5)]
    client = fake(lambda m: ("Groceries", "medium"))
    out = llm.suggest(merchants, cats, claude("claude-haiku-5-5"))
    assert len(client.calls) == 2 and len(out) == len(merchants)
    assert {s.merchant_key for s in out} == {m.key for m in merchants}
    assert "fallbacks" not in client.calls[0]


def test_openai_uses_strict_json_schema(fake):
    cats = [llm.Category(7, "Groceries", "expense")]
    client = fake()
    out = llm.suggest([llm.Merchant("A", "A", "a", 1, -100)], cats, gpt())
    assert out[0].category_id == 7
    call = client.calls[0]
    assert call["model"] == "gpt-5-mini"
    assert call["messages"][0] == {"role": "system", "content": llm.SYSTEM_PROMPT}
    fmt = call["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"]["properties"]["suggestions"]["items"]["properties"]["category"]["enum"] == [
        "Groceries", llm.UNSURE]


@pytest.mark.parametrize("kw, message", [({"refusal": "no"}, "declined"), ({"finish_reason": "length"}, "cut off")])
def test_openai_refusal_and_truncation(fake, kw, message):
    fake(**kw)
    with pytest.raises(llm.LLMError, match=message):
        llm.suggest([llm.Merchant("A", "A", "a", 1, -100)], [llm.Category(1, "Groceries", "expense")], gpt())


def test_refusal_and_auth_errors_become_friendly(fake):
    cats = [llm.Category(1, "Groceries", "expense")]
    m = [llm.Merchant("A", "A", "a", 1, -100)]
    fake(stop_reason="refusal")
    with pytest.raises(llm.LLMError, match="declined"):
        llm.suggest(m, cats, claude())
    req = httpx.Request("POST", "https://example.invalid/v1")
    fake(error=anthropic.AuthenticationError("bad key", response=httpx.Response(401, request=req), body=None))
    with pytest.raises(llm.LLMError, match="Claude.*rejected the API key"):
        llm.suggest(m, cats, claude())
    fake(error=openai.RateLimitError("slow down", response=httpx.Response(429, request=req), body=None))
    with pytest.raises(llm.LLMError, match="Rate limited by OpenAI"):
        llm.suggest(m, cats, gpt())
    fake(error=openai.APIConnectionError(request=req))
    with pytest.raises(llm.LLMError, match="base URL"):
        llm.suggest(m, cats, gpt(base_url="http://localhost:11434/v1"))


def test_real_clients_are_built_for_each_provider():
    assert type(llm._make_client(claude())).__name__ == "Anthropic"
    local = llm._make_client(gpt(base_url="http://localhost:11434/v1", key=None))
    assert type(local).__name__ == "OpenAI" and str(local.base_url).startswith("http://localhost:11434/v1")


def test_key_storage(tmp_path, monkeypatch):
    d = str(tmp_path)
    for p in llm.PROVIDERS.values():
        assert llm.active_key(d, p) == (None, None)
        monkeypatch.setenv(p.env_var, "sk-from-env-xxxxxxxxxxxxxxxx")
        assert llm.active_key(d, p)[1] == "env"
        llm.save_key(d, p, KEY)
        assert llm.active_key(d, p) == (KEY, "saved")
        assert os.stat(llm.key_path(d, p)).st_mode & 0o777 == 0o600
        llm.delete_key(d, p)
        assert llm.active_key(d, p)[1] == "env"
    assert llm.key_path(d, llm.ANTHROPIC).name == "anthropic_api_key"


def test_resolve(tmp_path):
    d = str(tmp_path)
    assert llm.resolve({}, d) is None
    assert llm.resolve({"llm_provider": "openai"}, d) is None
    local = llm.resolve({"llm_provider": "openai", "openai_base_url": "http://localhost:11434/v1",
                         "openai_model": "llama3.2"}, d)
    assert local.api_key is None and local.model == "llama3.2"
    llm.save_key(d, llm.ANTHROPIC, KEY)
    cfg = llm.resolve({"llm_model": "made-up"}, d)
    assert cfg.provider is llm.ANTHROPIC and cfg.model == llm.DEFAULT_MODEL


# --- web ----------------------------------------------------------------------------------------

def _key_file(app, provider):
    return llm.key_path(app.config["LLM_KEY_DIR"], provider)


def test_settings_save_key_never_echoes_it(loaded, app):
    r = loaded.post("/settings/ai", data={"anthropic_api_key": KEY, "llm_model": "claude-sonnet-5-5"})
    assert r.status_code == 302
    html = loaded.get("/settings").get_data(as_text=True)
    assert KEY not in html and llm.mask(KEY) in html
    assert 'value="claude-sonnet-5-5" selected' in html
    assert _key_file(app, llm.ANTHROPIC).read_text() == KEY
    loaded.post("/settings/ai/remove", data={"provider": "anthropic"})
    assert not _key_file(app, llm.ANTHROPIC).exists()


def test_settings_openai_fields(loaded, app):
    other = "sk-proj-abcdefghijklmnopqrstuvwxyz"
    loaded.post("/settings/ai", data={"llm_provider": "openai", "openai_api_key": other,
                                      "openai_model": "gpt-5.4-mini", "openai_base_url": ""})
    html = loaded.get("/settings").get_data(as_text=True)
    assert other not in html and 'value="openai" selected' in html and 'value="gpt-5.4-mini"' in html
    assert _key_file(app, llm.OPENAI).read_text() == other
    assert not _key_file(app, llm.ANTHROPIC).exists()


def test_settings_rejects_junk(loaded, app):
    loaded.post("/settings/ai", data={"anthropic_api_key": "not a key"})
    assert not _key_file(app, llm.ANTHROPIC).exists()
    loaded.post("/settings/ai", data={"openai_api_key": KEY, "openai_base_url": "ftp://nope"})
    assert not _key_file(app, llm.OPENAI).exists()


def test_review_shows_setup_link_then_button(loaded):
    html = loaded.get("/review").get_data(as_text=True)
    assert "Set up AI suggestions" in html and 'id="ai-suggest"' not in html
    loaded.post("/settings/ai", data={"anthropic_api_key": KEY})
    assert 'data-provider="Claude (Anthropic)"' in loaded.get("/review").get_data(as_text=True)
    loaded.post("/settings/ai", data={"llm_provider": "openai"})  # OpenAI chosen but no key yet
    assert 'id="ai-suggest"' not in loaded.get("/review").get_data(as_text=True)


def test_suggest_requires_key(loaded):
    r = loaded.post("/api/review/suggest", json={})
    assert r.status_code == 400 and "API key" in r.get_json()["error"]


@pytest.mark.parametrize("form", [
    {"anthropic_api_key": KEY},
    {"llm_provider": "openai", "openai_api_key": KEY, "openai_model": "gpt-5-mini"},
    {"llm_provider": "openai", "openai_base_url": "http://localhost:11434/v1", "openai_model": "llama3.2"},
])
def test_suggest_endpoint_returns_suggestions_and_saves_nothing(loaded, app, fake, form):
    loaded.post("/settings/ai", data=form)
    client = fake()
    keys = _uncategorised_keys(app)
    assert keys, "fixture should leave something uncategorised"
    r = loaded.post("/api/review/suggest", json={"merchant_keys": keys})
    data = r.get_json()
    assert r.status_code == 200 and data["ok"]
    assert {s["merchant_key"] for s in data["suggestions"]} == set(keys)
    assert all(s["category_name"] == "Groceries" for s in data["suggestions"])
    assert _uncategorised_keys(app) == keys  # nothing saved
    cfg = client.configs[0]
    assert cfg.provider.id == form.get("llm_provider", "anthropic")
    assert cfg.base_url == form.get("openai_base_url")
    sent = json.dumps(client.calls[0]["messages"])
    assert "Everyday" not in sent  # account name isn't sent
    assert not re.search(r"\d{4}-\d{2}-\d{2}", sent)  # nor dates


def test_suggest_endpoint_reports_api_errors(loaded, fake):
    loaded.post("/settings/ai", data={"anthropic_api_key": KEY})
    fake(stop_reason="refusal")
    r = loaded.post("/api/review/suggest", json={})
    assert r.status_code == 502 and "declined" in r.get_json()["error"]
