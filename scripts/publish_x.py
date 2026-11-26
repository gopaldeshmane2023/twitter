"""Publish a text post to X via POST https://api.x.com/2/tweets (OAuth 1.0a user context).

Retry policy (deliberately conservative to avoid duplicate posts):
  * HTTP 429          -> the request was NOT processed; wait (bounded) and retry.
  * Never connected   -> (DNS/connect failure) nothing was sent; retry.
  * HTTP 5xx, read timeouts, dropped connections, or a 2xx with an unreadable body
    -> publication status is UNCERTAIN; we never retry; the slot is marked uncertain.
  * Other 4xx         -> definitive failure; no retry.

Env: X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET
CLI: python -m scripts.publish_x --verify     (checks credentials; posts nothing)
"""
from __future__ import annotations

import argparse
import time
from dataclasses import dataclass, field
from typing import Any

import requests
from requests_oauthlib import OAuth1

from scripts import utils

log = utils.get_logger("publish_x")

TWEETS_URL = "https://api.x.com/2/tweets"
ME_URL = "https://api.x.com/2/users/me"
TIMEOUT = (10, 30)
MAX_RATE_LIMIT_RETRIES = 2
MAX_RATE_LIMIT_WAIT = 90  # seconds

# error kinds that are specific to the post (another post may succeed)
POST_SPECIFIC_KINDS = {"duplicate", "invalid"}


@dataclass
class PublishResult:
    status: str                       # published | failed | uncertain
    tweet_id: str | None = None
    published_at: str | None = None
    http_status: int | None = None
    error_kind: str | None = None     # duplicate | invalid | auth | permission | rate_limit | config | server | network
    error: str | None = None
    tries: int = 1
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, {})}


def build_auth() -> OAuth1:
    return OAuth1(
        utils.get_env("X_API_KEY", required=True),
        utils.get_env("X_API_SECRET", required=True),
        utils.get_env("X_ACCESS_TOKEN", required=True),
        utils.get_env("X_ACCESS_SECRET", required=True),
    )


def _never_connected(exc: Exception) -> bool:
    """True when the failure happened before any bytes could have reached X."""
    if isinstance(exc, requests.ConnectTimeout):
        return True
    text = f"{type(exc).__name__} {exc}"
    return any(m in text for m in ("NewConnectionError", "NameResolutionError", "Failed to resolve",
                                   "Name or service not known", "ConnectTimeoutError"))


def _error_text(resp: requests.Response) -> str:
    try:
        data = resp.json()
        detail = data.get("detail") or data.get("title") or data.get("errors") or data
        return utils.sanitize_untrusted(str(detail), 300)
    except ValueError:
        return utils.sanitize_untrusted(resp.text, 300)


def _wait_seconds(resp: requests.Response) -> float | None:
    try:
        reset = resp.headers.get("x-rate-limit-reset") or resp.headers.get("Retry-After")
        if reset is None:
            return None
        value = float(reset)
        return max(1.0, value - time.time()) if value > 1e9 else value
    except ValueError:
        return None


def publish_text(text: str) -> PublishResult:
    if not text or not text.strip():
        return PublishResult("failed", error_kind="invalid", error="empty text")
    try:
        auth = build_auth()
    except utils.ConfigError as exc:
        return PublishResult("failed", error_kind="config", error=str(exc))

    tries = 0
    rate_limit_retries = 0
    while True:
        tries += 1
        try:
            resp = requests.post(TWEETS_URL, json={"text": text}, auth=auth, timeout=TIMEOUT,
                                 headers={"User-Agent": utils.user_agent()})
        except requests.RequestException as exc:
            if _never_connected(exc) and tries <= 3:
                log.warning("could not connect to X; retrying (nothing was sent)", extra={"try": tries})
                time.sleep(2 ** tries)
                continue
            log.error("publish status UNCERTAIN after network error", extra={"error": type(exc).__name__})
            return PublishResult("uncertain", error_kind="network", tries=tries,
                                 error=f"network error after request may have been sent: {type(exc).__name__}")

        code = resp.status_code
        if code == 201:
            try:
                tweet_id = str(resp.json()["data"]["id"])
                if not tweet_id.isdigit():
                    raise ValueError("non-numeric id")
            except (ValueError, KeyError, TypeError):
                return PublishResult("uncertain", http_status=code, error_kind="server", tries=tries,
                                     error="HTTP 201 but response body was not valid; post may exist")
            return PublishResult("published", tweet_id=tweet_id, published_at=utils.iso(utils.utcnow()),
                                 http_status=code, tries=tries)

        if code == 429:
            wait = _wait_seconds(resp)
            if wait is not None and wait <= MAX_RATE_LIMIT_WAIT and rate_limit_retries < MAX_RATE_LIMIT_RETRIES:
                rate_limit_retries += 1
                log.warning("rate limited by X; waiting", extra={"seconds": round(wait)})
                time.sleep(wait + 1)
                continue
            return PublishResult("failed", http_status=code, error_kind="rate_limit", tries=tries,
                                 error=f"rate limited: {_error_text(resp)}")

        if code >= 500:
            return PublishResult("uncertain", http_status=code, error_kind="server", tries=tries,
                                 error=f"X server error {code}; post may or may not exist: {_error_text(resp)}")

        err = _error_text(resp)
        low = err.lower()
        if code == 401:
            kind = "auth"
        elif code == 403 and "duplicate" in low:
            kind = "duplicate"
        elif code == 403:
            kind = "permission"
        elif code in (400, 422):
            kind = "invalid"
        else:
            kind = "invalid"
        return PublishResult("failed", http_status=code, error_kind=kind, error=err, tries=tries)


def verify_credentials() -> int:
    """GET /2/users/me - confirms the OAuth tokens work. Posts nothing."""
    try:
        resp = requests.get(ME_URL, auth=build_auth(), timeout=TIMEOUT, headers={"User-Agent": utils.user_agent()})
    except (utils.ConfigError, requests.RequestException) as exc:
        log.error("credential check failed", extra={"error": str(exc)})
        return 1
    if resp.status_code == 200:
        username = resp.json().get("data", {}).get("username", "?")
        log.info("X credentials OK", extra={"account": username})
        return 0
    log.error("credential check failed", extra={"http_status": resp.status_code, "detail": _error_text(resp)})
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--verify", action="store_true", help="verify credentials without posting")
    args = ap.parse_args()
    if args.verify:
        return verify_credentials()
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
