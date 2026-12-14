"""run_check: a whole check, step by step (site check, profile and questions,
answers, summary, analyses, save). No input() or print() here."""
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from datetime import datetime
from functools import partial

from aivis.analysis.competitors import analyze_competitors
from aivis.analysis.fixes import analyze_fixes
from aivis.analysis.sources import analyze_sources
from aivis.analysis.story import analyze_story
from aivis.analysis.why import run_why
from aivis import config
from aivis.config import (ANTHROPIC_MODEL, CRAWL_MAX_SECONDS, CRAWL_TIMEOUT, DEADLINE,
                          EXCLUDED_COMPETITORS, GEMINI_MODEL, OPENAI_ANSWER_MODEL, OPENAI_MODEL,
                          RUNS_PER_QUESTION, WORKERS, default_platforms)
from aivis.matching import extract_brands, find_brand, joint_partners
from aivis.profile import prepare_check
from aivis.providers import with_rate_limit_retry
from aivis.providers.anthropic import anthropic_client, ask_anthropic
from aivis.providers.gemini import ask_gemini
from aivis.providers.openai import ask_openai
from aivis.site.crawl_check import crawl_check
from aivis.storage import new_check_id, save_results
from aivis.util import (STAGE_ANALYZING, STAGE_ANSWER, STAGE_ASKING, STAGE_CRAWL, STAGE_SAVING,
                        STAGE_STORY, TimedOut, _call_stats, _notify, log, normalize_website,
                        scrub_secrets)

ALL_PLATFORMS = {"openai": ("OpenAI", ask_openai),
                 "gemini": ("Gemini", ask_gemini),
                 "anthropic": ("Anthropic", ask_anthropic)}

class AnswerTimedOut(Exception):
    pass

class CantCheckAgain(ValueError):
    """A saved check that can't be repeated (no questions, name or platforms saved)."""

def again_setup(old):
    """run_check() arguments that repeat a saved check with the same setup: the same
    website, name, location, questions (and extra questions), platforms, OpenAI answer
    model, runs and left-out companies. Nothing is detected or written again, so the
    two results can be compared. The new check saves "previous_check": the old id."""
    questions = [q for q in old.get("questions") or [] if isinstance(q, str) and q.strip()]
    if not questions:
        raise CantCheckAgain("This check has no questions saved, so it can't be repeated.")
    prof = old.get("profile") or {}
    if not old.get("website") or not old.get("brand") or not prof.get("match_names"):
        raise CantCheckAgain("This check has no website or company name saved, "
                             "so it can't be repeated.")
    if not old.get("id"):
        raise CantCheckAgain("This check has no id saved, so the new one couldn't point back to it.")
    labels = list(old.get("models") or (old.get("summary") or {}).get("per_platform") or {})
    by_label = {label: key for key, (label, _) in ALL_PLATFORMS.items()}
    platforms = [by_label[l] for l in labels if l in by_label]
    if not platforms:
        raise CantCheckAgain("This check has no platforms saved, so it can't be repeated.")
    runs = ((old.get("summary") or {}).get("runs_per_question")
            or (old.get("analysis") or {}).get("runs_per_question") or RUNS_PER_QUESTION)
    prepared = {"website": old["website"], "brand": old["brand"], "questions": questions,
                "questions_source": old.get("questions_source") or "generated",
                "profile": prof, "extra_questions": list(old.get("extra_questions") or []),
                "warnings": []}
    return {"website": old["website"], "prepared": prepared, "platforms": platforms,
            "runs": int(runs), "openai_model": (old.get("models") or {}).get("OpenAI"),
            "exclude": list(old.get("exclude") or []), "previous_check": old["id"]}

# Checks running in this process: id -> a function that saves the check as
# "incomplete" with a reason. Used when the program stops (stop_running_checks).
_running = {}
_running_lock = threading.Lock()

