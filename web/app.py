"""A small local web app around aivis.pipeline.run_check. The pages are in
web/templates/ (one file per page; style.css is included in each page).

Run:  python app.py   then open http://127.0.0.1:5000
It listens on this computer only (127.0.0.1). API keys stay in .env on the
server: they are never sent to a page, written to a log or shown in an error.
"""
import atexit
import json
import os
import re
import threading
import time

from flask import Flask, abort, jsonify, redirect, render_template, request, url_for

from aivis import config, pipeline, profile, storage, util
from report import build_report

MAX_RUNNING = 2              # checks running at the same time
QUICK_WORKERS = 18           # quick check: 6 questions x 3 platforms, all asked at once
HOST, PORT = "127.0.0.1", 5000

app = Flask(__name__)

# Progress of every check started since the app began, keyed by check id.
# Written by on_progress (from the check's threads) and read by /status, so
# every access goes through _lock.
_progress = {}
_lock = threading.Lock()
_slots = threading.BoundedSemaphore(MAX_RUNNING)

ID_RE = storage.CHECK_ID_RE
HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")

STAGE_WORDS = {
    "starting": "Starting",
    util.STAGE_CRAWL: "Checking your site",
    util.STAGE_READING: "Reading the website",
    util.STAGE_DETECTING: "Finding the company",
    util.STAGE_QUESTIONS: "Writing questions",
    util.STAGE_ASKING: "Asking the AI platforms",
    util.STAGE_ANSWER: "Asking the AI platforms",
    util.STAGE_ANALYZING: "Comparing competitors",
    util.STAGE_STORY: "Comparing your story",
    util.STAGE_SAVING: "Saving the results",
}

FRIENDLY_FAILURE = "Something went wrong while running the check. Please try again in a minute."
NO_LOCATION = ("We couldn't confirm where this company is based. Add its city and country "
               "under More options and try again.")
NO_QUESTIONS = ("We couldn't read enough of this website to write questions. "
                "Try another address.")
# A saved check that says "running" but isn't running in this app any more.
APP_STOPPED = "the app stopped while it was running"



def _save_running_checks_on_exit():
    """When the app stops, every check still running is saved as "incomplete",
    and each one is printed in the app's terminal."""
    for line in pipeline.stop_running_checks("the app stopped"):
        print(line, flush=True)


atexit.register(_save_running_checks_on_exit)


def valid_website(raw):
    """The normalised host name, or None if it doesn't look like a website."""
    host = util.normalize_website(raw or "")
    return host if HOST_RE.match(host) else None


def results_path(check_id):
    return os.path.join(config.RESULTS_DIR, f"{check_id}.json")


def _saved_check(check_id):
    """The saved check, or None. One that says "running" but isn't running in this
    app (it stopped without saving why) is shown as incomplete."""
    try:
        data = storage.load_results(results_path(check_id))
    except (OSError, ValueError):
        return None
    with _lock:
        running_here = (_progress.get(check_id) or {}).get("state") == "running"
    return data if running_here else storage.mark_stopped(data, APP_STOPPED)


def _set_incomplete(check_id, data):
    """The check stopped early but its answers so far are saved: say so."""
    message = storage.unfinished_text(data)
    app.logger.warning("check %s didn't finish: %s", check_id, message)
    _set(check_id, state="incomplete", message=message)


# ---------- Background checks ----------

def _set(check_id, **fields):
    with _lock:
        _progress[check_id].update(fields)


def _detect(check_id, website, name):
    """Read the site and find the company, then wait for the person to confirm
    (state "confirm"). The detect_company() result stays on the server."""
    def on_progress(stage, done, total, platform, question):
        _set(check_id, stage=stage)
    try:
        company = profile.detect_company(website, on_progress)
        for w in company.get("warnings") or []:  # same reasons the command line prints
            app.logger.warning("check %s: %s", check_id, w)
        site = company.get("site")
        if not site or len((site[0] or "").strip()) < profile.MIN_SITE_CHARS:
            app.logger.warning("check %s stopped: the site couldn't be read", check_id)
            _set(check_id, state="failed", message=NO_QUESTIONS)
            return
        _set(check_id, state="confirm", company=company)
    except Exception as e:
        app.logger.error("check %s failed: %s", check_id,
                         util.scrub_secrets(f"{type(e).__name__}: {e}"))
        _set(check_id, state="failed", message=FRIENDLY_FAILURE)
    finally:
        _slots.release()


