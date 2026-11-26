"""Publishing orchestrator: one run == at most one post for one schedule slot.

Flow: resolve slot -> idempotency check -> pick a valid queued post (refilling the
queue from reserve or by generating candidates if needed) -> final quality check ->
publish -> record everything.  Slot states recorded in posted_history.json:

  in_progress | published | uncertain | skipped | failed

published / uncertain / skipped / in_progress block a re-run of the same slot
(so a rerun can never double-post). A definitively `failed` slot may be re-run.

Usage:  python -m scripts.scheduler [--slot auto|morning|afternoon|evening]
                                    [--dry-run] [--force-new-slot]
(also configurable through MH_SLOT, MH_DRY_RUN, MH_FORCE env vars)
"""
from __future__ import annotations

import argparse
import copy
import os
import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from scripts import generate_posts, publish_x, quality_filter, utils

log = utils.get_logger("scheduler")
BLOCKING = {"published", "uncertain", "skipped", "in_progress"}


# --------------------------------------------------------------------------- slots
def resolve_slot(cfg: dict, now: datetime, override: str | None = None, force_new: bool = False) -> dict | None:
    tz = ZoneInfo(cfg.get("timezone", "Asia/Kolkata"))
    local = now.astimezone(tz)
    slots = cfg["slots"]
    if force_new:
        name = override if override and override != "auto" else "manual"
        return {"slot_id": f"manual-{now.strftime('%Y%m%dT%H%M%S')}", "slot": name,
                "scheduled_for": utils.iso(now), "manual": True}
    if override and override != "auto":
        match = next((s for s in slots if s["id"] == override), None)
        if not match:
            raise ValueError(f"unknown slot {override!r}; choose from {[s['id'] for s in slots]}")
        return {"slot_id": f"{local.date().isoformat()}-{override}", "slot": override,
                "scheduled_for": utils.iso(now), "manual": True}
    window = timedelta(minutes=int(cfg.get("catch_up_window_minutes", 150)))
    early_tolerance = timedelta(minutes=5)
    best = None
    for offset in (0, -1):
        day = local.date() + timedelta(days=offset)
        for s in slots:
            hour, minute = (int(x) for x in s["time"].split(":"))
            scheduled = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
            delta = local - scheduled
            if -early_tolerance <= delta <= window and (best is None or scheduled > best[0]):
                best = (scheduled, s, day)
    if not best:
        return None
    scheduled, s, day = best
    return {"slot_id": f"{day.isoformat()}-{s['id']}", "slot": s["id"],
            "scheduled_for": utils.iso(scheduled), "manual": False}


# --------------------------------------------------------------------------- state
def load_state() -> dict:
    d = utils.DATA_DIR
    return {
        "collected": utils.load_json(d / "collected_content.json", {"ideas": []}),
        "generated": utils.load_json(d / "generated_posts.json", {"version": 1, "candidates": []}),
        "queue": utils.load_json(d / "publishing_queue.json", {"version": 1, "queue": []}),
        "history": utils.load_json(d / "posted_history.json", {"version": 1, "posts": [], "slots": {}, "attempts": []}),
    }


def save_state(state: dict) -> None:
    d = utils.DATA_DIR
    utils.save_json(d / "generated_posts.json", state["generated"])
    utils.save_json(d / "publishing_queue.json", state["queue"])
    utils.save_json(d / "posted_history.json", state["history"])


