"""Shared helpers for The Growth Code content system (standard library + PyYAML only).

Storage conventions
  * All timestamps are stored in UTC as ISO-8601 with a trailing "Z".
  * IST (Asia/Kolkata) is used for slot names, user input defaults and reports.
  * Writes are atomic (temp file + rename) so a crash never leaves half-written JSON.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"
INCOMING_DIR = ROOT / "incoming"

UTC = timezone.utc
IST = ZoneInfo("Asia/Kolkata")

QUEUED, READY, POSTED, REJECTED = "QUEUED", "READY", "POSTED", "REJECTED"
STATUSES = (QUEUED, READY, POSTED, REJECTED)

QUEUE_FILE = DATA_DIR / "publishing_queue.json"
HISTORY_FILE = DATA_DIR / "posted_history.json"
ARCHIVE_FILE = DATA_DIR / "content_archive.json"
STATS_FILE = DATA_DIR / "category_stats.json"
ANALYTICS_FILE = DATA_DIR / "analytics_input.json"


class DataError(RuntimeError):
    """A data/config file is missing, corrupt or inconsistent."""


# --------------------------------------------------------------------------- logging
def get_logger(name: str) -> logging.Logger:
    if not logging.getLogger().handlers:
        logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return logging.getLogger(name)


def gh_annotation(level: str, message: str) -> None:
    """GitHub Actions annotation (notice|warning|error); harmless when run locally."""
    print(f"::{level}::{message}".replace("\n", " "), flush=True)


def append_step_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")


# --------------------------------------------------------------------------- time
def now_utc() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def timedelta_minutes(n: int) -> timedelta:
    return timedelta(minutes=n)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def to_ist(dt: datetime) -> datetime:
    return dt.astimezone(IST)


def fmt_ist(value: str | datetime | None, pattern: str = "%a %d %b %Y, %H:%M IST") -> str:
    if not value:
        return "-"
    dt = parse_iso(value) if isinstance(value, str) else value
    return to_ist(dt).strftime(pattern)


def parse_when(value: str | None) -> datetime:
    """Parse user-entered time. Empty/'now' -> now. 'YYYY-MM-DD HH:MM' (no zone) is read as IST.
    ISO strings with an explicit offset or Z are honoured."""
    value = (value or "").strip()
    if not value or value.lower() == "now":
        return now_utc()
    for pattern in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%d-%m-%Y %H:%M"):
        try:
            return datetime.strptime(value, pattern).replace(tzinfo=IST).astimezone(UTC)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Cannot understand time {value!r}. Use 'YYYY-MM-DD HH:MM' (IST) or now.") from exc
    return (dt if dt.tzinfo else dt.replace(tzinfo=IST)).astimezone(UTC)


# --------------------------------------------------------------------------- file IO
def load_json(path: Path | str, default: Any) -> Any:
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return copy.deepcopy(default)
    try:
        with p.open(encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as exc:
        raise DataError(f"{p.name} is not valid JSON: {exc}") from exc


def save_json(path: Path | str, data: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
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
        raise DataError(f"Missing config file: {p.name}")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise DataError(f"{p.name} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise DataError(f"{p.name} must contain a YAML mapping")
    return data


def load_config() -> dict:
    return {
        "schedule": load_yaml(CONFIG_DIR / "schedule.yml"),
        "categories": load_yaml(CONFIG_DIR / "categories.yml"),
        "rules": load_yaml(CONFIG_DIR / "quality_rules.yml"),
    }


# --------------------------------------------------------------------------- text
_WS = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower().replace("'", " ").replace("\u2019", " ")
    text = re.sub(r"[^\w\s]", " ", text)
    return _WS.sub(" ", text).strip()


def content_hash(body: str) -> str:
    return hashlib.sha256(normalize_text(body).encode("utf-8")).hexdigest()[:16]


def make_post_id(chash: str) -> str:
    return f"GC-{chash[:8].upper()}"


def split_hashtags(text: str) -> tuple[str, list[str]]:
    """Split trailing hashtags from the post body. Returns (body, hashtags)."""
    text = (text or "").strip()
    tags: list[str] = []
    while True:
        m = re.search(r"(?:^|\s)((?:#\w+[ \t]*)+)\s*$", text)
        if not m:
            break
        tags = re.findall(r"#\w+", m.group(1)) + tags
        text = text[:m.start(1)].rstrip()
    return text.strip(), tags


def compose_text(body: str, hashtags: list[str]) -> str:
    """The exact text to paste into X."""
    return body + ("\n\n" + " ".join(hashtags) if hashtags else "")


def resolve_category(value: str | None, categories: dict) -> str | None:
    """Map 'Discipline & Consistency', 'discipline', 'Mental strength' ... to a category id."""
    if not value:
        return None

    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower().replace("&", "and"))

    target = norm(value)
    for cid, cat in categories.items():
        if target in (norm(cid), norm(cat["name"])):
            return cid
    for cid, cat in categories.items():
        if target and (norm(cat["name"]).startswith(target) or target.startswith(norm(cid))):
            return cid
    return None


def guess_category(body: str, categories: dict) -> str | None:
    low = body.lower()
    scored = sorted(((sum(1 for k in c.get("keywords", []) if k.lower() in low), cid)
                     for cid, c in categories.items()), reverse=True)
    return scored[0][1] if scored and scored[0][0] > 0 else None


# --------------------------------------------------------------------------- state
def _empty(kind: str) -> dict:
    base = {"version": 1, "updated_at": None}
    if kind == "stats":
        return {**base, "categories": {}, "recent_categories": [], "recent_styles": []}
    return {**base, "posts": []}


class State:
    """All persistent data. Load, mutate in memory, then save() once."""

    def __init__(self) -> None:
        self.queue = load_json(QUEUE_FILE, _empty("posts"))
        self.history = load_json(HISTORY_FILE, _empty("posts"))
        self.archive = load_json(ARCHIVE_FILE, _empty("posts"))
        self.stats = load_json(STATS_FILE, _empty("stats"))
        for name in ("queue", "history", "archive"):
            if not isinstance(getattr(self, name).get("posts"), list):
                raise DataError(f"{name} file must contain a 'posts' list")

    @property
    def posts(self) -> list[dict]:
        return self.queue["posts"]

    def all_known(self, archive_window: int = 500) -> list[dict]:
        return self.queue["posts"] + self.history["posts"] + self.archive["posts"][-archive_window:]

    def find(self, post_id: str) -> dict | None:
        pid = post_id.strip().upper()
        for p in self.queue["posts"] + self.history["posts"]:
            if p["id"].upper() == pid:
                return p
        return None

    def save(self, categories: dict) -> None:
        stamp = iso(now_utc())
        for part in (self.queue, self.history, self.archive):
            part["updated_at"] = stamp
        self.archive["posts"] = self.archive["posts"][-1000:]
        self.stats = rebuild_stats(self, categories)
        save_json(QUEUE_FILE, self.queue)
        save_json(HISTORY_FILE, self.history)
        save_json(ARCHIVE_FILE, self.archive)
        save_json(STATS_FILE, self.stats)


def rebuild_stats(state: State, categories: dict) -> dict:
    """category_stats.json is always derived from the other files, so it can never drift."""
    cats = {cid: {"name": c["name"], "queued": 0, "ready": 0, "posted": 0, "rejected": 0,
                  "last_selected_at": None, "last_posted_at": None} for cid, c in categories.items()}
    events: list[tuple[str, str, str | None]] = []
    for p in state.queue["posts"] + state.history["posts"]:
        c = cats.get(p.get("category"))
        if c is None:
            continue
        if p["status"] == QUEUED:
            c["queued"] += 1
        elif p["status"] == READY:
            c["ready"] += 1
        elif p["status"] == POSTED:
            c["posted"] += 1
            if not c["last_posted_at"] or p.get("posted_at", "") > c["last_posted_at"]:
                c["last_posted_at"] = p.get("posted_at")
        sel = p.get("ready_at")
        if sel:
            events.append((sel, p["category"], p.get("style")))
            if not c["last_selected_at"] or sel > c["last_selected_at"]:
                c["last_selected_at"] = sel
    for p in state.archive["posts"]:
        c = cats.get(p.get("category"))
        if c is not None:
            c["rejected"] += 1
    events.sort()
    return {"version": 1, "updated_at": iso(now_utc()), "categories": cats,
            "recent_categories": [e[1] for e in events[-12:]],
            "recent_styles": [e[2] for e in events[-12:] if e[2]]}
