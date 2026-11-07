"""Narrow LLM boundary (spec §3.3, §9).

Exactly three nodes call LLMClient.complete(); everything else in the
pipeline is deterministic. Real providers sit behind the same protocol so
tests inject FakeLLMClient with canned responses.
"""
import os
from typing import Protocol

from coe.config import get_settings


class LLMConfigError(RuntimeError):
    """Missing LLM_PROVIDER/LLM_MODEL — setup error, never mid-run (§9)."""


class LLMClient(Protocol):
    def complete(self, *, system: str, user: str) -> str: ...


# Retired Gemini IDs (2.5/2.0/1.5 shut down 2026; the never-existent
# gemini-3-flash typo shipped in .env.example) 404 for new projects.
# Resolve them to the API-recommended free-tier stable endpoint so an
# existing .env keeps working after rotation.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
_RETIRED_GEMINI_MODELS = {
    "gemini-3-flash": DEFAULT_GEMINI_MODEL,
    "gemini-2.5-flash": DEFAULT_GEMINI_MODEL,
    "gemini-2.0-flash": DEFAULT_GEMINI_MODEL,
    "gemini-1.5-flash": DEFAULT_GEMINI_MODEL,
    "gemini-3-flash-preview": DEFAULT_GEMINI_MODEL,
}


def resolve_gemini_model(name: str | None) -> str | None:
    if name is None:
        return None
    return _RETIRED_GEMINI_MODELS.get(name.strip().lower(), name)


def require_llm_config(settings) -> None:
    has_groq = bool(getattr(settings, "groq_api_key", None) or os.environ.get("GROQ_API_KEY"))
    has_provider = bool(settings.llm_provider)

    if not has_provider and not has_groq:
        raise LLMConfigError(
            "set LLM_PROVIDER and LLM_MODEL (or GROQ_API_KEY) before running recoveries "
            "(pre-flight check, spec §9)")

    provider = (settings.llm_provider or ("groq" if has_groq else "")).lower()
    if provider not in ("groq",) and not settings.llm_model:
        raise LLMConfigError(
            "set LLM_PROVIDER and LLM_MODEL before running recoveries "
            "(pre-flight check, spec §9)")


class _GroqClient:
    """Native Groq client conforming to the LLMClient protocol."""

    def __init__(self, api_key: str | None = None, model: str = "llama-3.3-70b-versatile",
                 temperature: float = 0.0) -> None:
        from groq import Groq
        self._client = Groq(api_key=api_key) if api_key else Groq()
        self._model = model
        self._temperature = temperature

    def complete(self, *, system: str, user: str) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        kwargs = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
        }

        # Try standard non-streaming completion first
        try:
            completion = self._client.chat.completions.create(**kwargs)
            content = completion.choices[0].message.content or ""
            if content:
                return content
        except Exception:
            pass

        # Fallback to streaming chunk accumulation
        stream_kwargs = dict(kwargs)
        stream_kwargs["stream"] = True

        try:
            stream = self._client.chat.completions.create(**stream_kwargs, max_completion_tokens=2048)
        except Exception:
            stream = self._client.chat.completions.create(**stream_kwargs)

        parts = []
        for chunk in stream:
            if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                parts.append(chunk.choices[0].delta.content)
        return "".join(parts)


class _LangChainClient:
    """Adapter: a langchain BaseChatModel behind our two-arg protocol."""

    def __init__(self, model) -> None:
        self._model = model

    def complete(self, *, system: str, user: str) -> str:
        from langchain_core.messages import HumanMessage, SystemMessage

        msg = self._model.invoke(
            [SystemMessage(content=system), HumanMessage(content=user)])
        content = msg.content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and "text" in block:
                    parts.append(block["text"])
            content = "".join(parts)
        return content or ""


def make_llm_client(settings=None) -> LLMClient:
    s = settings or get_settings()
    require_llm_config(s)

    has_groq = bool(getattr(s, "groq_api_key", None) or os.environ.get("GROQ_API_KEY"))
    provider = (s.llm_provider or ("groq" if has_groq else "")).lower()

    if provider == "groq":
        api_key = getattr(s, "groq_api_key", None) or os.environ.get("GROQ_API_KEY")
        model = s.llm_model or "llama-3.3-70b-versatile"
        if "gemini" in model.lower() or "gpt" in model.lower():
            model = "llama-3.3-70b-versatile"
        return _GroqClient(
            api_key=api_key,
            model=model,
            temperature=s.llm_temperature,
        )

    if provider == "openai":
        from langchain_openai import ChatOpenAI

        kwargs = {}
        if os.environ.get("LLM_BASE_URL"):      # vLLM/Ollama/gateways
            kwargs["base_url"] = os.environ["LLM_BASE_URL"]
        return _LangChainClient(ChatOpenAI(
            model=s.llm_model, temperature=s.llm_temperature, **kwargs))

    if provider in ("gemini", "google"):
        from langchain_google_genai import ChatGoogleGenerativeAI

        kwargs = {}
        if s.google_api_key:
            kwargs["api_key"] = s.google_api_key
        return _LangChainClient(ChatGoogleGenerativeAI(
            model=resolve_gemini_model(s.llm_model),
            temperature=s.llm_temperature, **kwargs))

    raise LLMConfigError(f"unsupported LLM_PROVIDER {provider!r} "
                         "(supported: groq, openai, gemini)")
