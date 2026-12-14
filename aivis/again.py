"""Check again: what changed since the previous check, and a calendar reminder.

A check started with "Check again now" (or python check.py --again results/<id>.json)
asks the same questions on the same platforms and saves "previous_check": "<old id>".
compare_checks() reads both saved checks and says what changed; only answers that
came back count (the summary and the competitor analysis already count only those).
reminder() makes the .ics file for "Check again in 7 days". No email, no background jobs.
Everything here reads saved data only: no AI calls."""
import os
from datetime import date, datetime, timedelta, timezone

from aivis import config
from aivis.storage import CHECK_ID_RE, check_status, load_results

TOP_COMPETITORS = 5   # "Who AI picks": the top companies compared, before vs now


# ---------- Comparing two checks ----------
def load_previous(data, results_dir=None):
    """The previous check named by data["previous_check"], or None if it can't be read.
    Only a check id is accepted (never a path), from the results folder."""
    pid = data.get("previous_check")
    if not isinstance(pid, str) or not CHECK_ID_RE.match(pid):
        return None
    try:
        return load_results(os.path.join(results_dir or config.RESULTS_DIR, f"{pid}.json"))
    except (OSError, ValueError):
        return None


def _count(t):
    """{"named", "answers", "percent"} from a summary tally; percent None with no answers."""
    t = t or {}
    named, answers = t.get("named", 0) or 0, t.get("answers", 0) or 0
    return {"named": named, "answers": answers,
            "percent": round(100 * named / answers, 1) if answers else None}


def _score(data):
    s = data.get("summary") or {}
    return _count({"named": s.get("answers_named"), "answers": s.get("answers_succeeded")})


def _missing(data):
    """How many answers didn't come back (failed or timed out)."""
    s = data.get("summary") or {}
    return (s.get("answers_failed") or 0) + (s.get("answers_timed_out") or 0)


def _change(before, now):
    """Points of change between two percents, None if either has no answers."""
    if before["percent"] is None or now["percent"] is None:
        return None
    return round(now["percent"] - before["percent"], 1)


def _companies(data):
    """The competitors in the saved order (most named first), each with its rank;
    None if the competitor analysis is missing or failed."""
    a = data.get("analysis")
    if not isinstance(a, dict) or a.get("error") or not isinstance(a.get("companies"), list):
        return None
    out = []
    for c in a["companies"]:
        if c.get("is_us") or not c.get("named"):
            continue
        keys = {str(n).strip().lower() for n in [c.get("name"), *(c.get("variants") or [])] if n}
        out.append({"name": c.get("name"), "named": c.get("named", 0), "answers": c.get("answers", 0),
                    "rank": len(out) + 1, "keys": keys})
    return out


def _find(company, others):
    """The same company in the other check: same name, or a name variant in common."""
    for o in others:
        if company["keys"] & o["keys"]:
            return o
    return None


def _competitors(prev, cur, top=TOP_COMPETITORS):
    before, now = _companies(prev), _companies(cur)
    if before is None or now is None:
        return {"available": False,
                "missing": [w for w, c in (("previous", before), ("this", now)) if c is None]}
    top_before, top_now = before[:top], now[:top]
    rows = []
    for c in top_now:
        old = _find(c, before)
        in_top = old is not None and old["rank"] <= top
        change = ("new" if not in_top else "up" if c["rank"] < old["rank"]
                  else "down" if c["rank"] > old["rank"] else "same")
        rows.append({"name": c["name"], "rank": c["rank"], "named": c["named"], "answers": c["answers"],
                     "before_rank": old["rank"] if old else None,
                     "before_named": old["named"] if old else 0,
                     "before_answers": old["answers"] if old else None,
                     "change": change})
    dropped = []
    for c in top_before:
        if any(_find(c, [n]) for n in top_now):
            continue
        new = _find(c, now)
        dropped.append({"name": c["name"], "before_rank": c["rank"], "before_named": c["named"],
                        "before_answers": c["answers"], "rank": new["rank"] if new else None,
                        "named": new["named"] if new else 0})
    return {"available": True, "top": top, "now": rows, "dropped": dropped,
            "new": [r["name"] for r in rows if r["change"] == "new"]}


def _questions(prev, cur):
    def per_q(data):
        return {q.get("question"): q for q in (data.get("summary") or {}).get("per_question") or []}
    before, now = per_q(prev), per_q(cur)
    order = list(dict.fromkeys([*(cur.get("questions") or []), *(prev.get("questions") or [])]))
    out = []
    for q in order:
        b, n = before.get(q), now.get(q)
        out.append({"question": q,
                    "before": _count(b) if b else None,   # None: not asked last time
                    "now": _count(n) if n else None})
    return out


def _fixes(prev, cur):
    def fixes(data):
        f = data.get("fixes")
        return [x for x in f if isinstance(x, dict) and x.get("title")] if isinstance(f, list) else None
    before, now = fixes(prev), fixes(cur)
    first = now[0] if now else None
    out = {"now_first": {"title": first["title"], "sentence": first.get("sentence")} if first else None,
           "now_available": now is not None, "before_first": None}
    if before:
        title = before[0]["title"]
        at = next((i for i, f in enumerate(now or []) if f["title"] == title), None)
        out["before_first"] = {"title": title, "sentence": before[0].get("sentence"),
                               "now_position": None if at is None else at + 1,
                               # "first", "listed" (lower down) or "gone"
                               "status": "first" if at == 0 else "listed" if at is not None else "gone"}
    return out