def _run(check_id, website, name, location, runs, workers, exclude, company=None, again=None):
    """Run one check in the background. again: pipeline.again_setup() for "Check again
    now" (the same name, location, questions and platforms; nothing is detected)."""
    def on_progress(stage, done, total, platform, question):
        if stage == util.STAGE_CRAWL:  # runs alongside the other stages: its own line
            _set(check_id, site_check="done" if done else "running")
            return
        _set(check_id, stage=stage, done=done, total=total,
             platform=platform, question=question)

    def on_questions(questions, platforms, runs):
        # The live table: one row per question, one column per platform,
        # each cell a list with one entry per run ("waiting..." until it arrives).
        _set(check_id, table={"questions": questions, "platforms": platforms,
                              "cells": [[["waiting..."] * runs for _ in platforms]
                                        for _ in questions]})

    def on_answer(record):
        with _lock:
            t = _progress[check_id].get("table")
            if t and record["question"] in t["questions"] and record["platform"] in t["platforms"]:
                cell = t["cells"][t["questions"].index(record["question"])][
                    t["platforms"].index(record["platform"])]
                cell[record["run"] - 1] = pipeline.answer_label(record)

    try:
        if again:
            setup = {k: v for k, v in again.items() if k != "website"}
        else:
            setup = dict(name=name, location=location, runs=runs,
                         exclude=config.EXCLUDED_COMPETITORS + exclude,
                         # an unconfirmed detected location stops the check
                         require_confirmed_location=True,
                         company=company)  # the site already read on confirmation
        results = pipeline.run_check(website, workers=workers, on_progress=on_progress,
                                     check_id=check_id, on_questions=on_questions,
                                     on_answer=on_answer,
                                     allow_fallback=False,  # never questions.txt here
                                     **setup)
        if storage.check_status(results) == "incomplete":
            _set_incomplete(check_id, results)
            return
        s = results["summary"]
        # Only a check where every answer failed with an error counts as failed;
        # answers that timed out are just "Didn't answer" in the report.
        if s["answers_succeeded"] == 0 and s["answers_timed_out"] == 0:
            _set(check_id, state="failed",
                 message="None of the AI platforms answered. Please try again in a minute.")
        else:
            _set(check_id, state="done")
    except profile.LocationUnconfirmed as e:
        app.logger.warning("check %s stopped: %s", check_id, e)
        _set(check_id, state="failed", message=NO_LOCATION, retry_options=True)
    except profile.QuestionsUnavailable as e:
        app.logger.warning("check %s stopped: %s", check_id, e)
        _set(check_id, state="failed", message=NO_QUESTIONS)
    except Exception as e:
        # Only the error type goes to the log (message scrubbed of keys);
        # the page gets a friendly sentence.
        app.logger.error("check %s failed: %s", check_id,
                         util.scrub_secrets(f"{type(e).__name__}: {e}"))
        saved = _saved_check(check_id)
        if saved and storage.check_status(saved) == "incomplete":  # answers so far are kept
            _set_incomplete(check_id, saved)
        else:
            _set(check_id, state="failed", message=FRIENDLY_FAILURE)
    finally:
        _slots.release()


# ---------- Pages ----------


def home_page(error=None, status=200, **values):
    values = {k: values.get(k, "") for k in ("website", "name", "location", "exclude", "quick",
                                             "options")}
    return render_template("home.html", error=error, **values), status


@app.get("/")
def home():
    # "Check again" links prefill the form through the address: website, name and
    # location only (each tidied and cut to 100 characters); options=1 opens More options.
    args = {k: " ".join((request.args.get(k) or "").split())[:100]
            for k in ("website", "name", "location")}
    return home_page(options=request.args.get("options") == "1", **args)


def retry_url(website, name=None, location=None, options=False):
    """The home page with the form filled in (no keys or other data in the address)."""
    params = {k: v for k, v in (("website", website), ("name", name), ("location", location)) if v}
    if options:
        params["options"] = "1"
    return url_for("home", **params)


