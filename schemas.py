from datetime import datetime
from typing import Optional
from pydantic import BaseModel, Field


class JobCreate(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    # Client-supplied. In a real system this would often be derived from
    # something meaningful (e.g. "summarize-doc-{document_id}") so retried
    # client requests naturally collide with the original job.
    idempotency_key: str = Field(min_length=1, max_length=200)


class JobOut(BaseModel):
    id: str
    status: str
    attempts: int
    max_attempts: int
    result: Optional[str]
    error: Optional[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True
