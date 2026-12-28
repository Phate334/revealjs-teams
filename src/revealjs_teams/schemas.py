import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ProjectCreate(BaseModel):
    slug: str = Field(min_length=1, max_length=63)
    title: str = Field(min_length=1, max_length=150)
    creator: str = Field(min_length=1, max_length=60)


class Author(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    anon_id: str = Field(default="", max_length=64, pattern=r"^[a-zA-Z0-9_-]*$")

    @field_validator("name")
    @classmethod
    def clean_name(cls, v):
        if not v.strip() or re.search(r"[<>\x00-\x1f]", v):
            raise ValueError("請填寫有效的顯示名稱")
        return v.strip()


class CommandCreate(BaseModel, extra="forbid"):
    id: str = Field(default="", max_length=64, pattern=r"^([a-zA-Z0-9][a-zA-Z0-9_-]*)?$")
    text: str = Field(min_length=1, max_length=10000)
    mode: Literal["edit", "discuss"] = "edit"
    base_revision: str = Field(min_length=1)
    author: Author


class TitleUpdate(BaseModel):
    base_revision: str = ""
    title: str = Field(min_length=1, max_length=150)
    author: Author


class ReferencePreview(BaseModel):
    text: str = Field(max_length=10000)
    base_revision: str


class Confirm(BaseModel):
    decision: Literal["retry", "cancel"]
    anon_id: str
    base_revision: str = ""


class RulesUpdate(BaseModel):
    custom: str = Field(max_length=10000)
    author: Author
    base_revision: str = ""