@app.post("/start")
def start():
    raw = (request.form.get("website") or "").strip()
    name = " ".join((request.form.get("name") or "").split())[:100]
    location = " ".join((request.form.get("location") or "").split())[:100]
    exclude_raw = (request.form.get("exclude") or "")[:500]
    # Comma-separated names, spaces tidied, duplicates dropped (same rules as --exclude).
    exclude = []
    for part in exclude_raw.split(","):
        n = " ".join(part.split())[:100]
        if n and n.lower() not in (e.lower() for e in exclude):
            exclude.append(n)
    exclude = exclude[:20]
    quick = request.form.get("quick") == "1"
    form = dict(website=raw, name=name, location=location, exclude=exclude_raw, quick=quick)

    if not raw:
        return home_page("Please enter a website, for example example.com.", 400, **form)
    website = valid_website(raw)
    if not website:
        return home_page("That doesn't look like a website. Try something like example.com "
                         "or https://www.example.com.", 400, **form)
    if not _slots.acquire(blocking=False):
        return home_page(f"Busy: {MAX_RUNNING} checks are already running. "
                         "Try again in a minute.", 503, **form)

    check_id = storage.new_check_id(website)
    with _lock:
        _progress[check_id] = {"state": "running", "stage": "starting", "done": 0, "total": 0,
                               "platform": None, "question": None, "website": website,
                               "name": name or None, "location": location or None,
                               "quick": quick, "exclude": exclude, "started": time.time()}
    try:
        if location:
            # Location typed under More options: no confirmation screen.
            runs = 1 if quick else config.RUNS_PER_QUESTION
            workers = QUICK_WORKERS if quick else config.WORKERS
            threading.Thread(target=_run, args=(check_id, website, name or None, location,
                                                runs, workers, exclude),
                             daemon=True, name=f"check-{check_id}").start()
        else:
            # Read the site and find the company first; the person confirms before the check.
            threading.Thread(target=_detect, args=(check_id, website, name or None),
                             daemon=True, name=f"detect-{check_id}").start()
    except Exception:
        _slots.release()
        raise
    return redirect(url_for("progress", check_id=check_id), 303)


@app.post("/again/<check_id>")
def check_again(check_id):
    """"Check again now" in a report: a new check of the same website with the same name,
    location, questions and platforms (no detection, no new questions), saved with
    "previous_check" so its report shows what changed."""
    if not ID_RE.match(check_id):
        abort(404)
    old = _saved_check(check_id)
    if old is None:
        abort(404)
    if storage.check_status(old) == "running":
        return render_template("message.html", title="Still running",
                               text="This check is still running. Check again once it has "
                                    "finished."), 409
    try:
        setup = pipeline.again_setup(old)
    except pipeline.CantCheckAgain as e:
        return render_template("message.html", title="Can't check again", text=str(e)), 400
    if not _slots.acquire(blocking=False):
        return render_template("message.html", title="Busy",
                               text=f"Busy: {MAX_RUNNING} checks are already running. "
                                    "Try again in a minute."), 503
    prof = setup["prepared"]["profile"]
    new_id = storage.new_check_id(setup["website"])
    quick = setup["runs"] == 1
    with _lock:
        _progress[new_id] = {"state": "running", "stage": "starting", "done": 0, "total": 0,
                             "platform": None, "question": None, "website": setup["website"],
                             "name": setup["prepared"]["brand"], "location": prof.get("location"),
                             "quick": quick, "exclude": setup["exclude"], "started": time.time(),
                             "previous_check": check_id}
    try:
        threading.Thread(target=_run, args=(new_id, setup["website"], None, None, setup["runs"],
                                            QUICK_WORKERS if quick else config.WORKERS, []),
                         kwargs={"again": setup}, daemon=True, name=f"check-{new_id}").start()
    except Exception:
        _slots.release()
        raise
    return redirect(url_for("progress", check_id=new_id), 303)


def _confirm_page(check_id, p, error=None, status=200, name=None):
    det = (p.get("company") or {}).get("detected") or {}
    locations = det.get("locations") or []
    chosen = None
    if det.get("location") and (det.get("location_check") or {}).get("confirmed"):
        chosen = {"location": det["location"], "page": det["location_check"].get("page"),
                  "reason": (det.get("location_pick") or {}).get("reason")}
    name = name if name is not None else (p.get("name") or det.get("name")
                                          or util.domain_stem(p["website"]).capitalize())
    detection_failed = bool((p.get("company") or {}).get("detection_failed"))
    return render_template("confirm.html", check_id=check_id, website=p["website"],
                                  name=name, chosen=chosen, locations=locations,
                                  error=error, detection_failed=detection_failed,
                                  retry=retry_url(p["website"], p.get("name"))), status


