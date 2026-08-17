"""Thin LLM wrapper with provider abstraction.

Design: `call_json(model, prompt, ...)` is provider-agnostic. It reads
`llm.provider` from config and dispatches to the registered backend.

Adding a new provider (OpenAI, Gemini, local Llama, etc.):
    1. Write a class implementing `LLMBackend._raw_call(model, prompt, system, max_tokens, temperature) -> str`.
    2. Register it in the PROVIDERS dict at the bottom of this file.
    3. Set `llm.provider` in `data/config.json` to the new name.

There is no hardcoded default provider — `llm.provider` must be set in
`data/config.json`. If it is missing, or the configured provider's API key is
absent, `call_json` raises `LLMUnavailable` so callers can gracefully route to
REVIEW with a specific error message.
"""

from __future__ import annotations

import base64
import json
import os
import re
from typing import Optional, Protocol

from .config import load_config, get_provider, ConfigError


class LLMUnavailable(RuntimeError):
    """Raised when the selected provider isn't usable (no API key, SDK missing, etc.)."""


class LLMBackend(Protocol):
    """Any provider that returns a raw text completion for a JSON-shaped prompt."""

    name: str
    env_key: str

    def _raw_call(
        self,
        *,
        model: str,
        prompt: str,
        system: Optional[str],
        max_tokens: int,
        temperature: float,
    ) -> str:
        ...

    def _raw_call_vision(
        self,
        *,
        model: str,
        prompt: str,
        images: list[bytes],
        system: Optional[str],
        max_tokens: int,
        temperature: float,
    ) -> str:
        """Same contract as _raw_call, plus one or more JPEG/PNG images as input.

        Each provider handles its own base64 wrapping and message shape.
        """
        ...


class AnthropicBackend:
    name = "anthropic"
    env_key = "ANTHROPIC_API_KEY"

    def __init__(self):
        if not os.environ.get(self.env_key):
            raise LLMUnavailable(f"{self.env_key} not set")
        try:
            from anthropic import Anthropic
        except ImportError as e:
            raise LLMUnavailable(f"anthropic SDK not installed: {e}")
        self._client = Anthropic()

    def _raw_call(self, *, model, prompt, system, max_tokens, temperature):
        kwargs = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = system
        response = self._client.messages.create(**kwargs)
        return "".join(b.text for b in response.content if hasattr(b, "text"))

    def _raw_call_vision(self, *, model, prompt, images, system, max_tokens, temperature):
        content: list[dict] = [{"type": "text", "text": prompt}]
        for img_bytes in images:
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": base64.b64encode(img_bytes).decode("ascii"),
                },
            })
        kwargs = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": content}],
        }
        if system:
            kwargs["system"] = system
        response = self._client.messages.create(**kwargs)
        return "".join(b.text for b in response.content if hasattr(b, "text"))


class OpenAIBackend:
    name = "openai"
    env_key = "OPENAI_API_KEY"

    def __init__(self):
        if not os.environ.get(self.env_key):
            raise LLMUnavailable(f"{self.env_key} not set")
        try:
            from openai import OpenAI
        except ImportError as e:
            raise LLMUnavailable(f"openai SDK not installed: {e}")
        self._client = OpenAI()

    def _raw_call(self, *, model, prompt, system, max_tokens, temperature):
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        response = self._client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            # Force JSON output. Prompt already includes the word "JSON" as required.
            response_format={"type": "json_object"},
        )
        return response.choices[0].message.content or ""

    def _raw_call_vision(self, *, model, prompt, images, system, max_tokens, temperature):
        user_content: list[dict] = [{"type": "text", "text": prompt}]
        for img_bytes in images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            user_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            })
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user_content})
        response = self._client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        return response.choices[0].message.content or ""


PROVIDERS: dict[str, type] = {
    AnthropicBackend.name: AnthropicBackend,
    OpenAIBackend.name: OpenAIBackend,
    # "gemini": GeminiBackend,   # add in the same shape as above
}


def _make_backend() -> LLMBackend:
    try:
        provider_name = get_provider()
    except ConfigError as e:
        raise LLMUnavailable(str(e))
    backend_cls = PROVIDERS.get(provider_name)
    if backend_cls is None:
        raise LLMUnavailable(
            f"Unknown provider '{provider_name}'. "
            f"Available: {sorted(PROVIDERS.keys())}. Edit data/config.json → llm.provider."
        )
    return backend_cls()


def active_provider_name() -> str:
    """Read the currently configured provider name, without instantiating a client.

    Raises ConfigError if llm.provider is not set — no hardcoded fallback.
    Callers that display this in a user-facing message should catch and
    substitute a friendly string (see pipeline.py's LLMUnavailable handler).
    """
    return get_provider()


def active_env_key() -> str:
    """Return the API-key environment variable name for the currently configured provider.

    Raises ConfigError if llm.provider is not set. If the configured provider
    isn't in PROVIDERS, returns a best-effort ``<NAME>_API_KEY`` so the error
    message still names something specific.
    """
    name = get_provider()
    backend_cls = PROVIDERS.get(name)
    if backend_cls is not None:
        return backend_cls.env_key
    return f"{name.upper()}_API_KEY"


def _extract_json_block(text: str) -> str:
    """Pull the first {...} or [...] block out of a model response."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, re.DOTALL)
    if fenced:
        return fenced.group(1)
    obj = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
    if obj:
        return obj.group(1)
    return text


def call_json(
    model: str,
    prompt: str,
    system: Optional[str] = None,
    max_tokens: int = 4096,
    temperature: float = 0,
    max_retries: int = 1,
) -> dict | list:
    """Provider-agnostic JSON-mode call. Retries on parse failure.

    Raises LLMUnavailable when no provider is usable — callers catch this and
    route the invoice to REVIEW rather than crashing.
    """
    backend = _make_backend()
    attempt = 0
    last_error: Optional[Exception] = None
    while attempt <= max_retries:
        text = backend._raw_call(
            model=model, prompt=prompt, system=system,
            max_tokens=max_tokens, temperature=temperature,
        )
        block = _extract_json_block(text)
        try:
            return json.loads(block)
        except json.JSONDecodeError as e:
            last_error = e
            attempt += 1
    raise ValueError(f"Model output was not valid JSON after {max_retries + 1} attempts: {last_error}")


def call_json_vision(
    model: str,
    prompt: str,
    images: list[bytes],
    system: Optional[str] = None,
    max_tokens: int = 4096,
    temperature: float = 0,
    max_retries: int = 1,
) -> dict | list:
    """Provider-agnostic vision JSON call — same contract as call_json plus one or more images.

    `images` is a list of JPEG-encoded bytes (one per invoice page). Each backend
    handles its own base64 wrapping and message format.
    """
    if not images:
        raise ValueError("call_json_vision requires at least one image")
    backend = _make_backend()
    attempt = 0
    last_error: Optional[Exception] = None
    while attempt <= max_retries:
        text = backend._raw_call_vision(
            model=model, prompt=prompt, images=images, system=system,
            max_tokens=max_tokens, temperature=temperature,
        )
        block = _extract_json_block(text)
        try:
            return json.loads(block)
        except json.JSONDecodeError as e:
            last_error = e
            attempt += 1
    raise ValueError(f"Vision output was not valid JSON after {max_retries + 1} attempts: {last_error}")
