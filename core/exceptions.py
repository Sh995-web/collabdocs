"""
Uniform error responses.

Every error leaves the API as:
    {"error": "<human readable message>", "status_code": <int>, "details": {...optional}}
"""
import logging

from django.core.exceptions import ObjectDoesNotExist, ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.http import Http404
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger("collabdocs")


class ConflictError(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "The request conflicts with existing data."
    default_code = "conflict"


def _error(message, code, details=None):
    body = {"error": message, "status_code": code}
    if details:
        body["details"] = details
    return Response(body, status=code)


def custom_exception_handler(exc, context):
    # Translate Django-level exceptions DRF doesn't handle by itself.
    if isinstance(exc, ObjectDoesNotExist) and not isinstance(exc, Http404):
        return _error(str(exc) or "Resource not found.", status.HTTP_404_NOT_FOUND)
    if isinstance(exc, IntegrityError):
        logger.warning("IntegrityError: %s", exc)
        return _error("This record conflicts with existing data.", status.HTTP_409_CONFLICT)
    if isinstance(exc, DjangoValidationError):
        return _error("Validation failed.", status.HTTP_400_BAD_REQUEST, {"non_field_errors": exc.messages})

    response = exception_handler(exc, context)
    if response is None:
        logger.exception("Unhandled error in %s", context.get("view").__class__.__name__)
        return _error("Internal server error.", status.HTTP_500_INTERNAL_SERVER_ERROR)

    if isinstance(exc, Http404):
        return _error("Resource not found.", status.HTTP_404_NOT_FOUND)

    if isinstance(exc, ValidationError):
        details = response.data if isinstance(response.data, dict) else {"non_field_errors": response.data}
        return _error("Validation failed.", response.status_code, details)

    detail = response.data.get("detail") if isinstance(response.data, dict) else response.data
    return _error(str(detail), response.status_code)
