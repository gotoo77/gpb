"""Bounded, sequential Gmail readonly transport. No arbitrary URL interface."""

from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import sleep
from typing import Any
from urllib.parse import quote

import httpx

from . import gmail_auth as auth

MESSAGES_URI = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
MAX_MESSAGE_BYTES = 32 * 1024**2
MAX_JSON_BYTES = 46 * 1024**2
MAX_SMALL_BYTES = 1024**2
MAX_TOKEN_BYTES = 4096


def opaque(value: object, maximum: int = 1024) -> str:
    # Opaque values, not hexadecimal numbers or paths. Exclude dot segments explicitly.
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= maximum
        or value in {".", ".."}
        or re.fullmatch(r"[A-Za-z0-9_-]+", value) is None
    ):
        raise auth.AuthError("invalid_response")
    return value


def page_token(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= MAX_TOKEN_BYTES
        or any(ord(char) < 33 or ord(char) > 126 for char in value)
    ):
        raise auth.AuthError("invalid_response")
    return value


def decode_raw(value: object) -> bytes:
    if not isinstance(value, str) or not value:
        raise auth.AuthError("invalid_raw")
    if len(value) > 4 * ((MAX_MESSAGE_BYTES + 2) // 3):
        raise auth.AuthError("message_too_large")
    if re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value) is None:
        raise auth.AuthError("invalid_raw")
    bare = value.rstrip("=")
    padding = "=" * (-len(bare) % 4)
    if len(bare) % 4 == 1 or ("=" in value and value != bare + padding):
        raise auth.AuthError("invalid_raw")
    try:
        decoded = base64.b64decode(bare + padding, altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise auth.AuthError("invalid_raw") from None
    if base64.urlsafe_b64encode(decoded).decode().rstrip("=") != bare or not decoded:
        raise auth.AuthError("invalid_raw")
    if len(decoded) > MAX_MESSAGE_BYTES:
        raise auth.AuthError("message_too_large")
    return decoded


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise auth.AuthError("invalid_response")
        result[key] = value
    return result


def json_object(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body, object_pairs_hook=_pairs)
    except (ValueError, UnicodeError, RecursionError):
        raise auth.AuthError("invalid_response") from None
    if not isinstance(data, dict):
        raise auth.AuthError("invalid_response")
    return data


def metadata(data: dict[str, Any], identifier: str) -> dict[str, Any]:
    if data.get("id") != identifier:
        raise auth.AuthError("invalid_response")
    result: dict[str, Any] = {"id": opaque(identifier)}
    for name in ("threadId", "historyId", "internalDate"):
        if name in data:
            value = data[name]
            if not isinstance(value, str) or not 1 <= len(value) <= 1024:
                raise auth.AuthError("invalid_response")
            if name in {"historyId", "internalDate"} and re.fullmatch(r"[0-9]+", value) is None:
                raise auth.AuthError("invalid_response")
            if name == "threadId":
                opaque(value)
            result[name] = value
    if "labelIds" in data:
        labels = data["labelIds"]
        if not isinstance(labels, list) or len(labels) > 10000:
            raise auth.AuthError("invalid_response")
        for label in labels:
            opaque(label)
        result["labelIds"] = labels
    return result


def _delay(response: httpx.Response, retry: int) -> float:
    value = response.headers.get("retry-after", "")
    try:
        delay = (
            float(value)
            if value.isdecimal()
            else (parsedate_to_datetime(value).astimezone(UTC) - datetime.now(UTC)).total_seconds()
        )
        return min(30.0, max(0.0, delay))
    except (ValueError, TypeError, OverflowError):
        return float(2**retry)


class Gmail:
    def __init__(self, access: auth.AccessToken, client: httpx.Client):
        self.access = access
        self.client = client

    def _get(self, uri: str, params: dict[str, str], maximum: int) -> dict[str, Any]:
        renewed = False
        retries = 0
        if not self.access.credentials.valid:
            with auth._deadline(45):
                self.access.refresh(self.client)
            renewed = True
        while True:
            try:
                with (
                    auth._deadline(45),
                    self.client.stream(
                        "GET",
                        uri,
                        params=params,
                        headers={
                            "Authorization": f"Bearer {self.access.credentials.token}",
                            "Accept-Encoding": "identity",
                        },
                    ) as response,
                ):
                    code = response.status_code
                    body = auth.bounded_body(response, maximum if code == 200 else MAX_SMALL_BYTES)
                    delay = _delay(response, retries)
            except (httpx.TimeoutException, httpx.TransportError):
                if retries >= 3:
                    raise auth.AuthError("network") from None
                sleep(float(2**retries))
                retries += 1
                continue
            if code == 401 and not renewed:
                with auth._deadline(45):
                    self.access.refresh(self.client)
                renewed = True
                continue
            if code == 200:
                return json_object(body)
            quota = False
            if code == 403:
                try:
                    error = json_object(body).get("error", {})
                    reasons = error.get("errors", []) if isinstance(error, dict) else []
                    quota = isinstance(reasons, list) and any(
                        isinstance(item, dict)
                        and item.get("reason")
                        in {
                            "rateLimitExceeded",
                            "userRateLimitExceeded",
                            "quotaExceeded",
                        }
                        for item in reasons
                    )
                except auth.AuthError:
                    pass
            if (code == 429 or 500 <= code <= 599 or quota) and retries < 3:
                sleep(delay)
                retries += 1
                continue
            raise auth.AuthError("unavailable" if code == 404 else "http", code)

    def profile(self) -> str:
        value = self._get(auth.PROFILE_URI, {}, MAX_SMALL_BYTES).get("emailAddress")
        if (
            not isinstance(value, str)
            or not 3 <= len(value) <= 320
            or value.count("@") != 1
            or any(ord(char) < 33 or ord(char) > 126 for char in value)
        ):
            raise auth.AuthError("invalid_profile")
        return value

    def labels(self) -> dict[str, Any]:
        """List label identities and names using the existing read-only transport."""
        return self._get(
            "https://gmail.googleapis.com/gmail/v1/users/me/labels",
            {},
            8 * 1024**2,
        )

    def page(self, token: str | None) -> tuple[list[dict[str, Any]], str | None]:
        params = {"includeSpamTrash": "true", "maxResults": "100"}
        if token is not None:
            params["pageToken"] = page_token(token)
        data = self._get(MESSAGES_URI, params, MAX_SMALL_BYTES)
        entries = data.get("messages", [])
        if not isinstance(entries, list) or len(entries) > 100:
            raise auth.AuthError("invalid_response")
        for entry in entries:
            if not isinstance(entry, dict):
                raise auth.AuthError("invalid_response")
            opaque(entry.get("id"))
            if "threadId" in entry:
                opaque(entry["threadId"])
        estimate = data.get("resultSizeEstimate", 0)
        if type(estimate) is not int or not 0 <= estimate <= 2**32 - 1:
            raise auth.AuthError("invalid_response")
        following = page_token(data["nextPageToken"]) if "nextPageToken" in data else None
        return entries, following

    def message(self, identifier: str) -> tuple[bytes, dict[str, Any]]:
        identifier = opaque(identifier)
        data = self._get(
            MESSAGES_URI + "/" + quote(identifier, safe=""), {"format": "RAW"}, MAX_JSON_BYTES
        )
        observed = metadata(data, identifier)
        return decode_raw(data.get("raw")), observed
