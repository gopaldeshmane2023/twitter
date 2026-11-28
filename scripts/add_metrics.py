"""Record X analytics numbers that YOU read from X (this project never calls the X API).

  python scripts/add_metrics.py --post-id GC-1A2B3C4D --impressions 1200 --likes 34 --reposts 5 --replies 3
  python scripts/add_metrics.py --profile-visits 80 --followers-gained 6          # account-level, for today (IST)

Entering a post again adds a newer snapshot; reports use the latest snapshot per post.
Stored in data/analytics_input.json.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import utils

FIELDS = ("impressions", "likes", "reposts", "replies", "profile_visits", "followers_gained")


def add_entry(store: dict, state: utils.State, post_id: str | None, values: dict, when=None) -> str:
    clean = {k: int(v) for k, v in values.items() if v not in (None, "")}
    if any(v < 0 for k, v in clean.items() if k != "followers_gained"):
        raise ValueError("Metric values cannot be negative.")
    if not clean:
        raise ValueError("Provide at least one metric.")
    entry = {"recorded_at": utils.iso(when or utils.now_utc()), **clean}
    if post_id:
        post = next((p for p in state.history["posts"] if p["id"].upper().startswith(post_id.upper())), None)
        if post is None:
            raise ValueError(f"{post_id!r} is not a POSTED post. Confirm it as POSTED first.")
        entry["post_id"] = post["id"]
    else:
        entry["post_id"] = None
        entry["date"] = utils.to_ist(when or utils.now_utc()).date().isoformat()
    store["entries"].append(entry)
    return f"Recorded metrics for {entry['post_id'] or 'account (' + entry['date'] + ')'}: {clean}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--post-id", default="")
    for f in FIELDS:
        ap.add_argument("--" + f.replace("_", "-"), default="")
    args = ap.parse_args()
    try:
        store = utils.load_json(utils.ANALYTICS_FILE, {"version": 1, "entries": []})
        state = utils.State()
        values = {f: getattr(args, f) for f in FIELDS}
        msg = add_entry(store, state, args.post_id or None, values)
        utils.save_json(utils.ANALYTICS_FILE, store)
    except (ValueError, utils.DataError) as exc:
        print(f"ERROR: {exc}")
        utils.gh_annotation("error", str(exc))
        return 1
    print(msg)
    utils.append_step_summary(f"**{msg}**")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