def stop_running_checks(reason="the program stopped"):
    """Save every check still running in this process as "incomplete" with this
    reason (the web app calls it when it stops). Returns one line per check saved,
    e.g. "Saved check <id> as incomplete (the app stopped): 18 of 18 answers saved."."""
    with _running_lock:
        stoppers = list(_running.values())
    return [line for line in (stop(reason) for stop in stoppers) if line]

def _stop_reason(e):
    """A short reason for a check that stopped because of this exception."""
    if isinstance(e, KeyboardInterrupt):
        return "stopped with Ctrl+C"
    if isinstance(e, SystemExit):
        return "the program stopped"
    return scrub_secrets(f"{type(e).__name__}: {e}")

def _call_with_deadline(fn, deadline, stats):
    """Run fn() in its own thread and wait at most `deadline` seconds.
    Returns fn's value; raises AnswerTimedOut if it is late, or fn's own error.
    A late call can't be stopped: it finishes in the background and its
    result is thrown away. stats["live"] becomes that call's retry counters."""
    box = {}
    finished = threading.Event()

    def target():
        _call_stats.__dict__.clear()
        stats["live"] = _call_stats.__dict__  # same dict, so retries show even if late
        try:
            box["value"] = fn()
        except BaseException as e:
            box["error"] = e
        finally:
            finished.set()

    threading.Thread(target=target, daemon=True, name="answer-call").start()
    if not finished.wait(deadline):
        raise AnswerTimedOut(f"timed out after {deadline:g}s")
    if "error" in box:
        raise box["error"]
    return box["value"]

def _answer_one(question, name, ask, run, match_names, deadline=DEADLINE, stop=None):
    """One answer and its brands. Runs in a worker thread. Never raises:
    errors go in the record. An answer not back within `deadline` seconds
    (retries included) is recorded as timed out: "Didn't answer"."""
    record = {
        "question": question,
        "platform": name,
        "run": run,
        "answer": None,
        "brands": [],
        "position": None,
        "matched_as": None,        # the exact listed brand string that matched
        "joint_entries": [],       # strings naming us with another company: counted for us
        "other_brands": [],        # the other companies listed (joint entries left out)
        "error": None,             # why there is no answer ("timed out", or the error)
        "timed_out": False,        # True = no answer within the deadline ("Didn't answer")
        "seconds": None,           # how long the answer call took, retries and waits included
        "rate_limit_retries": 0,   # 429 retries for this answer
        "sources": [],             # pages the answer cited: {url, title, domain, url_known}
    }
    if name == "Gemini":
        record["retries"] = 0      # Gemini 503/504/timeout retries for this answer
    stats = {}
    t0 = time.perf_counter()
    try:
        try:
            reply = _call_with_deadline(
                lambda: with_rate_limit_retry(lambda: ask(question), name), deadline, stats)
        except AnswerTimedOut:
            record["timed_out"] = True
            record["error"] = "timed out"
            return record
        finally:
            live = dict(stats.get("live", {}))
            record["seconds"] = round(time.perf_counter() - t0, 2)
            record["rate_limit_retries"] = live.get("rate_limit_retries", 0)
            if name == "Gemini":
                record["retries"] = live.get("gemini_retries", 0)
        if stop is not None and stop.is_set():
            # The check stopped while this answer was on its way: it is dropped,
            # so don't spend a brand-extraction call on it.
            record["error"] = "the check stopped"
            return record
        # A platform may return (text, extra fields): "sources", Gemini's "searches".
        if isinstance(reply, tuple):
            reply, extra = reply
            record.update(extra)
        record["answer"] = reply
        record["brands"] = with_rate_limit_retry(
            lambda: extract_brands(record["answer"]), "Brand extraction")
        record["position"], record["matched_as"] = find_brand(match_names, record["brands"])
        # A string naming us together with another company ("Other Co + ACME")
        # counts for us (above) and never as a mention of the other company.
        record["joint_entries"] = [
            {"brand": b, "position": i, "with": partners}
            for i, b in enumerate(record["brands"], start=1)
            if (partners := joint_partners(match_names, b))]
        record["other_brands"] = [b for b in record["brands"]
                                  if find_brand(match_names, [b])[0] is None]
    except TimedOut as e:  # e.g. "brand extraction timed out after 60s": a failure, not "not named"
        record["timed_out"] = True
        record["error"] = str(e)
    except Exception as e:
        record["error"] = scrub_secrets(f"{type(e).__name__}: {e}")
    return record

