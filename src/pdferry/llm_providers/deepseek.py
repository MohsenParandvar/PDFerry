"""DeepSeek provider.

DeepSeek exposes an OpenAI-compatible chat-completions API, so only the public
provider identity differs from the OpenAI client.
"""

from __future__ import annotations

from .openai import OpenAIChatClient


class DeepSeekChatClient(OpenAIChatClient):
    name = "deepseek"
