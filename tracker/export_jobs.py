#!/usr/bin/env python3
"""Export the jobs still worth applying to, plus everything already applied to, for
another agent (e.g. an auto-apply tool) or a quick human scan.

    python3 export_jobs.py          # -> exports/jobs.json, jobs.md, applied.json, applied.md

applied.* is converted from the application-log spreadsheet (profile.application_log);
the spreadsheet itself is only read, never modified.

Only jobs still open in the pipeline are exported: status "shown" (not applied, not
skipped, not dropped by verification), with an apply link. Highest score first.
Runs as the last step of run_daily.sh, so the files always match today's dashboard.
"""

import json
import re
import shutil
from datetime import date, datetime
from pathlib import Path

import import_applied as ia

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


# ---------------------------------------------------------------- applied jobs

def infer_years(month_days, today):
    """'11.11'-style dates carry no year. Rows are logged in order, so walk back from the
    last row (which can't be in the future): a month jump of more than 6 going backwards
    (e.g. 1 -> 12) is a year boundary. Small reorderings (an October row logged among
    November ones) are left alone."""
    years, year, nxt = [None] * len(month_days), None, None
    for i in range(len(month_days) - 1, -1, -1):
        if month_days[i] is None:
            continue
        mo = month_days[i][0]
        if year is None:
            year = today.year if mo <= today.month else today.year - 1
        elif mo > nxt + 6:
            year -= 1
        years[i], nxt = year, mo
    return years


def cell(row, ci, *names):
    for n in names:
        if n in ci and ci[n] < len(row):
            return row[ci[n]].strip()
    return ""


KNOWN = {"company name", "title", "application date", "location", "onsite/remote/hybrid", "salary range",
         "application method", "notes", "jd", "oa", "oa date", "1st interview", "2nd interview"}


def applied_rows(path, sheet, track, today):
    rows = [r for r in ia.read_sheet(path, sheet) if any(c.strip() for c in r)]
    if not rows:
        return []
    ci = {h.strip().lower(): i for i, h in enumerate(rows[0])}
    rows = rows[1:]
    raw = [cell(r, ci, "application date") for r in rows]
    md = [(int(m.group(1)), int(m.group(2))) if (m := re.fullmatch(r"(\d{1,2})[./](\d{1,2})", v)) else None for v in raw]
    years = infer_years(md, today)
    out = []
    for r, v, m, y in zip(rows, raw, md, years):
        if m:
            try:
                d = date(y, *m)
            except ValueError:
                d = None
        else:
            d = ia.parse_app_date(v, today)
        notes = cell(r, ci, "notes")
        url = re.search(r"https?://\S+", notes)
        oa = cell(r, ci, "oa")
        interviews = [x for x in (cell(r, ci, "1st interview"), cell(r, ci, "2nd interview")) if x]
        out.append({
            "company": cell(r, ci, "company name"),
            "title": cell(r, ci, "title"),
            "applied_date": d.isoformat() if d else None,
            "status": "interview" if interviews else ("oa" if oa else "applied"),
            "interviews": len(interviews),
            "location": cell(r, ci, "location") or None,
            "work_mode": cell(r, ci, "onsite/remote/hybrid") or None,
            "salary": cell(r, ci, "salary range") or None,
            "method": cell(r, ci, "application method") or None,
            "apply_url": url.group(0) if url else None,
            "notes": notes or None,
            # OA / interview columns verbatim (dates, interviewers, how it went)
            "oa": oa or None,
            "oa_date": cell(r, ci, "oa date") or None,
            "interview_1": cell(r, ci, "1st interview") or None,
            "interview_2": cell(r, ci, "2nd interview") or None,
            # any other column in the sheet, so nothing logged there is lost
            "extra": {h: r[i].strip() for h, i in ci.items()
                      if h not in KNOWN and h and i < len(r) and r[i].strip()} or None,
            "track": track,
            # full JD as pasted into the log: postings get taken down, and an interview
            # invite can come months later
            "jd": cell(r, ci, "jd") or None,
        })
    return out


def export_applied(profile):
    log = profile.get("application_log")
    if not log:
        return
    path = (ROOT / Path(log["path"]).expanduser()).resolve()
    if not path.exists():
        print(f"no application log at {path}, skipping applied export")
        return
    # which sheets to export: application_log.export_sheets, else just the synced sheet
    sheets = log.get("export_sheets") or [{"sheet": log.get("sheet", "Applied"), "track": "main"}]
    today = date.today()
    rows = [x for s in sheets for x in applied_rows(path, s["sheet"], s.get("track", s["sheet"]), today)]
    rows.sort(key=lambda r: r["applied_date"] or "", reverse=True)
    meta = {"generated_at": datetime.now().isoformat(timespec="seconds"), "source": path.name,
            "count": len(rows),
            "by_track": {t: sum(r["track"] == t for r in rows) for t in dict.fromkeys(r["track"] for r in rows)},
            "by_status": {s: sum(r["status"] == s for r in rows) for s in ("applied", "oa", "interview")},
            "notes": "Converted from the application-log spreadsheet (read-only; the spreadsheet stays the "
                     "source of truth). Newest first. Use it to avoid re-applying. `jd` keeps the full "
                     "job description in case the posting is taken down."}
    OUT.mkdir(exist_ok=True)
    (OUT / "applied.json").write_text(json.dumps({**meta, "applications": rows}, ensure_ascii=False, indent=1),
                                      encoding="utf-8")

    def c(s):
        return str(s or "").replace("|", "/").replace("\n", " ")
    md = [f"# Applications · {today}", "",
          f"{len(rows)} applications ({', '.join(f'{k}: {v}' for k, v in meta['by_track'].items())}); "
          f"{meta['by_status']['oa']} reached OA, {meta['by_status']['interview']} reached interviews. Newest first.", "",
          "| Date | Company | Title | Status | Track | Link |", "|---|---|---|---|---|---|"]
    for r in rows:
        link = f"[link]({r['apply_url']})" if r["apply_url"] else ""
        md.append(f"| {r['applied_date'] or '?'} | {c(r['company'])} | {c(r['title'])[:70]} | {r['status']} | "
                  f"{r['track']} | {link} |")
    (OUT / "applied.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"Exported {len(rows)} applications -> {OUT / 'applied.json'}, {OUT / 'applied.md'}")


def copy_to_cloud(profile):
    """Mirror the exports into a cloud-synced folder (e.g. Google Drive for desktop's
    'My Drive'), overwriting yesterday's copies so the folder only ever holds the latest."""
    dest = profile.get("export", {}).get("copy_to")
    if not dest:
        return
    dest = Path(dest).expanduser()
    if not dest.parent.exists():   # cloud drive not mounted / app not running
        print(f"cloud folder {dest.parent} not found (is the sync app running?); skipped the copy")
        return
    dest.mkdir(exist_ok=True)
    copied = []
    # copy_files lets another tool own some of the files in that folder (e.g. an agent
    # that keeps applied.json up to date itself) without the daily copy overwriting them
    names = profile["export"].get("copy_files") or ["jobs.json", "jobs.md", "applied.json", "applied.md"]
    for name in names:
        if (OUT / name).exists():
            shutil.copy2(OUT / name, dest / name)
            copied.append(name)
    print(f"Copied {len(copied)} files -> {dest}")


if __name__ == "__main__":
    profile = json.loads((ROOT / "profile.json").read_text(encoding="utf-8"))
    main()
    export_applied(profile)
    copy_to_cloud(profile)