def answer_label(record):
    """How one answer reads in tables: "Named #N", "Not named" or "Didn't answer"."""
    if record is None:
        return "waiting..."
    if record["error"] is not None:
        return "Didn't answer"
    return f"Named #{record['position']}" if record["position"] else "Not named"

def summarize(records, questions, platform_names, runs, workers, deadline=DEADLINE):
    """The summary block of results.json. Answers that failed or timed out
    ("Didn't answer") don't count towards the score. "failed" counts errors
    only; timeouts are counted separately in "timed_out"."""
    def tally(rs):
        ok = [r for r in rs if r["error"] is None]
        hits = [r for r in ok if r["position"] is not None]
        late = sum(1 for r in rs if r.get("timed_out"))
        return {"named": len(hits), "answers": len(ok), "failed": len(rs) - len(ok) - late,
                "timed_out": late,
                "best_position": min((r["position"] for r in hits), default=None)}

    succeeded = [r for r in records if r["error"] is None]
    timed_out = sum(1 for r in records if r.get("timed_out"))
    named = [r for r in succeeded if r["position"] is not None]
    total = len(succeeded)

    # Timing per platform, over every answer call (failed ones included).
    # Calls run in parallel, so these totals add up to more than the wall time.
    timing = {}
    for name in platform_names:
        rs = [r for r in records if r["platform"] == name and r["seconds"] is not None]
        slowest = max(rs, key=lambda r: r["seconds"], default=None)
        timing[name] = {
            "answers": len(rs),
            "total_seconds": round(sum(r["seconds"] for r in rs), 1),
            "average_seconds": round(sum(r["seconds"] for r in rs) / len(rs), 1) if rs else None,
            "slowest_seconds": slowest["seconds"] if slowest else None,
            "slowest_question": slowest["question"] if slowest else None,
            "slowest_run": slowest["run"] if slowest else None,
            "rate_limit_retries": sum(r["rate_limit_retries"] for r in rs),
            "timed_out": sum(1 for r in rs if r.get("timed_out")),
        }
        if name == "Gemini":
            timing[name]["gemini_retries"] = sum(r.get("retries", 0) for r in rs)

    return {
        "runs_per_question": runs,
        "answers_succeeded": total,
        "answers_failed": len(records) - total - timed_out,
        "answers_timed_out": timed_out,   # "Didn't answer": no reply within the deadline
        "answers_named": len(named),
        "percent_named": round(100 * len(named) / total, 1) if total else 0.0,
        "named_first": sum(1 for r in named if r["position"] == 1),
        "per_platform": {n: tally([r for r in records if r["platform"] == n])
                         for n in platform_names},
        "per_question": [
            {"question": q,
             **tally([r for r in records if r["question"] == q]),
             "per_platform": {n: tally([r for r in records
                                        if r["question"] == q and r["platform"] == n])
                              for n in platform_names}}
            for q in questions
        ],
        # each distinct matched brand string -> how many answers it appeared in
        "matched_as": dict(Counter(r["matched_as"] for r in named if r.get("matched_as")).most_common()),
        # Brand strings that name us together with another company, for review.
        # Each counts for us, and not for the other company.
        "joint_entries": [
            {"brand": j["brand"], "with": j["with"], "position": j["position"],
             "platform": r["platform"], "question": r["question"], "run": r["run"]}
            for r in succeeded for j in r.get("joint_entries", [])],
        # Other companies: in how many answers each was listed (joint entries left out).
        "other_brands": dict(Counter(b for r in succeeded
                                     for b in dict.fromkeys(r.get("other_brands", []))).most_common()),
        "timing": timing,
        "workers": workers,
        "deadline_seconds": deadline,
    }

