"""Thin LLM client (Anthropic or OpenAI) that returns parsed JSON.

Uses plain `requests` so there's no SDK to keep in sync. Only `complete_json` is
used elsewhere, so the rest of the app doesn't care which provider answers.
"""
from __future__ import annotations

import json
import re
import time

import requests

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
API_URL = ANTHROPIC_URL  # kept for anything that imported the old name

PROVIDERS = {"anthropic": "Anthropic", "openai": "OpenAI"}
KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}

# Current models think before answering, and thinking counts toward the token cap. A tight
# cap truncates the JSON answer mid-way. It's only a ceiling: you pay for tokens used.
MIN_MAX_TOKENS = 16000
RETRY_STATUS = (429, 500, 502, 503, 529)


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, api_key: str, provider: str = "anthropic", timeout: int = 300):
        provider = (provider or "anthropic").lower()
        if provider not in PROVIDERS:
            raise LLMError(f"Unknown LLM provider '{provider}'. Use 'anthropic' or 'openai'.")
        if not api_key:
            raise LLMError(f"{KEY_VARS[provider]} is not set")
        self.api_key = api_key
        self.provider = provider
        self.timeout = timeout

    @property
    def name(self) -> str:
        return PROVIDERS[self.provider]

    def complete(self, model: str, system: str, user: str, max_tokens: int = 1500) -> str:
        if self.provider == "openai":
            return self._complete_openai(model, system, user, max_tokens)
        return self._complete_anthropic(model, system, user, max_tokens)

    def _post(self, url: str, headers: dict, body: dict) -> dict:
        for attempt in range(3):
            r = requests.post(url, headers=headers, json=body, timeout=self.timeout)
            if r.status_code in RETRY_STATUS and attempt < 2:
                time.sleep(2 ** attempt * 2)
                continue
            if r.status_code != 200:
                raise LLMError(f"{self.name} API {r.status_code}: {r.text[:300]}")
            return r.json()
        raise LLMError(f"{self.name} API: retries exhausted")

    def _complete_anthropic(self, model: str, system: str, user: str, max_tokens: int) -> str:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        body = {
            "model": model,
            "max_tokens": max(max_tokens, MIN_MAX_TOKENS),
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        msg = self._post(ANTHROPIC_URL, headers, body)
        stop = msg.get("stop_reason")
        if stop == "max_tokens":
            raise LLMError(f"Answer was cut off at max_tokens ({body['max_tokens']}); raise MIN_MAX_TOKENS.")
        if stop == "refusal":
            raise LLMError(f"Model declined this request: {msg.get('stop_details')}")
        blocks = msg.get("content", [])
        return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")

    def _complete_openai(self, model: str, system: str, user: str, max_tokens: int) -> str:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "content-type": "application/json",
        }
        # No response_format: the scorer asks for a JSON *array*, which OpenAI's json_object
        # mode doesn't allow. parse_json copes with fences or stray prose instead.
        # No temperature: reasoning models only accept the default.
        body = {
            "model": model,
            "max_completion_tokens": max(max_tokens, MIN_MAX_TOKENS),
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        data = self._post(OPENAI_URL, headers, body)
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"OpenAI API returned no choices: {str(data)[:300]}")
        choice = choices[0]
        message = choice.get("message") or {}
        if message.get("refusal"):
            raise LLMError(f"Model declined this request: {message['refusal']}")
        if choice.get("finish_reason") == "length":
            raise LLMError(
                f"Answer was cut off at max_completion_tokens ({body['max_completion_tokens']}); "
                "raise MIN_MAX_TOKENS.")
        return message.get("content") or ""

    def complete_json(self, model: str, system: str, user: str, max_tokens: int = 1500):
        text = self.complete(model, system + "\n\nRespond with JSON only, no prose.", user, max_tokens)
        return parse_json(text)


def parse_json(text: str):
    """Tolerates ```json fences or stray prose around the JSON."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
        if m:
            return json.loads(m.group(1))
        raise LLMError(f"Model did not return JSON: {text[:200]}")
