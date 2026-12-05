"""CSRF: state-changing requests must send `X-CSRF-Token` equal to the `<app>_csrf` cookie."""

from __future__ import annotations

import hmac

from fastapi import Request

from app.common.auth.sessions import SessionCodec
from app.common.errors import Forbidden

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
HEADER = "X-CSRF-Token"


def check_csrf(request: Request, codec: SessionCodec) -> None:
    if request.method in SAFE_METHODS:
        return
    cookie = request.cookies.get(codec.csrf_cookie) or ""
    header = request.headers.get(HEADER) or ""
    if not cookie or not header or not hmac.compare_digest(cookie, header):
        raise Forbidden("Missing or invalid CSRF token", {"header": HEADER})
