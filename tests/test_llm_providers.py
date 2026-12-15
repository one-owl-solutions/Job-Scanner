"""Offline tests for Anthropic/OpenAI provider selection. No network."""
from __future__ import annotations

import pytest

from jobbot import llm as llm_mod
from jobbot.config import Config
from jobbot.llm import LLM, LLMError


def cfg(anthropic="", openai="", provider="", profile="", scoring=""):
    # Pass every LLM field explicitly so the developer's real .env can't leak in.
    return Config(anthropic_api_key=anthropic, openai_api_key=openai, llm_provider_setting=provider,
                  profile_model=profile, scoring_model=scoring)


# ---------- provider selection ----------

def test_anthropic_key_only_uses_anthropic():
    c = cfg(anthropic="a")
    assert c.llm_provider == "anthropic" and c.llm_api_key == "a"
    assert c.profile_model.startswith("claude") and c.scoring_model.startswith("claude")


def test_openai_key_only_uses_openai():
    c = cfg(openai="o")
    assert c.llm_provider == "openai" and c.llm_api_key == "o" and c.llm_label == "OpenAI"
    assert not c.profile_model.startswith("claude")


def test_both_keys_anthropic_wins_unless_provider_set():
    assert cfg(anthropic="a", openai="o").llm_provider == "anthropic"
    c = cfg(anthropic="a", openai="o", provider="openai")
    assert c.llm_provider == "openai" and c.llm_api_key == "o"


def test_provider_set_but_its_key_missing_gives_no_key():
    c = cfg(anthropic="a", provider="openai")
    assert c.llm_provider == "openai" and c.llm_api_key == ""
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        LLM(c.llm_api_key, c.llm_provider)


def test_leftover_claude_model_ignored_for_openai_and_vice_versa():
    c = cfg(openai="o", profile="claude-sonnet-5-5", scoring="claude-haiku-5-5")
    assert c.profile_model == "gpt-5" and c.scoring_model == "gpt-5-mini"
    c = cfg(anthropic="a", profile="gpt-5", scoring="gpt-5-mini")
    assert c.profile_model == "claude-sonnet-5-5"


def test_custom_model_kept_for_matching_provider():
    assert cfg(openai="o", scoring="gpt-4.1-mini").scoring_model == "gpt-4.1-mini"
    assert cfg(anthropic="a", scoring="claude-opus-5-5").scoring_model == "claude-opus-5-5"


def test_status_names_active_provider_and_hides_key():
    s = cfg(openai="secret-o").status()
    assert s.get("AI scoring: OpenAI") is True
    assert "secret-o" not in str(s)
    assert any(not ok for k, ok in cfg().status().items() if k.startswith("AI scoring"))


def test_unknown_provider_rejected():
    with pytest.raises(LLMError, match="Unknown"):
        LLM("k", "mistral")


# ---------- request / response shapes ----------

class Resp:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, str(data)

    def json(self):
        return self._data


def capture(monkeypatch, responses):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json})
        return responses.pop(0)

    monkeypatch.setattr(llm_mod.requests, "post", fake_post)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    return calls


def test_openai_request_and_json_array_parsed(monkeypatch):
    calls = capture(monkeypatch, [Resp(200, {"choices": [{"finish_reason": "stop", "message": {
        "content": '```json\n[{"id": "a", "score": 80}]\n```'}}]})])
    out = LLM("sk-o", "openai").complete_json("gpt-5-mini", "SYS", "USER", max_tokens=400)
    assert out == [{"id": "a", "score": 80}]
    c = calls[0]
    assert c["url"] == llm_mod.OPENAI_URL
    assert c["headers"]["Authorization"] == "Bearer sk-o"
    body = c["json"]
    assert body["model"] == "gpt-5-mini"
    assert body["messages"][0]["role"] == "system" and body["messages"][0]["content"].startswith("SYS")
    assert body["messages"][1] == {"role": "user", "content": "USER"}
    assert body["max_completion_tokens"] >= llm_mod.MIN_MAX_TOKENS
    assert "max_tokens" not in body and "temperature" not in body and "response_format" not in body


def test_openai_cutoff_and_refusal_raise(monkeypatch):
    capture(monkeypatch, [
        Resp(200, {"choices": [{"finish_reason": "length", "message": {"content": "[{"}}]}),
        Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": None, "refusal": "no"}}]}),
    ])
    m = LLM("k", "openai")
    with pytest.raises(LLMError, match="cut off"):
        m.complete("gpt-5", "s", "u")
    with pytest.raises(LLMError, match="declined"):
        m.complete("gpt-5", "s", "u")


def test_openai_retries_then_errors_with_provider_name(monkeypatch):
    calls = capture(monkeypatch, [Resp(429, {}), Resp(200, {"choices": [
        {"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]})])
    assert LLM("k", "openai").complete_json("gpt-5", "s", "u") == {"ok": True}
    assert len(calls) == 2
    capture(monkeypatch, [Resp(401, {"error": "bad key"})])
    with pytest.raises(LLMError, match="OpenAI API 401"):
        LLM("k", "openai").complete("gpt-5", "s", "u")


def test_anthropic_request_unchanged(monkeypatch):
    calls = capture(monkeypatch, [Resp(200, {"stop_reason": "end_turn",
                                             "content": [{"type": "text", "text": '{"x": 1}'}]})])
    assert LLM("sk-a").complete_json("claude-haiku-5-5", "s", "u") == {"x": 1}
    c = calls[0]
    assert c["url"] == llm_mod.ANTHROPIC_URL and c["headers"]["x-api-key"] == "sk-a"
    assert c["json"]["system"].startswith("s") and c["json"]["max_tokens"] >= llm_mod.MIN_MAX_TOKENS