def prune_state(state: dict, retention: dict, now: datetime) -> None:
    def older(ts: str | None, days: int) -> bool:
        return bool(ts) and utils.parse_iso(ts) < now - timedelta(days=days)

    h = state["history"]
    keep_days = max(90, int(retention.get("history_days", 365)))  # never below the 90-day minimum
    h["posts"] = [p for p in h["posts"] if not older(p.get("published_at") or p.get("created_at"), keep_days)]
    a_days = int(retention.get("attempts_days", 120))
    h["attempts"] = [a for a in h["attempts"] if not older(a.get("at"), a_days)]
    h["slots"] = {k: v for k, v in h["slots"].items() if not older(v.get("at"), a_days)}
    res_days, rej_days = int(retention.get("reserve_days", 30)), int(retention.get("rejected_days", 14))
    kept = []
    for c in state["generated"]["candidates"]:
        st, ts = c.get("status"), c.get("created_at")
        if st == "reserve" and older(ts, res_days):
            continue
        if st in ("rejected", "published", "uncertain") and older(ts, rej_days):
            continue
        kept.append(c)
    state["generated"]["candidates"] = kept[-300:]


def _upsert_generated(state: dict, post: dict, status: str, **extra) -> None:
    post["status"] = status
    post.update(extra)
    cands = state["generated"]["candidates"]
    for i, c in enumerate(cands):
        if c.get("id") == post["id"]:
            cands[i] = copy.deepcopy(post)
            return
    cands.append(copy.deepcopy(post))


# --------------------------------------------------------------------------- selecting a post
class Ctx:
    def __init__(self, sched: dict, cat_cfg: dict):
        gen = sched.get("generation", {})
        self.cat_cfg = cat_cfg
        self.quality = sched.get("quality", {})
        self.n_candidates = int(gen.get("candidates_per_cycle", 5))
        self.n_select = int(gen.get("select_per_cycle", 3))
        self.max_gen = int(gen.get("max_generation_attempts_per_slot", 2))
        self.max_publish = int(gen.get("max_publish_attempts_per_slot", 2))
        self.rng = random.Random()


def _recheck(state: dict, ctx: Ctx, post: dict, others: list[dict]):
    return quality_filter.evaluate(post, history=state["history"]["posts"], queue=others,
                                   ideas=state["collected"].get("ideas", []), cat_cfg=ctx.cat_cfg,
                                   settings=ctx.quality)


def _pop_valid_from_queue(state: dict, ctx: Ctx, notes: list[str]) -> dict | None:
    queue = state["queue"]["queue"]
    queue.sort(key=lambda p: p.get("score", 0), reverse=True)
    while queue:
        post = queue[0]
        verdict = _recheck(state, ctx, post, [q for q in queue if q is not post])
        if verdict.ok:
            return post
        queue.pop(0)
        notes.append(f"queued post {post['id']} rejected on re-check: {'; '.join(verdict.reasons)}")
        _upsert_generated(state, post, "rejected", rejection=verdict.reasons)
    return None


def _refill_from_reserve(state: dict, ctx: Ctx) -> int:
    reserve = [c for c in state["generated"]["candidates"] if c.get("status") == "reserve"]
    reserve.sort(key=lambda c: c.get("score", 0), reverse=True)
    moved = 0
    for post in reserve[: ctx.n_select]:
        state["queue"]["queue"].append(copy.deepcopy(post))
        _upsert_generated(state, post, "queued")
        moved += 1
    return moved


def _generate_into_queue(state: dict, ctx: Ctx, notes: list[str]) -> int:
    cands = generate_posts.generate_candidates(
        n=ctx.n_candidates, ideas=state["collected"].get("ideas", []), cat_cfg=ctx.cat_cfg,
        recent_posts=state["history"]["posts"], settings=ctx.quality, rng=ctx.rng)
    accepted, rejected = quality_filter.filter_and_rank(
        cands, history=state["history"]["posts"], queue=state["queue"]["queue"],
        ideas=state["collected"].get("ideas", []), cat_cfg=ctx.cat_cfg, settings=ctx.quality)
    for post in rejected:
        _upsert_generated(state, post, "rejected", rejection=post["quality"]["reasons"])
        notes.append(f"candidate {post['id']} rejected: {'; '.join(post['quality']['reasons'])}")
    for i, post in enumerate(accepted):
        if i < ctx.n_select:
            state["queue"]["queue"].append(copy.deepcopy(post))
            _upsert_generated(state, post, "queued")
        else:
            _upsert_generated(state, post, "reserve")
    log.info("generation cycle", extra={"accepted": len(accepted), "rejected": len(rejected),
                                        "queued": min(len(accepted), ctx.n_select)})
    return min(len(accepted), ctx.n_select)