def run_check(website, name=None, location=None, runs=RUNS_PER_QUESTION, platforms=None,
              workers=WORKERS, on_progress=None, *, openai_model=None,
              profile_only=False, prepared=None, check_id=None, deadline=DEADLINE,
              on_questions=None, on_answer=None, exclude=None, allow_fallback=True,
              require_confirmed_location=False, company=None, previous_check=None):
    """Run a whole check and return the results dictionary (also saved to
    results/<id>.json, whose path is in results["file"]).

    Saved as it goes: once the questions are written the file has "status":
    "running" and gets every answer as it arrives; at the end "complete". If the
    check stops early (an error, Ctrl+C, the program stopping, or CHECK_TIME_LIMIT)
    the file keeps every answer so far with "status": "incomplete" and
    "stopped_because". The error itself is raised again; the time limit isn't
    an error (the results come back as "incomplete").

    website:      "example.com", "www.example.com" or a full https:// address.
    name, location: None = detect (one OpenAI web-search call, only if either is None).
                  location "" = leave it empty without detecting.
    runs:         runs per question.
    platforms:    keys from ALL_PLATFORMS, e.g. ["openai", "gemini"]; None = default_platforms().
    workers:      answer calls running at once.
    on_progress:  called as on_progress(stage, done, total, platform, question) at the start
                  of each stage and after every finished answer. Calls never overlap, even
                  though answers run in parallel.
    openai_model: model for the OpenAI answers (default OPENAI_ANSWER_MODEL).
    profile_only: stop after the questions: nothing is asked or saved.
    prepared:     a prepare_check() result to reuse.
    check_id:     the id to save under (default: a new one from new_check_id()).
    deadline:     seconds to wait for one answer; later ones are recorded as timed out.
    on_questions: called once before asking, as on_questions(questions, platform_labels, runs).
    on_answer:    called with each finished record (same lock as on_progress, called first).
    exclude:      companies to leave out of the competitor analysis (default EXCLUDED_COMPETITORS).
    allow_fallback: False = raise QuestionsUnavailable instead of using questions.txt.
    require_confirmed_location: True = raise LocationUnconfirmed for an unconfirmed detected location.
    company:      a detect_company() result to reuse (the site isn't read or detected again).
    previous_check: the id of the check this one repeats (see again_setup()), saved as
                  "previous_check" so the report can say what changed.
    """
    started = time.time()
    check_id = check_id or new_check_id(website or "")
    if runs < 1 or workers < 1 or deadline <= 0:
        raise ValueError("runs, workers and deadline must be 1 or more")
    keys = list(dict.fromkeys(p.strip().lower() for p in (platforms or default_platforms())))
    unknown = [k for k in keys if k not in ALL_PLATFORMS]
    if unknown or not keys:
        raise ValueError(f"unknown platform(s) {unknown}; choose from {', '.join(ALL_PLATFORMS)}")

    # "Can AI read your site?" runs in its own thread while the site is read
    # and the platforms are asked; it is collected before saving.
    crawl_box = {}
    def crawl():
        try:
            crawl_box["result"] = crawl_check(normalize_website(
                (prepared or {}).get("website") or website or ""))
        except Exception as e:
            crawl_box["result"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
        _notify(on_progress, STAGE_CRAWL, 1, 1)  # finished
    crawl_thread = threading.Thread(target=crawl, daemon=True, name="crawl-check")
    if not profile_only:
        # STAGE_CRAWL runs alongside the other stages: (0, 1) = started, (1, 1) = finished.
        _notify(on_progress, STAGE_CRAWL, 0, 1)
        crawl_thread.start()

    prep = prepared or prepare_check(website, name, location, company=company,
                                     on_progress=on_progress,
                                     allow_fallback=allow_fallback,
                                     require_confirmed_location=require_confirmed_location)
    questions = prep["questions"]

    answer_model = openai_model or OPENAI_ANSWER_MODEL
    platform_models = {"OpenAI": answer_model, "Gemini": GEMINI_MODEL, "Anthropic": ANTHROPIC_MODEL}
    chosen = []
    for k in keys:
        label, ask = ALL_PLATFORMS[k]
        chosen.append((label, partial(ask_openai, model=answer_model) if k == "openai" else ask))

    results = {
        "id": check_id,
        "brand": prep["brand"],
        "website": prep["website"],
        "questions_source": prep["questions_source"],
        # detected name/location/countries/sources, the confirmed brand and location,
        # match_names, and (if generated) summary, category, questions, pages_read
        "profile": prep["profile"],
        "questions": questions,
        # For people to try themselves ("Ask AI yourself"); never asked to the platforms.
        "extra_questions": list(prep.get("extra_questions") or []),
        "warnings": prep["warnings"],
        "date": datetime.now().isoformat(timespec="seconds"),
        "models": {label: platform_models.get(label) for label, _ in chosen},  # answer model per platform
        "helper_model": OPENAI_MODEL,  # brand extraction, profile detection, question generation
        # Company names asked to be left out of the comparison (what matched is in analysis.excluded).
        "exclude": list(EXCLUDED_COMPETITORS if exclude is None else exclude),
        "records": [],
        "summary": None,
    }
    if previous_check:
        results["previous_check"] = previous_check
    if profile_only:
        return results

    # One record per question, platform and run, in that order.
    tasks = [(q, label, ask, run)
             for q in questions
             for label, ask in chosen
             for run in range(1, runs + 1)]
    order = {(q, label, run): i for i, (q, label, _, run) in enumerate(tasks)}

    # Saved as it goes: "running" now, with every answer as it arrives, then
    # "complete" at the end. If the check stops early the file keeps every answer
    # so far, as "incomplete" with the reason.
    results["status"] = "running"
    results["answers_planned"] = len(tasks)
    lock = threading.RLock()   # one save / on_progress / on_answer at a time
    arrived = []
    stopped = threading.Event()        # set once the check stops: late answers are dropped
    path = [None]

    def save(**fields):
        """Save now (under the lock), with the summary of the answers so far (the
        same calculation as at the end), so the file can be read at any moment.
        A failed save is logged; the check carries on."""
        with lock:
            results.update(fields)
            results["records"] = sorted(arrived, key=lambda r: order[(r["question"], r["platform"], r["run"])])
            results["summary"] = summarize(results["records"], questions,
                                           [label for label, _ in chosen], runs, workers, deadline)
            try:
                path[0] = save_results(results, path[0])
            except Exception as e:
                log.warning(f"*** Couldn't save the check: {scrub_secrets(f'{type(e).__name__}: {e}')}")

    def save_incomplete(reason):
        """Keep every answer so far, with "incomplete" and the reason. Returns a
        one-line note for the terminal (None if it was already saved as stopped)."""
        stopped.set()
        with lock:
            if results["status"] != "running":
                return None
            results["stopped_because"] = reason
            save(status="incomplete")
            log.warning(f"*** The check didn't finish ({reason}). {len(arrived)} of {len(tasks)} "
                        f"answers were saved to {path[0]}")
            return (f"Saved check {check_id} as incomplete ({reason}): "
                    f"{len(arrived)} of {len(tasks)} answers saved.")

    save()
    with _running_lock:
        _running[check_id] = save_incomplete

    try:
        if on_questions:
            on_questions(list(questions), [label for label, _ in chosen], runs)
        _notify(on_progress, STAGE_ASKING, 0, len(tasks))
        if any(label == "Anthropic" for label, _ in chosen):
            anthropic_client()  # create it once here, not from several threads at the same time

        done = [0]
        match_names = prep["profile"]["match_names"]
        check_deadline = started + config.CHECK_TIME_LIMIT
        limit = config.CHECK_TIME_LIMIT
        out_of_time = "the check hit its overall time limit (" + (
            f"{limit / 60:g} minutes)" if limit >= 60 else f"{limit:g} seconds)")

        def work(task):
            q, label, ask, run = task
            if stopped.is_set():
                return None
            record = _answer_one(q, label, ask, run, match_names, deadline, stopped)
            with lock:  # one save / on_progress / on_answer call at a time
                if stopped.is_set():
                    return None  # the check stopped while this answer was on its way
                done[0] += 1
                arrived.append(record)
                save()
                if on_answer:
                    on_answer(record)
                _notify(on_progress, STAGE_ANSWER, done[0], len(tasks), label, q)
            return record

        stop_reason = None
        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            futures = [pool.submit(work, t) for t in tasks]
            try:
                for f in as_completed(futures, timeout=max(0.0, check_deadline - time.time())):
                    f.result()  # an error in work() (e.g. in on_answer) stops the check
            except FuturesTimeout:
                stop_reason = out_of_time
        finally:
            # Unstarted answers are cancelled; answers on their way aren't waited for.
            pool.shutdown(wait=False, cancel_futures=True)

        if stop_reason:
            save_incomplete(stop_reason)
        crawl_thread.join(timeout=max(0.0, min(CRAWL_MAX_SECONDS + CRAWL_TIMEOUT + 15,
                                               check_deadline + 15 - time.time())))
        results["crawl"] = crawl_box.get("result") or {"error": "the site check didn't finish in time"}
        save()

        def time_left():
            return time.time() < check_deadline

        _notify(on_progress, STAGE_ANALYZING, len(tasks), len(tasks))
        if not time_left():
            results["analysis"] = {"error": f"didn't run: {out_of_time}"}
        else:
            try:
                results["analysis"] = analyze_competitors(results, exclude)
            except Exception as e:  # the check itself is still good without it
                results["analysis"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
                log.warning(f"*** Competitor analysis failed: {results['analysis']['error']}")
        # Why AI picks them: needs the competitor analysis (skipped with a reason without it).
        if not time_left():
            results["why"] = {"error": f"didn't run: {out_of_time}"}
        else:
            results["why"] = run_why(results)
            if results["why"].get("error"):
                log.warning(f"*** Why AI picks them failed: {results['why']['error']}")
        try:
            results["sources_analysis"] = analyze_sources(results)
        except Exception as e:  # the check itself is still good without it
            results["sources_analysis"] = {"available": False,
                                           "error": scrub_secrets(f"{type(e).__name__}: {e}")}
            log.warning(f"*** Sources analysis failed: {results['sources_analysis']['error']}")

        _notify(on_progress, STAGE_STORY, len(tasks), len(tasks))
        if not time_left():
            results["story"] = {"error": f"didn't run: {out_of_time}"}
        else:
            try:
                results["story"] = analyze_story(results)
            except Exception as e:  # the check itself is still good without it
                results["story"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
                log.warning(f"*** Story comparison failed: {results['story']['error']}")
        try:  # last: it reads the analysis, the sources and the story
            results["fixes"] = analyze_fixes(results)
        except Exception as e:  # the check itself is still good without it
            results["fixes"] = []
            log.warning(f"*** Fixes failed: {scrub_secrets(f'{type(e).__name__}: {e}')}")
        if not stop_reason and not time_left():
            save_incomplete(out_of_time)   # the analyses ran out of time
        results["seconds"] = round(time.time() - started, 1)
        _notify(on_progress, STAGE_SAVING, len(tasks), len(tasks))
        stopped.set()
        save(status="incomplete" if results.get("stopped_because") else "complete")
        results["file"] = path[0]
        return results
    except BaseException as e:
        save_incomplete(_stop_reason(e))
        raise
    finally:
        stopped.set()
        with _running_lock:
            _running.pop(check_id, None)
