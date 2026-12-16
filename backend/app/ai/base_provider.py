from abc import ABC, abstractmethod
from typing import AsyncGenerator, Optional

VISION_MODEL_HINTS = ("gemini",)


def model_supports_vision(model_name: str) -> bool:
    lowered = (model_name or "").lower()
    return any(hint in lowered for hint in VISION_MODEL_HINTS)


class ProviderError(Exception):
    """Raised when Gemini AI inference fails or configuration is unavailable."""


class BaseAIProvider(ABC):
    provider_name: str = "gemini"
    mode: str = "gemini"

    @abstractmethod
    async def is_available(self) -> bool:
        ...

    @abstractmethod
    async def list_models(self) -> list[dict]:
        ...

    @abstractmethod
    async def check_connection(self, model_name: Optional[str] = None) -> dict:
        ...

    @abstractmethod
    async def stream_chat(
        self,
        model: str,
        messages: list[dict],
        images_base64: Optional[list[str]] = None,
    ) -> AsyncGenerator[str, None]:
        ...

    @abstractmethod
    async def chat_once(
        self,
        model: str,
        messages: list[dict],
        images_base64: Optional[list[str]] = None,
    ) -> str:
        ...

    @staticmethod
    def prepare_messages(
        messages: list[dict],
        images_base64: Optional[list[str]] = None,
    ) -> list[dict]:
        prepared = []
        last_user_idx = -1
        for i, m in enumerate(messages):
            if m.get("role") == "user":
                last_user_idx = i
        for i, m in enumerate(messages):
            item = {"role": m["role"], "content": m["content"]}
            if images_base64 and i == last_user_idx:
                item["images"] = images_base64
            prepared.append(item)
        return prepared