def find_post(state: dict, ctx: Ctx, notes: list[str]) -> dict | None:
    gen_calls = 0
    while True:
        post = _pop_valid_from_queue(state, ctx, notes)
        if post:
            return post
        if _refill_from_reserve(state, ctx):
            continue
        if gen_calls >= ctx.max_gen:
            return None
        gen_calls += 1
        _generate_into_queue(state, ctx, notes)


# --------------------------------------------------------------------------- recording
def _attempt(state: dict, slot: dict, post: dict | None, outcome: str, now: datetime, **extra) -> None:
    state["history"]["attempts"].append({
        "slot_id": slot["slot_id"], "post_id": post["id"] if post else None, "outcome": outcome,
        "at": utils.iso(now), **{k: v for k, v in extra.items() if v is not None}})


def _set_slot(state: dict, slot: dict, status: str, now: datetime, **extra) -> None:
    state["history"]["slots"][slot["slot_id"]] = {
        "status": status, "slot": slot["slot"], "scheduled_for": slot["scheduled_for"],
        "at": utils.iso(now), **{k: v for k, v in extra.items() if v is not None}}


def _remove_from_queue(state: dict, post: dict) -> None:
    state["queue"]["queue"] = [q for q in state["queue"]["queue"] if q.get("id") != post["id"]]


def _history_entry(post: dict, slot: dict, result: publish_x.PublishResult) -> dict:
    return {"id": post["id"], "slot_id": slot["slot_id"], "text": post["text"], "body": post["body"],
            "hashtags": post["hashtags"], "category": post["category"], "source_ids": post.get("source_ids", []),
            "score": post.get("score"), "tweet_id": result.tweet_id, "status": result.status,
            "published_at": result.published_at or utils.iso(utils.utcnow()), "created_at": post.get("created_at")}


