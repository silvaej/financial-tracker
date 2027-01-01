"""The one file that talks to the AI provider (#352). The model gets no tools
and no database access: it is sent text and answers with a reply and an
intent."""

import base64
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import anthropic
from anthropic.types import Message, MessageParam

from app.config import settings

MODEL = "claude-haiku-5-5"
MAX_TOKENS = 500
TIMEOUT_SECONDS = 20.0

Intent = Literal["chat", "purchase_check"]

_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "intent": {"type": "string", "enum": ["chat", "purchase_check"]},
    },
    "required": ["reply", "intent"],
    "additionalProperties": False,
}

PHOTO_MAX_TOKENS = 200

_PHOTO_SCHEMA = {
    "type": "object",
    "properties": {"item": {"type": "string"}, "price": {"type": "string"}},
    "required": ["item", "price"],
    "additionalProperties": False,
}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class Reply:
    # None when the model declined or gave nothing usable.
    text: str | None
    intent: Intent
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Reading:
    """What a photo showed. Empty text for what couldn't be read."""

    item: str
    price: str
    input_tokens: int
    output_tokens: int


class ChatUnavailable(Exception):
    """No reply came back: a timeout, a provider error or the spend limit."""


class Model(Protocol):
    def reply(self, system: str, turns: Sequence[Turn]) -> Reply: ...

    def read_photo(self, system: str, jpeg: bytes) -> Reading: ...


class ClaudeModel:
    def __init__(self, client: anthropic.Anthropic) -> None:
        self._client = client

    def reply(self, system: str, turns: Sequence[Turn]) -> Reply:
        messages: list[MessageParam] = []
        for turn in turns:
            # One branch each: the SDK types the two roles apart.
            if turn.role == "user":
                messages.append({"role": "user", "content": turn.text})
            else:
                messages.append({"role": "assistant", "content": turn.text})
        response = self._create(system, messages, MAX_TOKENS, _SCHEMA)
        used = response.usage
        text: str | None = None
        intent: Intent = "chat"
        if response.stop_reason == "end_turn":
            text, intent = _parse(_text(response))
        return Reply(text, intent, used.input_tokens, used.output_tokens)

    def read_photo(self, system: str, jpeg: bytes) -> Reading:
        data = base64.standard_b64encode(jpeg).decode("ascii")
        message: MessageParam = {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": data},
                }
            ],
        }
        response = self._create(system, [message], PHOTO_MAX_TOKENS, _PHOTO_SCHEMA)
        used = response.usage
        item, price = "", ""
        if response.stop_reason == "end_turn":
            item, price = _parse_reading(_text(response))
        return Reading(item, price, used.input_tokens, used.output_tokens)

    def _create(
        self, system: str, messages: list[MessageParam], max_tokens: int, schema: dict
    ) -> Message:
        try:
            return self._client.messages.create(
                model=MODEL,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                # Thinking is on by default and billed as output.
                thinking={"type": "disabled"},
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": schema},
                },
            )
        except anthropic.APIError as exc:
            # The kind only: an error body can quote the request, which has
            # the user's figures in it.
            logger.warning("Andy chat failed: %s", type(exc).__name__)
            raise ChatUnavailable from exc


def _text(response: Message) -> str:
    return "".join(block.text for block in response.content if block.type == "text")


def _parse_reading(raw: str) -> tuple[str, str]:
    try:
        data: Any = json.loads(raw)
        return str(data["item"]).strip(), str(data["price"]).strip()
    except (ValueError, KeyError, TypeError):
        return "", ""


def _parse(raw: str) -> tuple[str | None, Intent]:
    try:
        data: Any = json.loads(raw)
        text = str(data["reply"]).strip()
    except (ValueError, KeyError, TypeError):
        return None, "chat"
    intent: Intent = "purchase_check" if data.get("intent") == "purchase_check" else "chat"
    return text or None, intent


def get_model() -> Model | None:
    """A FastAPI dependency, so tests can swap in a fake. None without a key,
    which hides the message box."""
    if not settings.anthropic_api_key:
        return None
    return ClaudeModel(
        anthropic.Anthropic(
            api_key=settings.anthropic_api_key, timeout=TIMEOUT_SECONDS, max_retries=1
        )
    )