@app.route("/confirm/<check_id>", methods=["GET", "POST"])
def confirm(check_id):
    """After the site is read: show what was found; the check starts only once confirmed."""
    if not ID_RE.match(check_id):
        abort(404)
    with _lock:
        p = dict(_progress.get(check_id) or {})
    if not p:
        abort(404)
    if p["state"] != "confirm":
        return redirect(url_for("progress", check_id=check_id))
    if request.method == "GET":
        return _confirm_page(check_id, p)

    name = " ".join((request.form.get("name") or "").split())[:100]
    location = " ".join((request.form.get("location") or "").split())[:100]
    if not location:
        return _confirm_page(check_id, p, "Please type the city and country.", 400, name=name)
    if not _slots.acquire(blocking=False):
        return _confirm_page(check_id, p, f"Busy: {MAX_RUNNING} checks are already running. "
                             "Try again in a minute.", 503, name=name)
    with _lock:
        if _progress[check_id]["state"] != "confirm":  # confirmed twice
            _slots.release()
            return redirect(url_for("progress", check_id=check_id))
        _progress[check_id].update(state="running", stage="starting", name=name or None,
                                   location=location)
    runs = 1 if p.get("quick") else config.RUNS_PER_QUESTION
    workers = QUICK_WORKERS if p.get("quick") else config.WORKERS
    try:
        threading.Thread(target=_run, args=(check_id, p["website"], name or None, location,
                                            runs, workers, p.get("exclude") or [], p["company"]),
                         daemon=True, name=f"check-{check_id}").start()
    except Exception:
        _slots.release()
        raise
    return redirect(url_for("progress", check_id=check_id), 303)


@app.get("/progress/<check_id>")
def progress(check_id):
    if not ID_RE.match(check_id):
        abort(404)
    with _lock:
        p = dict(_progress.get(check_id) or {})
    if not p:
        saved = _saved_check(check_id)
        if saved is None:
            abort(404)
        if storage.check_status(saved) == "complete":
            return redirect(url_for("report", check_id=check_id))
        # Didn't finish (e.g. the app stopped): the progress page shows "This check
        # didn't finish" and the button to the answers saved so far (from /status).
        return render_template("progress.html", check_id=check_id,
                               website=saved.get("website") or "")
    return render_template("progress.html", check_id=check_id, website=p["website"])


@app.get("/status/<check_id>")
def status(check_id):
    if not ID_RE.match(check_id):
        return jsonify({"error": "not found"}), 404
    with _lock:
        p = json.loads(json.dumps({k: v for k, v in (_progress.get(check_id) or {}).items()
                                   if k != "company"}))  # deep copy under the lock
    if not p:
        saved = _saved_check(check_id)
        if saved is None:
            return jsonify({"error": "not found"}), 404
        if storage.check_status(saved) == "complete":  # old checks have no status: complete
            return jsonify({"state": "done"})
        return jsonify({"state": "incomplete", "message": storage.unfinished_text(saved),
                        "report_url": url_for("report", check_id=check_id)})
    out = {k: p.get(k) for k in ("state", "stage", "done", "total", "platform", "question", "table",
                                 "site_check")}
    out["stage_text"] = STAGE_WORDS.get(p["stage"], "Working")
    if p["state"] == "confirm":
        out["confirm_url"] = url_for("confirm", check_id=check_id)
    if p["state"] == "incomplete":
        out["message"] = p.get("message")
        out["report_url"] = url_for("report", check_id=check_id)
    if p["state"] == "failed":
        out["message"] = p.get("message") or FRIENDLY_FAILURE
        # "Try again" keeps what was typed; More options opens for a location problem.
        out["retry_url"] = retry_url(p.get("website"), p.get("name"), p.get("location"),
                                     bool(p.get("retry_options")))
    return jsonify(out)


@app.get("/report/<check_id>")
def report(check_id):
    path = results_path(check_id)
    if not ID_RE.match(check_id) or not os.path.exists(path):
        abort(404)
    data = _saved_check(check_id)
    if data is None:
        abort(404)
    can_again = storage.check_status(data) != "running"
    return build_report(data, home_link=url_for("home"),
                        again_url=url_for("check_again", check_id=check_id) if can_again else None,
                        report_url=url_for("report", check_id=check_id, _external=True))


@app.errorhandler(404)
def not_found(_):
    return render_template("message.html", title="Not found",
                                  text="We couldn't find that page or check."), 404


@app.errorhandler(500)
def server_error(_):
    return render_template("message.html", title="Something went wrong",
                                  text=FRIENDLY_FAILURE), 500
