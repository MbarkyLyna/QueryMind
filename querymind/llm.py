"""LLM access (async, with timeout) and SQL extraction."""

import re
from typing import Protocol

import httpx
import ollama

from querymind.config import settings


class CannotAnswer(Exception):
    pass


class LLMUnavailable(Exception):
    """The model server is unreachable, timed out, or rejected the request."""


class ChatBackend(Protocol):
    async def chat(self, messages: list[dict[str, str]], temperature: float = 0.0) -> str: ...


class OllamaBackend:
    def __init__(
        self, model: str | None = None, host: str | None = None, timeout: float | None = None
    ):
        self.model = model or settings.ollama_model
        self._client = ollama.AsyncClient(
            host=host or settings.ollama_host,
            timeout=timeout if timeout is not None else settings.llm_timeout,
        )

    async def chat(self, messages: list[dict[str, str]], temperature: float = 0.0) -> str:
        try:
            response = await self._client.chat(
                model=self.model, messages=messages, options={"temperature": temperature}
            )
        except (ConnectionError, TimeoutError, httpx.HTTPError, ollama.RequestError) as exc:
            raise LLMUnavailable(f"Cannot reach the language model: {exc}") from exc
        except ollama.ResponseError as exc:  # model not pulled, server error...
            raise LLMUnavailable(f"The language model returned an error: {exc}") from exc
        return response["message"]["content"]


_FENCE = re.compile(r"```(?:sql)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_START = re.compile(r"\b(WITH|SELECT)\b", re.IGNORECASE)


def extract_sql(text: str) -> str:
    """Pull the SQL out of a model reply (handles fences and chatty preambles)."""
    text = text.strip()
    if text.upper().startswith("CANNOT_ANSWER"):
        return "CANNOT_ANSWER"
    if m := _FENCE.search(text):
        text = m.group(1).strip()
    elif m := _START.search(text):
        text = text[m.start() :]
    return text.strip().rstrip(";").strip()


async def generate_sql(
    backend: ChatBackend, messages: list[dict[str, str]], temperature: float = 0.0
) -> str:
    sql = extract_sql(await backend.chat(messages, temperature=temperature))
    if sql.upper().startswith("CANNOT_ANSWER"):
        raise CannotAnswer(
            "The question cannot be answered with the tables available to your role."
        )
    return sql