def _finished_note(data, which):
    status = check_status(data)
    if status == "complete":
        return None
    reason = data.get("stopped_because")
    return (f"{which} didn't finish" + (f" ({reason})" if reason else "") + "."
            if status == "incomplete" else f"{which} hadn't finished when this report was made.")


def compare_checks(prev, cur):
    """What changed between the previous check and this one (see the module docstring)."""
    notes = []
    for data, which in ((prev, "The previous check"), (cur, "This check")):
        note = _finished_note(data, which)
        if note:
            notes.append(note)
        gone = _missing(data)
        if gone:
            total = gone + ((data.get("summary") or {}).get("answers_succeeded") or 0)
            notes.append(f"{which}: {gone} of {total} answer{'' if total == 1 else 's'} "
                         "didn't come back.")
    if notes:
        notes.append("Only answers that came back are compared.")
    if list(prev.get("questions") or []) != list(cur.get("questions") or []):
        notes.append("The two checks didn't ask the same questions, so some questions "
                     "can't be compared.")
    if sorted(prev.get("models") or {}) != sorted(cur.get("models") or {}):
        notes.append("The two checks didn't ask the same platforms.")

    before, now = _score(prev), _score(cur)
    platforms = list(dict.fromkeys([*((cur.get("summary") or {}).get("per_platform") or {}),
                                    *((prev.get("summary") or {}).get("per_platform") or {})]))
    per_platform = []
    for p in platforms:
        b = ((prev.get("summary") or {}).get("per_platform") or {}).get(p)
        n = ((cur.get("summary") or {}).get("per_platform") or {}).get(p)
        b, n = (_count(b) if b else None), (_count(n) if n else None)
        per_platform.append({"platform": p, "before": b, "now": n,
                             "change": _change(b, n) if b and n else None})
    return {"previous_check": prev.get("id"), "previous_date": prev.get("date"),
            "date": cur.get("date"), "notes": notes,
            "score": {"before": before, "now": now, "change": _change(before, now)},
            "per_platform": per_platform,
            "competitors": _competitors(prev, cur),
            "questions": _questions(prev, cur),
            "fixes": _fixes(prev, cur)}


def comparison_for(data, results_dir=None):
    """For the report: None without "previous_check"; {"previous_check", "missing": True}
    when that file can't be found or read; otherwise compare_checks()."""
    pid = data.get("previous_check")
    if not pid:
        return None
    prev = load_previous(data, results_dir)
    if prev is None:
        return {"previous_check": str(pid), "missing": True}
    return compare_checks(prev, data)


# ---------- The reminder (.ics) ----------
def again_command(data):
    return f"python check.py --again results/{data.get('id') or '<id>'}.json"


def _ics_text(value):
    """A TEXT value with \\, ; , and newlines escaped (RFC 5545, 3.3.11)."""
    return (str(value).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\n").replace("\n", "\\n"))


def _fold(line):
    """Lines longer than 75 octets go on in a continuation line starting with a space,
    never splitting a UTF-8 character (RFC 5545, 3.1)."""
    out, cur, size, limit = [], "", 0, 75
    for ch in line:
        n = len(ch.encode("utf-8"))
        if size + n > limit:
            out.append(cur)
            cur, size, limit = " ", 1, 75
        cur += ch
        size += n
    out.append(cur)
    return "\r\n".join(out)


def make_ics(when, data, report_url=None, now=None):
    """The calendar file: an all-day event on `when` (a date)."""
    website = data.get("website") or data.get("brand") or "your website"
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    desc = [f"Check how AI assistants answer about {website} again, with the same questions "
            "and platforms, and see what changed: your score, who AI picks, and your next fix.",
            f"Command: {again_command(data)}"]
    if report_url:
        desc.append(f"Report: {report_url} (press Check again now)")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//AI visibility check//Check again//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "BEGIN:VEVENT",
             f"UID:{data.get('id') or 'check'}-again-{when:%Y%m%d}@ai-visibility.local",
             f"DTSTAMP:{stamp}",
             f"DTSTART;VALUE=DATE:{when:%Y%m%d}",
             f"DTEND;VALUE=DATE:{when + timedelta(days=1):%Y%m%d}",
             f"SUMMARY:{_ics_text(f'Check AI visibility again: {website}')}",
             f"DESCRIPTION:{_ics_text(chr(10).join(desc))}",
             "TRANSP:TRANSPARENT",
             "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_fold(l) for l in lines) + "\r\n"


def reminder(data, report_url=None, today=None, now=None):
    """"Check again in 7 days" for a finished check: {"date", "days", "overdue", "ics",
    "filename"}. The date is CHECK_AGAIN_DAYS after the check; once that has passed
    ("overdue"), the reminder is for CHECK_AGAIN_DAYS from today. None for a check
    that didn't finish."""
    if check_status(data) != "complete":
        return None
    days = config.CHECK_AGAIN_DAYS
    today = today or date.today()
    try:
        checked = datetime.fromisoformat(str(data.get("date"))).date()
    except ValueError:
        checked = today
    when = checked + timedelta(days=days)
    overdue = when < today
    if overdue:
        when = today + timedelta(days=days)
    stem = "".join(c if c.isalnum() or c in "-." else "-" for c in (data.get("website") or "site"))
    return {"date": when.isoformat(), "days": days, "overdue": overdue,
            "ics": make_ics(when, data, report_url, now),
            "filename": f"check-again-{stem}-{when:%Y-%m-%d}.ics"}
