"""Select the next unused post for a schedule slot and mark it READY (never POSTED).

Safety properties
  * Idempotent per slot: a slot (e.g. 2026-11-27-evening) is assigned at most once, so reruns
    and duplicate cron firings do nothing.
  * Late or missed runs are safe: a run attributes itself to the most recent slot whose time has
    passed; no post is ever lost and nothing is ever marked POSTED here.
  * READY posts stay READY until YOU confirm them (mark_posted.py / confirm workflow), so they
    can never be selected twice. Selection pauses when too many READY posts are unconfirmed.

Usage:  python scripts/select_daily_posts.py [--slot auto|next|morning|afternoon|evening] [--force]
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import utils

log = utils.get_logger("select_daily_posts")


# --------------------------------------------------------------------------- slots
def _slot_time(day, slot: dict) -> datetime:
    hour, minute = (int(x) for x in slot["time"].split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=utils.IST)


def resolve_slot(schedule: dict, now: datetime, override: str | None = None) -> dict:
    slots = schedule["slots"]
    local = utils.to_ist(now)
    early = timedelta(minutes=int(schedule["selection"].get("early_tolerance_minutes", 5)))
    late_after = timedelta(minutes=int(schedule["selection"].get("late_flag_minutes", 150)))
    choice = (override or "auto").lower()
    candidates = [(_slot_time(local.date() + timedelta(days=d), s), s) for d in (-1, 0, 1) for s in slots]
    candidates.sort(key=lambda x: x[0])

    if choice == "next":
        sched, slot = next((c for c in candidates if c[0] > local), candidates[-1])
    elif choice != "auto":
        match = [s for s in slots if s["id"] == choice]
        if not match:
            raise ValueError(f"Unknown slot {choice!r}; choose from {[s['id'] for s in slots]}")
        sched, slot = _slot_time(local.date(), match[0]), match[0]
    else:
        passed = [c for c in candidates if c[0] <= local + early]
        sched, slot = passed[-1]
    return {"slot_id": f"{sched.date().isoformat()}-{slot['id']}", "slot": slot["id"],
            "scheduled_at": utils.iso(sched), "late": (local - sched) > late_after}


# --------------------------------------------------------------------------- scoring
def pick_score(post: dict, state: utils.State, ctx: dict, slot: dict) -> float:
    sel = ctx["schedule"]["selection"]
    cats = ctx["categories"]["categories"]
    recent = list(state.stats.get("recent_categories", []))
    recent_styles = list(state.stats.get("recent_styles", []))
    weights = {cid: float(c.get("weight", 1)) for cid, c in cats.items()}
    total_w = sum(weights.values()) or 1.0
    cid = post["category"]
    score = float(post.get("quality_score", 0))

    window = recent[-int(sel.get("recent_category_window", 6)):]
    if cid in window:
        score -= sel.get("recent_category_penalty", 25)
    if recent and recent[-1] == cid:
        score -= sel.get("previous_category_penalty", 60)
    if recent_styles and post.get("style") == recent_styles[-1]:
        score -= sel.get("previous_style_penalty", 8)

    day = slot["slot_id"][:10]
    same_day = [p for p in state.posts + state.history["posts"]
                if p.get("slot_id", "").startswith(day) and p.get("category") == cid]
    if same_day:
        score -= sel.get("same_day_category_penalty", 40)

    target = weights.get(cid, 1.0) / total_w
    actual = (recent[-12:].count(cid) / max(1, len(recent[-12:]))) if recent else 0.0
    balance = max(-1.0, min(1.0, (target - actual) / target))
    score += float(sel.get("balance_bonus_max", 20)) * balance
    return score


def select_for_slot(state: utils.State, ctx: dict, slot: dict, force: bool = False) -> tuple[dict | None, str]:
    sel = ctx["schedule"]["selection"]
    sid = slot["slot_id"]
    for p in state.posts + state.history["posts"]:
        if p.get("slot_id") == sid:
            return None, f"slot {sid} already has post {p['id']} ({p['status']}); nothing to do"
    pending = [p for p in state.posts if p["status"] == utils.READY]
    cap = int(sel.get("max_pending_ready", 3))
    if len(pending) >= cap and not force:
        return None, (f"{len(pending)} READY posts are still unconfirmed (limit {cap}). "
                      "Publish and confirm them, or reject/retry them, then run again")
    slot_dt = utils.parse_iso(slot["scheduled_at"])
    early = timedelta(minutes=int(sel.get("early_tolerance_minutes", 5)))
    eligible = []
    for p in state.posts:
        if p["status"] != utils.QUEUED:
            continue
        pinned = bool(p.get("scheduled_at")) and utils.parse_iso(p["scheduled_at"]) <= slot_dt + early
        if p.get("scheduled_at") and not pinned:
            continue  # reserved for a later time
        eligible.append((pick_score(p, state, ctx, slot) + (1000 if pinned else 0), p))
    if not eligible:
        return None, "QUEUE EMPTY: no QUEUED post is available. Import more posts"
    eligible.sort(key=lambda x: (-x[0], x[1]["created_at"], x[1]["id"]))
    best_score, post = eligible[0]
    post.update(status=utils.READY, slot_id=sid, scheduled_at=slot["scheduled_at"],
                ready_at=utils.iso(utils.now_utc()), late=slot["late"])
    return post, f"selected {post['id']} for slot {sid} (selection score {best_score:.0f})"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--slot", default=os.environ.get("SLOT", "auto"))
    ap.add_argument("--force", action="store_true", default=os.environ.get("FORCE", "").lower() == "true",
                    help="ignore the pending-READY limit")
    args = ap.parse_args()
    try:
        ctx = utils.load_config()
        slot = resolve_slot(ctx["schedule"], utils.now_utc(), args.slot)
        state = utils.State()
        post, message = select_for_slot(state, ctx, slot, args.force)
        log.info(message)
        if post:
            state.save(ctx["categories"]["categories"])
        elif "QUEUE EMPTY" in message or "unconfirmed" in message:
            utils.gh_annotation("warning", message)
        queued = sum(1 for p in state.posts if p["status"] == utils.QUEUED)
        if queued < int(ctx["schedule"]["selection"].get("low_queue_threshold", 9)):
            utils.gh_annotation("warning", f"Only {queued} QUEUED posts left - import more soon")
    except (utils.DataError, ValueError) as exc:
        log.error("%s", exc)
        utils.gh_annotation("error", str(exc))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
