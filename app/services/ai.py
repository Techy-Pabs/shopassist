"""The only module that talks to an AI provider.

Endpoints call generate_reply() and embed_texts() and never see which
provider answered. To add a provider (e.g. Anthropic), write functions with
the same signatures as _openrouter_reply / _openrouter_embed and register
them in _PROVIDERS / _EMBEDDING_PROVIDERS.
"""

import logging
import re
from collections.abc import Callable
from functools import lru_cache
from typing import Literal

import openai
from openai import OpenAI

from app.core.config import settings

logger = logging.getLogger(__name__)

# A message in the conversation: {"role": "user" | "assistant", "content": "..."}
ChatMessage = dict[str, str]


# Safety classifier models answer with a label such as "User Safety: safe"
# instead of a reply. A router like openrouter/free can pick one by mistake.
_CLASSIFIER_LABEL = re.compile(
    r"^\W*(?:(?:user|response|prompt|content)\s+)?safety\s*:\W*(?:safe|unsafe)\b|^\W*(?:safe|unsafe)\W*$",
    re.IGNORECASE,
)


def looks_like_classifier_label(reply: str) -> bool:
    """True for a safety classifier's verdict ("User Safety: safe", "unsafe"), not a reply."""
    return bool(_CLASSIFIER_LABEL.search(reply.strip()))


class AIServiceError(Exception):
    """The AI couldn't produce a result (timeout, rate limit, provider error, empty result).

    temporary: trying the same request again soon may work (no connection, a
    timeout, HTTP 5xx). Never for HTTP 4xx, such as a retired model's 404.
    """

    def __init__(self, message: str = "", temporary: bool = False):
        super().__init__(message)
        self.temporary = temporary


@lru_cache
def _openrouter_client() -> OpenAI:
    if not settings.openrouter_api_key:
        logger.error("OPENROUTER_API_KEY is not set")
        raise AIServiceError("OPENROUTER_API_KEY is not set")
    return OpenAI(
        base_url=settings.ai_base_url,
        api_key=settings.openrouter_api_key,
        timeout=settings.ai_timeout_seconds,
        # No automatic retries: they would multiply the wait time and
        # use up the free tier's daily request limit.
        max_retries=0,
    )


def _openrouter_reply(system_prompt: str, history: list[ChatMessage]) -> str:
    try:
        models = settings.ai_models
        response = _openrouter_client().chat.completions.create(
            model=models[0],
            messages=[{"role": "system", "content": system_prompt}, *history],
            max_tokens=settings.ai_max_tokens,
            # OpenRouter's fallback list: if the first model can't answer
            # (for example its provider is down), the next one is tried
            **({"extra_body": {"models": models}} if len(models) > 1 else {}),
        )
    except openai.APIStatusError as exc:
        # Only the status code is logged: the error body could echo the request
        logger.warning("AI provider returned an error: HTTP %s", exc.status_code)
        raise AIServiceError("provider error") from exc
    except openai.OpenAIError as exc:
        # Timeouts, connection failures, etc.
        logger.warning("AI provider call failed: %s", type(exc).__name__)
        raise AIServiceError("provider call failed") from exc

    reply = response.choices[0].message.content if response.choices else None
    if not reply or not reply.strip():
        logger.warning("AI provider returned an empty reply (model=%s)", response.model)
        raise AIServiceError("empty reply")
    if looks_like_classifier_label(reply):
        # Never show the customer a classifier's verdict as if it were an answer
        logger.warning("AI provider returned a safety classifier label instead of a reply (model=%s)", response.model)
        raise AIServiceError("classifier label instead of a reply")

    # response.model is the model that actually answered
    fallback = response.model not in (settings.ai_model, settings.ai_model.removesuffix(":free"))
    logger.info(
        "AI reply from provider=openrouter model=%s%s",
        response.model, f" (fallback; {settings.ai_model} did not answer)" if fallback else "",
    )
    return reply.strip()


_PROVIDERS: dict[str, Callable[[str, list[ChatMessage]], str]] = {
    "openrouter": _openrouter_reply,
}


def generate_reply(system_prompt: str, history: list[ChatMessage]) -> str:
    """Send the system prompt and history to the configured provider and return the reply.

    Raises AIServiceError if no reply could be produced.
    """
    provider = _PROVIDERS.get(settings.ai_provider)
    if provider is None:
        logger.error("Unknown AI_PROVIDER: %s", settings.ai_provider)
        raise AIServiceError("unknown provider")
    return provider(system_prompt, history)


# "document": text stored in the knowledge base. "query": a customer's question.
EmbeddingMode = Literal["document", "query"]

# Texts per embedding request. Each request counts once against the daily
# free quota, so batches are large; the knowledge base fits in one.
EMBEDDING_BATCH_SIZE = 64


def _openrouter_embed(texts: list[str], mode: EmbeddingMode) -> list[list[float]]:
    # No "query: " or "passage: " prefix: measured through OpenRouter,
    # nemotron-3.5-embed-1b ranks the same without them. Adding or removing a
    # prefix needs a full re-embed (python -m app.cli.ingest --reembed-all):
    # the model's name stays the same, so ingestion can't notice by itself.
    #
    # Failures are errors, not warnings: without embeddings the assistant
    # answers from the contact details alone.
    try:
        response = _openrouter_client().embeddings.create(model=settings.embedding_model, input=texts)
    except openai.APIStatusError as exc:
        logger.error("Embedding provider returned an error: HTTP %s for model=%s", exc.status_code, settings.embedding_model)
        raise AIServiceError("provider error", temporary=exc.status_code >= 500) from exc
    except openai.OpenAIError as exc:
        logger.error("Embedding provider call failed: %s for model=%s", type(exc).__name__, settings.embedding_model)
        # Timeouts are APIConnectionErrors too
        raise AIServiceError("provider call failed", temporary=isinstance(exc, openai.APIConnectionError)) from exc

    # Results carry their position; sort so they line up with the input texts
    vectors = [item.embedding for item in sorted(response.data or [], key=lambda d: d.index)]
    if len(vectors) != len(texts) or any(not v for v in vectors):
        logger.error(
            "Embedding provider returned %d vectors for %d texts, model=%s",
            len(vectors), len(texts), settings.embedding_model,
        )
        raise AIServiceError("missing embeddings")
    if any(len(v) != settings.embedding_dimensions for v in vectors):
        logger.error(
            "Embedding size %d from model=%s does not match EMBEDDING_DIMENSIONS=%d",
            len(vectors[0]), settings.embedding_model, settings.embedding_dimensions,
        )
        raise AIServiceError("wrong embedding size")
    return vectors


_EMBEDDING_PROVIDERS: dict[str, Callable[[list[str], EmbeddingMode], list[list[float]]]] = {
    "openrouter": _openrouter_embed,
}


def embed_texts(texts: list[str], mode: EmbeddingMode) -> list[list[float]]:
    """Embed texts with the configured provider, in as few requests as possible.

    Returns one vector per text, in the same order. Raises AIServiceError if
    any batch fails, so callers never get a partial result.
    """
    if not texts:
        return []
    provider = _EMBEDDING_PROVIDERS.get(settings.ai_provider)
    if provider is None:
        logger.error("Unknown AI_PROVIDER: %s", settings.ai_provider)
        raise AIServiceError("unknown provider")

    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
        vectors.extend(provider(texts[start : start + EMBEDDING_BATCH_SIZE], mode))
    logger.info(
        "Embedded %d texts (%s) with model=%s in %d request(s)",
        len(texts), mode, settings.embedding_model,
        -(-len(texts) // EMBEDDING_BATCH_SIZE),
    )
    return vectors
