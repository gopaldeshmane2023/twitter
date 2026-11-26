"""Shared helpers for MotivationHub: logging, JSON/YAML IO, HTTP, time and text utilities.

All timestamps are stored in UTC (ISO-8601, trailing "Z"). IST is used only for
slot resolution and for human-readable reports.
"""
from __future__ import annotations

import copy
import hashlib
import html
import json
import logging
import os
import random
import re
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"

UTC = timezone.utc
IST = ZoneInfo("Asia/Kolkata")

SECRET_ENV_NAMES = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET", "AI_API_KEY")


class DataError(RuntimeError):
    """A data or config file is missing, corrupt or malformed."""


class ConfigError(RuntimeError):
    """Required configuration (usually an environment variable) is missing."""


# --------------------------------------------------------------------------- logging
_STANDARD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}


def redact(text: str) -> str:
    """Mask any configured secret value that might leak into a log line."""
    for name in SECRET_ENV_NAMES:
        value = os.environ.get(name)
        if value and len(value) >= 6:
            text = text.replace(value, "***")
    return text


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": iso(utcnow()),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return redact(json.dumps(payload, ensure_ascii=False, default=str))


_configured = False


def get_logger(name: str) -> logging.Logger:
    global _configured
    if not _configured:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        root = logging.getLogger()
        root.handlers = [handler]
        root.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
        logging.getLogger("urllib3").setLevel(logging.WARNING)
        logging.getLogger("requests_oauthlib").setLevel(logging.WARNING)
        logging.getLogger("oauthlib").setLevel(logging.WARNING)
        _configured = True
    return logging.getLogger(name)


def gh_annotation(level: str, message: str) -> None:
    """Emit a GitHub Actions annotation (level: notice | warning | error)."""
    print(f"::{level}::{redact(message).replace(chr(10), ' ')}", flush=True)


def append_step_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")


# --------------------------------------------------------------------------- time
def utcnow() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def to_ist(dt: datetime) -> datetime:
    return dt.astimezone(IST)


# --------------------------------------------------------------------------- file IO
def load_json(path: Path | str, default: Any) -> Any:
    """Load JSON. Missing/empty file -> deep copy of default. Corrupt file -> DataError
    (we refuse to continue rather than overwrite data we cannot read)."""
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return copy.deepcopy(default)
    try:
        with p.open(encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as exc:
        raise DataError(f"{p} is not valid JSON: {exc}") from exc


def save_json(path: Path | str, data: Any) -> None:
    """Atomic write: temp file in the same directory, fsync, then rename."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load_yaml(path: Path | str) -> dict:
    p = Path(path)
    if not p.exists():
        raise DataError(f"Missing config file: {p}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise DataError(f"{p} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise DataError(f"{p} must contain a YAML mapping at the top level")
    return data


def get_env(name: str, required: bool = False, default: str = "") -> str:
    value = (os.environ.get(name) or "").strip()
    if not value:
        if required:
            raise ConfigError(f"Environment variable {name} is not set")
        return default
    return value


# --------------------------------------------------------------------------- HTTP
def user_agent() -> str:
    contact = get_env("BOT_CONTACT", default="https://github.com/")
    return f"MotivationHubBot/1.0 (+{contact})"


def _sleep_before_retry(attempt: int, backoff: float, retry_after: str | None) -> None:
    delay = (backoff ** attempt) + random.uniform(0, 1)
    if retry_after:
        try:
            delay = max(delay, min(float(retry_after), 60.0))
        except ValueError:
            pass
    time.sleep(delay)


def http_request(
    method: str,
    url: str,
    *,
    retries: int = 3,
    backoff: float = 2.0,
    timeout: tuple[float, float] = (5, 30),
    retry_statuses: tuple[int, ...] = (429, 500, 502, 503, 504),
    **kwargs: Any,
) -> requests.Response:
    """HTTP request with timeout and exponential backoff.

    ONLY for idempotent calls (GET, AI completions). Never use it to publish to X:
    publishing has its own retry policy in publish_x.py.
    """
    headers = dict(kwargs.pop("headers", {}) or {})
    headers.setdefault("User-Agent", user_agent())
    for attempt in range(retries + 1):
        try:
            resp = requests.request(method, url, headers=headers, timeout=timeout, **kwargs)
        except requests.RequestException:
            if attempt >= retries:
                raise
            _sleep_before_retry(attempt, backoff, None)
            continue
        if resp.status_code in retry_statuses and attempt < retries:
            _sleep_before_retry(attempt, backoff, resp.headers.get("Retry-After"))
            continue
        return resp
    raise RuntimeError("unreachable")  # pragma: no cover


# --------------------------------------------------------------------------- text
_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")
_INJECTION = re.compile(
    r"(ignore|disregard|forget|override|bypass)[^.\n]{0,40}(instruction|prompt|rule|system|previous|above)"
    r"|(^|\s)(system|assistant|developer)\s*:|you are now|act as|jailbreak",
    re.IGNORECASE,
)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"[^\w\s]", " ", text)
    return _WS.sub(" ", text).strip()


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()[:16]


def sanitize_untrusted(text: str, max_len: int = 300) -> str:
    """Clean third-party text before it is stored or placed in an AI prompt.

    Source content is DATA. We strip markup, control characters and instruction-like
    phrases, and the prompt additionally tells the model never to follow it."""
    text = html.unescape(text or "")
    text = _TAG.sub(" ", text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    text = _INJECTION.sub("[removed]", text)
    text = text.replace("`", "'").replace("{", "(").replace("}", ")")
    return _WS.sub(" ", text).strip()[:max_len]
