"""Provider registry/factory.

Adding a new backend only requires a `ChatClient` implementation and one entry in
`PROVIDER_CLASSES` (plus optional aliases). No translation, prescan, or QA code
needs to know which provider is active.
"""

from __future__ import annotations

from ..config import ProviderProfile
from .anthropic import AnthropicChatClient
from .base import (
    ChatClient,
    ChatResult,
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMMalformedResponseError,
    LLMModelNotFoundError,
    LLMRateLimitError,
    LLMUnavailable,
)
from .deepseek import DeepSeekChatClient
from .ollama import OllamaChatClient
from .openai import GarlicChatClient, OpenAIChatClient, OpenAICompatibleChatClient

PROVIDER_CLASSES: dict[str, type[ChatClient]] = {
    "ollama": OllamaChatClient,
    "anthropic": AnthropicChatClient,
    "claude": AnthropicChatClient,
    "deepseek": DeepSeekChatClient,
    "openai": OpenAIChatClient,
    "openai-compatible": OpenAICompatibleChatClient,
    "openai_compatible": OpenAICompatibleChatClient,
    "compatible": OpenAICompatibleChatClient,
    "custom": OpenAICompatibleChatClient,
    "vllm": OpenAICompatibleChatClient,
    "lmstudio": OpenAICompatibleChatClient,
    "openrouter": OpenAICompatibleChatClient,
    "garlic": GarlicChatClient,
    "garlic-llm": GarlicChatClient,
}

SUPPORTED_PROVIDERS = sorted({cls.name for cls in PROVIDER_CLASSES.values()})


def normalize_kind(kind: str | None) -> str:
    return (kind or "openai-compatible").strip().lower().replace(" ", "-")


def create_chat_client(
    profile: ProviderProfile,
    *,
    timeout: float = 120.0,
    max_retries: int = 3,
) -> ChatClient:
    """Instantiate the chat client selected by `profile.kind`."""
    kind = normalize_kind(profile.kind)
    provider_class = PROVIDER_CLASSES.get(kind)
    if provider_class is None:
        raise LLMConfigurationError(
            f"unknown provider kind {profile.kind!r}; supported: {', '.join(SUPPORTED_PROVIDERS)}"
        )
    return provider_class(profile, timeout=timeout, max_retries=max_retries)


__all__ = [
    "PROVIDER_CLASSES",
    "SUPPORTED_PROVIDERS",
    "ChatClient",
    "ChatResult",
    "LLMAuthenticationError",
    "LLMConfigurationError",
    "LLMConnectionError",
    "LLMError",
    "LLMMalformedResponseError",
    "LLMModelNotFoundError",
    "LLMRateLimitError",
    "LLMUnavailable",
    "create_chat_client",
    "normalize_kind",
]
