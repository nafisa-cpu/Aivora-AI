from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field, field_validator
import re


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    email: str = Field(min_length=5, max_length=255)
    full_name: str = Field(default="", max_length=120)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        cleaned = v.strip()
        if not re.match(r"^[a-zA-Z0-9_.-]+$", cleaned):
            raise ValueError("Username can only contain letters, numbers, underscores, dots, and hyphens.")
        return cleaned

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", cleaned):
            raise ValueError("Invalid email address.")
        return cleaned


class LoginRequest(BaseModel):
    identifier: str = Field(min_length=2, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class ProfileUpdateRequest(BaseModel):
    full_name: str = Field(default="", max_length=120)


class DeleteAccountRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    full_name: str
    created_at: datetime

    model_config = {"from_attributes": True}


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class ConversationCreateRequest(BaseModel):
    title: str = Field(default="New Conversation", max_length=200)


class ConversationUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    is_saved: Optional[bool] = None


class ConversationOut(BaseModel):
    id: int
    title: str
    is_saved: bool
    summary: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class MessageOut(BaseModel):
    id: int
    conversation_id: int
    role: str
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict, validation_alias="metadata_json")
    created_at: datetime

    model_config = {"from_attributes": True, "populate_by_name": True}


class ChatStreamRequest(BaseModel):
    conversation_id: Optional[int] = None
    message: str = Field(min_length=1, max_length=16000)
    provider: Optional[str] = Field(default=None, max_length=40)
    model: Optional[str] = Field(default=None, max_length=120)
    document_ids: list[int] = Field(default_factory=list)
    inline_rag_chunks: list[dict[str, Any]] = Field(default_factory=list)
    inline_memories: list[dict[str, Any]] = Field(default_factory=list)
    inline_history: list[dict[str, Any]] = Field(default_factory=list)
    use_web_research: bool = False
    coding_mode: bool = False
    language: str = Field(default="auto", max_length=20)
    response_style: str = Field(default="balanced", max_length=30)
    edit_message_id: Optional[int] = None
    regenerate_from_message_id: Optional[int] = None
    image_id: Optional[int] = None

    @field_validator("message")
    @classmethod
    def validate_non_empty_message(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty.")
        return cleaned


class DocumentOut(BaseModel):
    id: int
    filename: str
    file_type: str
    file_size: int
    page_count: int
    chunk_count: int
    created_at: datetime

    model_config = {"from_attributes": True}


class DocumentAnalyzeRequest(BaseModel):
    document_id: int
    mode: str = Field(pattern="^(summarize|key_points|explain_paragraph)$")
    paragraph: Optional[str] = Field(default=None, max_length=8000)
    model: Optional[str] = None
    provider: Optional[str] = None


class DocumentCompareRequest(BaseModel):
    document_ids: list[int] = Field(min_length=2, max_length=5)
    model: Optional[str] = None
    provider: Optional[str] = None


class MemoryCreateRequest(BaseModel):
    category: str = Field(default="preference", max_length=40)
    content: str = Field(min_length=2, max_length=2000)


class MemoryUpdateRequest(BaseModel):
    category: Optional[str] = Field(default=None, max_length=40)
    content: Optional[str] = Field(default=None, min_length=2, max_length=2000)


class ImageGenerateRequest(BaseModel):
    prompt: str = Field(min_length=2, max_length=2000)
    model: Optional[str] = Field(default=None, max_length=120)

    @field_validator("prompt")
    @classmethod
    def validate_non_empty_prompt(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Image prompt must be at least 2 characters.")
        return cleaned


class MemoryOut(BaseModel):
    id: int
    category: str
    content: str
    source: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SettingsSchema(BaseModel):
    theme: str = Field(default="dark", pattern="^(dark|light)$")
    language: str = Field(default="auto", max_length=20)
    preferred_model: str = Field(default="gemini-3.1-flash-lite", max_length=120)
    response_style: str = Field(default="balanced", pattern="^(balanced|concise|detailed|technical)$")
    memory_enabled: bool = True
    voice_auto_speak: bool = False
    voice_rate: float = Field(default=1.0, ge=0.5, le=2.0)
    voice_uri: str = Field(default="", max_length=255)


class FileGenerateRequest(BaseModel):
    topic: str = Field(min_length=2, max_length=4000)
    page_count: Optional[int] = Field(default=None, ge=1, le=40)
    slide_count: Optional[int] = Field(default=None, ge=3, le=30)
    language: str = Field(default="auto", max_length=20)
    detail_level: str = Field(default="balanced", pattern="^(concise|balanced|detailed|technical)$")
    document_ids: list[int] = Field(default_factory=list)
    inline_sources: list[dict[str, Any]] = Field(default_factory=list)
    include_diagrams: bool = True
    include_tables: bool = True
    previous_file_id: Optional[int] = None
    conversation_id: Optional[int] = None
    request_id: Optional[str] = Field(default=None, max_length=120)
    follow_up_instructions: Optional[str] = Field(default=None, max_length=2000)
    previous_context: Optional[dict[str, Any]] = None
    model: Optional[str] = Field(default=None, max_length=120)

    @field_validator("topic")
    @classmethod
    def validate_non_empty_topic(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Topic or instructions must be at least 2 characters.")
        return cleaned


class GeneratedFileOut(BaseModel):
    id: int
    conversation_id: Optional[int] = None
    parent_file_id: Optional[int] = None
    filename: str
    file_format: str
    mime_type: str
    file_size: int
    title: str
    page_count: Optional[int] = None
    slide_count: Optional[int] = None
    created_at: datetime

    model_config = {"from_attributes": True}