# --------------------------------------------------------------------------- main run
def run(*, dry_run: bool = False, slot_override: str | None = None, force_new: bool = False) -> int:
    now = utils.utcnow()
    sched = utils.load_yaml(utils.CONFIG_DIR / "schedule.yml")
    cat_cfg = utils.load_yaml(utils.CONFIG_DIR / "categories.yml")
    ctx = Ctx(sched, cat_cfg)
    slot = resolve_slot(sched, now, slot_override, force_new)
    if slot is None:
        log.info("no schedule slot is active right now; nothing to do "
                 "(use a manual run with a slot or force_new_slot to post anyway)")
        return 0
    state = load_state()
    sid = slot["slot_id"]
    previous = state["history"]["slots"].get(sid)
    if previous and previous.get("status") in BLOCKING:
        log.info("slot already handled; not publishing again", extra={"slot_id": sid, "status": previous["status"]})
        utils.append_step_summary(f"Slot `{sid}` already handled (`{previous['status']}`) - nothing published.")
        return 0
    prune_state(state, sched.get("retention", {}), now)
    log.info("slot resolved", extra={"slot_id": sid, "dry_run": dry_run})

    notes: list[str] = []
    attempts = 0
    last_error: str | None = None
    while attempts < ctx.max_publish:
        try:
            post = find_post(state, ctx, notes)
        except (generate_posts.AIError, utils.ConfigError) as exc:
            last_error = f"content generation failed: {exc}"
            log.error(last_error)
            if not dry_run:
                _set_slot(state, slot, "failed", now, error=last_error)
                _attempt(state, slot, None, "failed", now, error=last_error)
                save_state(state)
            utils.gh_annotation("error", last_error)
            return 1

        if post is None:
            reason = "; ".join(notes[-6:]) or "no candidate available"
            log.warning("no post passed quality checks; slot skipped", extra={"slot_id": sid, "reasons": reason})
            utils.gh_annotation("warning", f"Slot {sid} skipped: no post passed quality checks")
            if not dry_run:
                _set_slot(state, slot, "skipped", now, reason=reason[:1000])
                _attempt(state, slot, None, "skipped", now, error=reason[:1000])
                save_state(state)
            utils.append_step_summary(f"Slot `{sid}` skipped - no post passed quality checks.")
            return 0

        if dry_run:
            log.info("DRY RUN - would publish", extra={"slot_id": sid, "category": post["category"]})
            print("\n----- DRY RUN: this post would be published -----\n" + post["text"] + "\n-------------------------------------------")
            utils.append_step_summary(f"**Dry run** for `{sid}`:\n\n```\n{post['text']}\n```")
            return 0

        attempts += 1
        _set_slot(state, slot, "in_progress", now, post_id=post["id"])  # write-ahead marker
        save_state(state)
        result = publish_x.publish_text(post["text"])
        done = utils.utcnow()

        if result.status == "published":
            entry = _history_entry(post, slot, result)
            state["history"]["posts"].append(entry)
            _remove_from_queue(state, post)
            _upsert_generated(state, post, "published", tweet_id=result.tweet_id)
            _set_slot(state, slot, "published", done, post_id=post["id"], tweet_id=result.tweet_id)
            _attempt(state, slot, post, "published", done, tweet_id=result.tweet_id, http_status=result.http_status)
            save_state(state)
            log.info("published", extra={"slot_id": sid, "tweet_id": result.tweet_id})
            utils.append_step_summary(f"Published `{sid}` - tweet id `{result.tweet_id}`")
            return 0

        if result.status == "uncertain":
            # Keep the text in history so it can never be re-posted; never retry blindly.
            state["history"]["posts"].append(_history_entry(post, slot, result))
            _remove_from_queue(state, post)
            _upsert_generated(state, post, "uncertain")
            _set_slot(state, slot, "uncertain", done, post_id=post["id"], error=result.error)
            _attempt(state, slot, post, "uncertain", done, http_status=result.http_status, error=result.error)
            save_state(state)
            msg = f"Slot {sid}: publish status UNCERTAIN ({result.error}). Check the X account manually."
            log.error(msg)
            utils.gh_annotation("error", msg)
            return 1

        # definitive failure
        _attempt(state, slot, post, "failed", done, http_status=result.http_status,
                 error_kind=result.error_kind, error=result.error)
        last_error = f"{result.error_kind}: {result.error}"
        log.error("publish failed", extra={"slot_id": sid, "kind": result.error_kind, "error": result.error})
        if result.error_kind in publish_x.POST_SPECIFIC_KINDS:
            _remove_from_queue(state, post)
            _upsert_generated(state, post, "rejected", rejection=[f"X rejected: {result.error}"])
            _set_slot(state, slot, "failed", done, post_id=post["id"], error=last_error)
            save_state(state)
            continue  # try another post (bounded by max_publish_attempts_per_slot)
        _set_slot(state, slot, "failed", done, post_id=post["id"], error=last_error)  # post stays queued
        save_state(state)
        utils.gh_annotation("error", f"Slot {sid} failed: {last_error}")
        return 1

    utils.gh_annotation("error", f"Slot {sid} failed: {last_error}")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--slot", default=os.environ.get("MH_SLOT", "auto"))
    ap.add_argument("--dry-run", action="store_true", default=os.environ.get("MH_DRY_RUN", "").lower() == "true")
    ap.add_argument("--force-new-slot", action="store_true", default=os.environ.get("MH_FORCE", "").lower() == "true")
    args = ap.parse_args()
    try:
        return run(dry_run=args.dry_run, slot_override=args.slot, force_new=args.force_new_slot)
    except (utils.DataError, ValueError) as exc:
        log.error("fatal configuration/data error", extra={"error": str(exc)})
        utils.gh_annotation("error", str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
