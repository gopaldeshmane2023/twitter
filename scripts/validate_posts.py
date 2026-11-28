"""Validate config and data files. Exit code 1 if any ERROR is found (warnings do not fail).

Checks: JSON/YAML syntax, required fields, status/field consistency, unique ids, content-hash
integrity, categories/styles, hashtag limits, timestamps (timezone-aware), duplicate or
near-duplicate posts, and READY posts that look stale.

Usage:  python scripts/validate_posts.py
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import duplicate_detector, quality_filter, utils

REQUIRED = ("id", "text", "category", "hashtags", "created_at", "scheduled_at", "status",
            "quality_score", "content_hash", "posted_at")


def check_timestamp(value, label, errors):
    if value is None:
        return
    try:
        utils.parse_iso(value)
    except (ValueError, TypeError):
        errors.append(f"{label}: invalid timestamp {value!r} (use UTC like 2026-11-27T13:30:00Z)")


def validate(state: utils.State, ctx: dict) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    cats = ctx["categories"]["categories"]
    rules = ctx["rules"]
    styles = set(rules["styles"])
    generic = ctx["categories"].get("generic_hashtags", [])
    expected = {"queue": {utils.QUEUED, utils.READY}, "history": {utils.POSTED}, "archive": {utils.REJECTED}}
    seen_ids: dict[str, str] = {}
    all_posts: list[tuple[str, dict]] = []

    for part, allowed in expected.items():
        for p in getattr(state, part)["posts"]:
            all_posts.append((part, p))
            pid = p.get("id", "<no id>")
            label = f"{part}:{pid}"
            missing = [k for k in REQUIRED if k not in p]
            if missing and part != "archive":
                errors.append(f"{label}: missing fields {missing}")
            if pid in seen_ids and part != "archive":
                errors.append(f"{label}: duplicate id (also in {seen_ids[pid]})")
            seen_ids.setdefault(pid, part)
            if p.get("status") not in utils.STATUSES:
                errors.append(f"{label}: invalid status {p.get('status')!r}")
            elif p["status"] not in allowed:
                errors.append(f"{label}: status {p['status']} does not belong in the {part} file")
            if p.get("category") not in cats and not (part == "archive" and p.get("category") is None):
                errors.append(f"{label}: unknown category {p.get('category')!r}")
            if p.get("style") and p["style"] not in styles:
                errors.append(f"{label}: unknown style {p['style']!r}")
            body = p.get("text", "")
            if body and p.get("content_hash") and utils.content_hash(body) != p["content_hash"]:
                errors.append(f"{label}: content_hash does not match text (text edited by hand? run import again)")
            if not isinstance(p.get("hashtags", []), list):
                errors.append(f"{label}: hashtags must be a list")
            for key in ("created_at", "scheduled_at", "posted_at", "ready_at"):
                check_timestamp(p.get(key), f"{label}.{key}", errors)
            if p.get("status") == utils.POSTED and not p.get("posted_at"):
                errors.append(f"{label}: POSTED without posted_at")
            if p.get("status") in (utils.QUEUED, utils.READY) and p.get("posted_at"):
                errors.append(f"{label}: {p['status']} but has posted_at")
            if p.get("status") == utils.READY and not p.get("slot_id"):
                errors.append(f"{label}: READY without slot_id")
            if part == "queue" and body:
                v = quality_filter.evaluate({**p, "_generic_hashtags": generic}, rules, cats)
                if not v.ok:
                    warnings.append(f"{label}: no longer passes quality rules: {'; '.join(v.reasons)}")

    # duplicates among live content (queue + history)
    live = [p for part, p in all_posts if part in ("queue", "history") and p.get("text")]
    for i, p in enumerate(live):
        hit = duplicate_detector.find_duplicate(p["text"], live[:i], rules)
        if hit:
            errors.append(f"{p.get('id')}: {hit[1]}")

    slots = {}
    for part, p in all_posts:
        if part != "archive" and p.get("slot_id"):
            if p["slot_id"] in slots and slots[p["slot_id"]] != p.get("id"):
                errors.append(f"slot {p['slot_id']} assigned to two posts ({slots[p['slot_id']]}, {p.get('id')})")
            slots[p["slot_id"]] = p.get("id")

    now = utils.now_utc()
    for p in state.posts:
        if p.get("status") == utils.READY and p.get("ready_at"):
            age_h = (now - utils.parse_iso(p["ready_at"])).total_seconds() / 3600
            if age_h > 36:
                warnings.append(f"queue:{p['id']}: READY for {age_h:.0f}h - publish & confirm it, or retry/reject")
    queued = sum(1 for p in state.posts if p.get("status") == utils.QUEUED)
    if queued < int(ctx["schedule"]["selection"].get("low_queue_threshold", 9)):
        warnings.append(f"only {queued} QUEUED posts left")
    return errors, warnings


def main() -> int:
    try:
        ctx = utils.load_config()
        state = utils.State()
        for f in (utils.ANALYTICS_FILE,):
            utils.load_json(f, {})
        for slot in ctx["schedule"]["slots"]:
            h, m = slot["time"].split(":")
            assert 0 <= int(h) < 24 and 0 <= int(m) < 60
    except (utils.DataError, AssertionError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}")
        utils.gh_annotation("error", str(exc))
        return 1
    errors, warnings = validate(state, ctx)
    for w in warnings:
        print(f"WARNING: {w}")
        utils.gh_annotation("warning", w)
    for e in errors:
        print(f"ERROR: {e}")
        utils.gh_annotation("error", e)
    queued = sum(1 for p in state.posts if p.get("status") == utils.QUEUED)
    print(f"\nChecked {len(state.posts)} queue, {len(state.history['posts'])} history, "
          f"{len(state.archive['posts'])} archive posts ({queued} QUEUED): "
          f"{len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
