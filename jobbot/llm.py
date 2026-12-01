"""Thin Anthropic Messages API client that returns parsed JSON.

Uses plain `requests` so there's one less SDK to keep in sync. Swap in the
official `anthropic` SDK if you prefer; only `complete_json` is used elsewhere.
"""
from __future__ import annotations

import json
import re
import time

import requests

API_URL = "https://api.anthropic.com/v1/messages"
# Current models think before answering, and thinking counts toward max_tokens. A tight
# cap truncates the JSON answer mid-way. It's only a ceiling: you pay for tokens used.
MIN_MAX_TOKENS = 16000


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, api_key: str, timeout: int = 300):
        if not api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set")
        self.api_key = api_key
        self.timeout = timeout

    def complete(self, model: str, system: str, user: str, max_tokens: int = 1500) -> str:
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
        for attempt in range(3):
            r = requests.post(API_URL, headers=headers, json=body, timeout=self.timeout)
            if r.status_code in (429, 500, 502, 503, 529) and attempt < 2:
                time.sleep(2 ** attempt * 2)
                continue
            if r.status_code != 200:
                raise LLMError(f"Anthropic API {r.status_code}: {r.text[:300]}")
            msg = r.json()
            stop = msg.get("stop_reason")
            if stop == "max_tokens":
                raise LLMError(f"Answer was cut off at max_tokens ({body['max_tokens']}); raise MIN_MAX_TOKENS.")
            if stop == "refusal":
                raise LLMError(f"Model declined this request: {msg.get('stop_details')}")
            blocks = msg.get("content", [])
            return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        raise LLMError("Anthropic API: retries exhausted")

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
