"""Strict request models for Docmost Community operations."""

from typing import Literal

from pydantic import BaseModel, Field, StrictBool


class ListPageHistory(BaseModel, extra="forbid"):
    page_id: str = Field(min_length=1, max_length=256)
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = None


class GetPageVersion(BaseModel, extra="forbid"):
    history_id: str = Field(min_length=1, max_length=256)


class ListBacklinks(BaseModel, extra="forbid"):
    page_id: str = Field(min_length=1, max_length=256)
    direction: Literal["incoming", "outgoing"] = "incoming"
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = None


class ListPageLabels(BaseModel, extra="forbid"):
    page_id: str = Field(min_length=1, max_length=256)
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = None


class ListLabels(BaseModel, extra="forbid"):
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = None


class ListTrash(BaseModel, extra="forbid"):
    space_id: str = Field(min_length=1, max_length=256)
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = None


class ResolveComment(BaseModel, extra="forbid"):
    comment_id: str = Field(min_length=1, max_length=256)
    resolved: StrictBool


class AddPageLabels(BaseModel, extra="forbid"):
    page_id: str = Field(min_length=1, max_length=256)
    names: list[str] = Field(min_length=1, max_length=100)


class RemovePageLabel(BaseModel, extra="forbid"):
    page_id: str = Field(min_length=1, max_length=256)
    label_id: str = Field(min_length=1, max_length=256)
    confirm: StrictBool


class RestorePage(BaseModel, extra="forbid"):
    page_id: str = Field(min_length=1, max_length=256)
    confirm: StrictBool
