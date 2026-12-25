"""Pydantic v2 schemas for Module 1 masked script storage and admin purge."""
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

PURGE_CONFIRMATION = "DELETE ALL EXAM FILES"


class MaskedImageUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assessmentId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    scriptId: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    pageNumber: int = Field(ge=1, le=10)
    maskStatus: Literal["MASKED", "NO_HEADER"]
    mimeType: Literal["image/jpeg", "image/png"]
    # 10 MB decoded ≈ 14 MB base64
    base64Data: str = Field(min_length=16, max_length=14_000_000)


class StoredImageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    imageId: str
    scriptCode: str
    scriptId: Optional[str] = None
    objectPath: str
    sizeBytes: int
    uploadedAt: Optional[str] = None


class ApprovedEvidenceSpanPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    span_id: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=1, max_length=4000)
    page_number: int = Field(ge=1, le=10)
    region_id: Optional[str] = Field(default=None, min_length=1, max_length=120)
    bbox: Optional[dict[str, float]] = None


class ApprovedAnswerUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assessmentId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    scriptId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    scriptCode: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    questionId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    transcriptVersion: int = Field(ge=1, le=1000)
    approvedText: str = Field(max_length=50_000)
    blankConfirmed: bool = False
    ocrConfidence: Literal["HIGH", "MEDIUM", "LOW", "UNKNOWN"] = "HIGH"
    evidence: list[ApprovedEvidenceSpanPayload] = Field(default_factory=list, max_length=500)


class StoredApprovedAnswerResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answerId: str
    scriptId: str
    scriptCode: str
    assessmentId: str
    questionId: str
    storedQuestionId: str
    transcriptVersion: int
    approvalStatus: Literal["APPROVED"]
    scriptUploadStatus: Literal["EXTRACTED", "PROCESSED"]


class SignedUrlResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    expiresIn: int


class StorageSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bucket: str
    fileCount: int
    scriptCount: int
    totalBytes: int
    lastPurgeAt: Optional[str] = None
    lastPurgeBy: Optional[str] = None


class PurgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: str
    reason: str = Field(default="", max_length=300)


class PurgeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    filesDeleted: int
    bytesDeleted: int
    purgedAt: str
