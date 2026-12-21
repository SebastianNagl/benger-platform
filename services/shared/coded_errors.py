"""Coded API errors: the one shape of a refusal a client can act on (core 2.134).

A 4xx the client can act on (a refused input, a missing sheet, a switched-off
lane, a row that is gone) answers
``{"detail": {"code": ..., "message": ..., **params}}``:

- ``code`` is a stable snake_case name. The frontend maps it to a catalog key
  through one helper (``@/lib/api/errorCode``), so German, English and French
  users each read their own text.
- ``message`` is a short English sentence for logs, scripts and a client that
  does not know the code. The frontend's ``formatErrorDetail`` shows it where
  a component has no text of its own.
- ``params`` are the values the localized text needs (a criterion, a maximum,
  a step), as plain JSON values.

A domain module that refuses an input raises :class:`CodedError` (or a
subclass), so the router passes its ``code`` and ``params`` on instead of
``str(exc)`` (:func:`coded_error`).

FastAPI is imported lazily: the worker image has no FastAPI but imports
domain modules that use :class:`CodedError`.
"""

from __future__ import annotations

from typing import Any, Dict, Optional


class CodedError(ValueError):
    """A refused input with a stable ``code`` and the ``params`` its text needs.

    A ``ValueError``, so callers that catch ``ValueError`` keep working.
    ``code`` may be None: the router then answers with its own fallback code.
    """

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.params = dict(params or {})


def error_detail(code: str, message: str, **params: Any) -> Dict[str, Any]:
    """The ``detail`` body of a coded error."""
    return {"code": code, "message": message, **params}


def api_error(status: int, code: str, message: str, **params: Any):
    """``HTTPException`` with a coded detail (see the module docstring)."""
    from fastapi import HTTPException

    return HTTPException(status_code=status, detail=error_detail(code, message, **params))


def coded_error(status: int, exc: Exception, fallback_code: str):
    """``HTTPException`` for a refused input: the exception's own code and
    params when it is a :class:`CodedError` with one, else ``fallback_code``;
    the exception's text as ``message``."""
    code = getattr(exc, "code", None) or fallback_code
    params = getattr(exc, "params", None) or {}
    return api_error(status, code, str(exc), **params)
