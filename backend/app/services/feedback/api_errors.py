"""Local HTTP error policy for the Module 4 feedback router."""

from collections.abc import Awaitable
from enum import Enum
from typing import TypeVar

import httpx
from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import ValidationError


class FeedbackAPIError(Enum):
    MALFORMED_GENERATE = 422, "Invalid feedback generation request."
    MALFORMED_EDIT = 422, "Invalid edited feedback validation request."
    AUTHENTICATION_REQUIRED = 401, "A valid session bearer token is required."
    ROLE_FORBIDDEN = 403, "Only teachers can access approved rubrics."
    AUTHENTICATION_UNAVAILABLE = 503, "Authentication is unavailable."
    PROVIDER_UNAVAILABLE = 503, "Feedback generation is unavailable."
    ANSWER_INACCESSIBLE = 404, "Answer not found in the authorized scope."
    SOURCE_VERSIONS_STALE = 409, "The requested feedback source versions are stale."
    SOURCES_UNAVAILABLE = 503, "Trusted feedback sources are unavailable."
    RUBRIC_INACCESSIBLE = 404, "Assessment, question or approved rubric not found."
    TEACHER_INACTIVE = 403, "An active teacher account is required."
    RUBRIC_SNAPSHOT_STALE = 409, "The approved rubric snapshot is unavailable or stale."
    RUBRIC_UNAVAILABLE = 503, "Approved rubric retrieval is unavailable."
    RUBRIC_AMBIGUOUS = 503, "A single approved rubric snapshot is required."
    RUBRIC_VERSION_STALE = 409, "The requested rubric version is stale."
    INCOMPLETE_SELECTION = 422, "Select a marking decision for every approved rubric criterion."
    INVALID_SELECTION = 422, "The marking decisions or evidence references are invalid."
    TEACHER_REQUIRED = 403, "A verified teacher is required."
    RUBRIC_CHANGED = 409, "The approved rubric changed during generation."
    ANSWER_SCOPE_UNAVAILABLE = 503, "Trusted answer scope is unavailable."
    EVIDENCE_UNAVAILABLE = 409, "Approved answer evidence is unavailable."
    FIXTURE_UNAVAILABLE = 503, "A controlled synthetic fixture is unavailable."
    SYNTHETIC_ONLY = 403, "Feedback generation is restricted to controlled synthetic input."
    TRANSCRIPT_UNAVAILABLE = 503, "Trusted transcript retrieval is unavailable."
    TRANSCRIPT_STALE = 409, "The requested transcript version is stale."
    SNAPSHOT_CHANGED = 409, "The feedback snapshot changed during generation."
    SNAPSHOT_UNVERIFIED = 409, "The feedback snapshot could not be verified."
    FIXTURE_CHANGED = 409, "The controlled synthetic fixture changed during generation."
    INPUT_FINGERPRINT_STALE = 409, "The feedback input fingerprint is stale."
    CANDIDATE_BINDING = 409, "The generated feedback binding could not be verified."
    CANDIDATE_IDENTITY = 503, "The generated feedback identity could not be verified."
    ORIGINAL_READER_UNAVAILABLE = 503, "Trusted original feedback retrieval is unavailable."
    ORIGINAL_INACCESSIBLE = 404, "Original feedback not found in the authorized scope."
    ORIGINAL_BINDING_STALE = 409, "The original feedback binding is stale or could not be verified."

    def exception(self) -> HTTPException:
        status, detail = self.value
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
        return HTTPException(status_code=status, detail=detail, headers=headers)


def authentication_error(status: int) -> HTTPException:
    category = {
        401: FeedbackAPIError.AUTHENTICATION_REQUIRED,
        403: FeedbackAPIError.ROLE_FORBIDDEN,
    }.get(status, FeedbackAPIError.AUTHENTICATION_UNAVAILABLE)
    return category.exception()


_Trusted = TypeVar("_Trusted")


async def read_trusted(
    lookup: Awaitable[_Trusted], *,
    inaccessible: FeedbackAPIError = FeedbackAPIError.ANSWER_INACCESSIBLE,
    stale: FeedbackAPIError = FeedbackAPIError.SOURCE_VERSIONS_STALE,
    unavailable: FeedbackAPIError = FeedbackAPIError.SOURCES_UNAVAILABLE,
) -> _Trusted:
    try:
        return await lookup
    except HTTPException as error:
        if error.status_code in (401, 403, 404):
            raise inaccessible.exception() from None
        if error.status_code == 409:
            raise stale.exception() from None
        raise unavailable.exception() from None
    except (httpx.HTTPError, TimeoutError, ValidationError):
        raise unavailable.exception() from None


class FeedbackRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        category = (FeedbackAPIError.MALFORMED_EDIT if self.path.endswith("/validate")
                    else FeedbackAPIError.MALFORMED_GENERATE)

        async def validated(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                # Errors may contain raw JSON values and attacker-chosen keys.
                raise category.exception() from None

        return validated
