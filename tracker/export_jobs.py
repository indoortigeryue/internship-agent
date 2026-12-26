#!/usr/bin/env python3
"""Export the jobs still worth applying to, for another agent (e.g. an auto-apply tool)
or a quick human scan.

    python3 export_jobs.py          # -> exports/jobs.json and exports/jobs.md

Only jobs still open in the pipeline are exported: status "shown" (not applied, not
skipped, not dropped by verification), with an apply link. Highest score first.
Runs as the last step of run_daily.sh, so the files always match today's dashboard.
"""

import json
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "exports"


def load(name, default):
    p = ROOT / "data" / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def verification(v):
    """What we know about eligibility, in one small object an agent can branch on."""
    if not v:
        return {"status": "not_checked"}
    if v.get("verdict") in ("blocked", "unknown"):
        return {"status": "unverified", "reason": "job page could not be read; check the posting yourself"}
    out = {"status": "verified", "engine": v.get("engine") or "regex"}
    if v.get("manual"):
        out["engine"] = "manual"
    return out


def main():
    profile = json.loads((ROOT / "profile.json").read_text(encoding="utf-8"))
    must, worth = profile["buckets"]["must_apply"], profile["buckets"]["worth_applying"]
    jobs = load("jobs.json", [])
    seen = load("seen.json", {})
    ver = load("verified.json", {})

    rows = []
    for j in jobs:
        if seen.get(j["key"], {}).get("status", j["status"]) != "shown" or not j.get("url"):
            continue
        v = ver.get(j["url"], {})
        flags = []
        if v.get("flag"):
            flags.append(v["flag"].replace("soft_", ""))
        if j.get("itar_risk"):
            flags.append("aerospace/defense: check export-control terms")
        if j.get("repost_suspect"):
            flags.append("possible repost")
        rows.append({
            "company": j["company"],
            "title": v.get("real_title") or j["role"],
            "listed_title": j["role"],
            "apply_url": j["url"],
            "location": j["location"],
            "score": j["score"],
            "priority": "must_apply" if j["score"] >= must else ("worth_applying" if j["score"] >= worth else "other"),
            "posted_days_ago": j.get("age_days"),
            "first_seen": seen.get(j["key"], {}).get("first_seen"),
            "salary": j.get("salary") or j.get("pay_range") or None,
            "grad_window_fits": j.get("grad") == "fit",
            "eligibility": verification(v),
            "flags": flags,
            "why": j.get("why", [])[:4],
            "source": ",".join(j.get("sources") or [j.get("source", "")]),
            "key": j["key"],
        })
    rows.sort(key=lambda r: -r["score"])

    OUT.mkdir(exist_ok=True)
    meta = {"generated_at": datetime.now().isoformat(timespec="seconds"), "count": len(rows),
            "by_priority": {p: sum(r["priority"] == p for r in rows) for p in ("must_apply", "worth_applying", "other")},
            "notes": "Open jobs only (not applied, not skipped, not dropped). eligibility.status 'unverified' "
                     "means the posting could not be read; confirm sponsorship before applying. After applying, "
                     "mark it with: python3 tracker/tracker.py --applied \"<company>\""}
    (OUT / "jobs.json").write_text(json.dumps({**meta, "jobs": rows}, ensure_ascii=False, indent=1), encoding="utf-8")

    def cell(s):
        return str(s).replace("|", "/").replace("\n", " ")
    md = [f"# Jobs to apply · {date.today()}", "",
          f"{len(rows)} open jobs: {meta['by_priority']['must_apply']} must apply, "
          f"{meta['by_priority']['worth_applying']} worth applying, {meta['by_priority']['other']} other. "
          "✓ = eligibility verified, ? = page unreadable (check sponsorship yourself).", "",
          "| # | Score | Company | Title | Location | ✓ | Notes | Apply |", "|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        notes = ", ".join((["grad window fits"] if r["grad_window_fits"] else []) + r["flags"])
        md.append(f"| {i} | {r['score']} | {cell(r['company'])} | {cell(r['title'])[:70]} | {cell(r['location'])[:40]} | "
                  f"{'✓' if r['eligibility']['status'] == 'verified' else '?'} | {cell(notes)} | [link]({r['apply_url']}) |")
    (OUT / "jobs.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"Exported {len(rows)} jobs -> {OUT / 'jobs.json'}, {OUT / 'jobs.md'}")


if __name__ == "__main__":
    main()
