"""A small local web app around aivis.pipeline.run_check.

Run:  python app.py   then open http://127.0.0.1:5000
It listens on this computer only (127.0.0.1). API keys stay in .env on the
server: they are never sent to a page, written to a log or shown in an error.
"""
import json
import os
import re
import threading
import time

from flask import Flask, abort, jsonify, redirect, render_template_string, request, url_for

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

ID_RE = re.compile(r"^\d{8}-\d{6}-[a-z0-9-]{1,63}-[0-9a-f]{6}$")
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


def valid_website(raw):
    """The normalised host name, or None if it doesn't look like a website."""
    host = util.normalize_website(raw or "")
    return host if HOST_RE.match(host) else None


def results_path(check_id):
    return os.path.join(config.RESULTS_DIR, f"{check_id}.json")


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


def _run(check_id, website, name, location, runs, workers, exclude, company=None):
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
        results = pipeline.run_check(website, name=name, location=location, runs=runs,
                                     workers=workers, on_progress=on_progress, check_id=check_id,
                                     on_questions=on_questions, on_answer=on_answer,
                                     exclude=config.EXCLUDED_COMPETITORS + exclude,
                                     allow_fallback=False,  # never questions.txt here
                                     # an unconfirmed detected location stops the check
                                     require_confirmed_location=True,
                                     company=company)  # the site already read on confirmation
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
        _set(check_id, state="failed", message=FRIENDLY_FAILURE)
    finally:
        _slots.release()


# ---------- Pages ----------

STYLE = """
  :root { --bg:#0f1115; --panel:#181b22; --line:#2a2f3a; --text:#e6e8ec; --muted:#9aa1ad;
          --good:#4ade80; --bad:#f87171; --accent:#60a5fa; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--text);
         font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }
  .wrap { max-width:640px; margin:0 auto; padding:48px 20px; }
  h1 { margin:0 0 4px; font-size:28px; }
  .sub { margin:0 0 28px; color:var(--muted); }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:24px; }
  label { display:block; font-weight:600; margin:0 0 6px; }
  .hint { color:var(--muted); font-size:13px; margin:4px 0 0; }
  input[type=text] { width:100%; padding:10px 12px; border-radius:8px; font:inherit;
         background:var(--bg); color:var(--text); border:1px solid var(--line); }
  input[type=text]:focus { outline:2px solid var(--accent); outline-offset:1px; }
  .field { margin-bottom:18px; }
  details { margin:0 0 18px; }
  summary { cursor:pointer; color:var(--accent); margin-bottom:12px; }
  .check { display:flex; gap:8px; align-items:center; margin:0 0 20px; }
  button, .btn { padding:10px 20px; border-radius:8px; font:inherit; font-weight:600; cursor:pointer;
         background:var(--accent); color:#0b1220; border:0; text-decoration:none; display:inline-block; }
  .error { background:rgba(248,113,113,.1); border:1px solid rgba(248,113,113,.4); color:var(--bad);
         border-radius:8px; padding:10px 12px; margin:0 0 18px; }
  .bar { height:12px; background:var(--bg); border:1px solid var(--line); border-radius:99px;
         overflow:hidden; margin:14px 0 8px; }
  .bar div { height:100%; width:0; background:var(--accent); transition:width .4s; }
  .stage { font-size:20px; font-weight:600; margin:0; }
  .muted { color:var(--muted); }
  .now { margin-top:14px; min-height:3em; }
  .wide { max-width:960px; }
  table.live { width:100%; border-collapse:collapse; margin-top:20px; font-size:14px; }
  table.live th, table.live td { text-align:left; padding:8px 10px; border-top:1px solid var(--line);
         vertical-align:top; }
  table.live th { color:var(--muted); font-weight:600; }
  table.live td.q { overflow-wrap:anywhere; }
  .c-wait { color:var(--muted); }
  .c-named { color:var(--good); font-weight:600; }
  .c-not { color:var(--bad); }
  .c-none { color:#fbbf24; }
  .scroll { overflow-x:auto; }
"""

HOME = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI visibility check</title><style>{{ style|safe }}</style></head>
<body><div class="wrap">
  <h1>AI visibility check</h1>
  <p class="sub">See whether AI assistants recommend a company when customers ask.</p>
  <form class="panel" method="post" action="{{ url_for('start') }}" novalidate>
    {% if error %}<div class="error" role="alert">{{ error }}</div>{% endif %}
    <div class="field">
      <label for="website">Website</label>
      <input type="text" id="website" name="website" value="{{ website }}"
             placeholder="example.com" autocomplete="url" autofocus>
      <p class="hint">example.com, www.example.com or a full https:// address</p>
    </div>
    <details {% if name or location or exclude or options %}open{% endif %}>
      <summary>More options</summary>
      <div class="field">
        <label for="name">Company name (optional)</label>
        <input type="text" id="name" name="name" value="{{ name }}" maxlength="100">
        <p class="hint">Leave empty to find it from the website.</p>
      </div>
      <div class="field">
        <label for="location">Location (optional)</label>
        <input type="text" id="location" name="location" value="{{ location }}"
               placeholder="City, Country" maxlength="100">
        <p class="hint">City, country. Leave empty to find it.</p>
      </div>
      <div class="field">
        <label for="exclude">Companies to leave out of the comparison (separate with commas)</label>
        <input type="text" id="exclude" name="exclude" value="{{ exclude }}" maxlength="500">
        <p class="hint">Useful for partners or sister companies</p>
      </div>
    </details>
    <label class="check"><input type="checkbox" name="quick" value="1" {% if quick %}checked{% endif %}>
      Quick check (1 run per question)</label>
    <button type="submit">Check</button>
  </form>
</div></body></html>"""

PROGRESS = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Checking…</title><style>{{ style|safe }}</style></head>
<body><div class="wrap wide">
  <h1>Checking {{ website }}</h1>
  <p class="sub">This usually takes a few minutes. You can leave this page open.</p>
  <div class="panel" id="box">
    <p class="stage" id="stage">Starting</p>
    <div class="bar" role="progressbar" aria-valuemin="0" id="barwrap"><div id="bar"></div></div>
    <p class="muted" id="count"></p>
    <p class="muted" id="sitecheck"></p>
    <div class="now" id="now"></div>
    <div class="scroll"><table class="live" id="live" hidden></table></div>
  </div>
</div>
<script>
  const id = {{ check_id|tojson }};
  const $ = (x) => document.getElementById(x);
  function fail(message, retry) {
    const box = $("box");
    box.textContent = "";
    const p = document.createElement("p"); p.className = "error"; p.textContent = message;
    const a = document.createElement("a"); a.className = "btn"; a.href = retry || "/"; a.textContent = "Try again";
    box.append(p, a);
  }
  async function poll() {
    let s;
    try {
      const r = await fetch("/status/" + encodeURIComponent(id), {cache: "no-store"});
      if (r.status === 404) return fail("We couldn't find this check. It may have been started before the app restarted.");
      s = await r.json();
    } catch (e) {
      $("count").textContent = "Lost contact with the app, retrying…";
      return setTimeout(poll, 2000);
    }
    if (s.state === "done") { location.href = "/report/" + encodeURIComponent(id); return; }
    if (s.state === "confirm") { location.href = s.confirm_url; return; }
    if (s.state === "failed") return fail(s.message, s.retry_url);
    $("stage").textContent = s.stage_text;
    const pct = s.total ? Math.round(100 * s.done / s.total) : 0;
    $("bar").style.width = pct + "%";
    $("barwrap").setAttribute("aria-valuenow", s.done); $("barwrap").setAttribute("aria-valuemax", s.total);
    $("count").textContent = s.total ? `${s.done} of ${s.total} answers done` : "";
    $("sitecheck").textContent = s.site_check === "running" ? "Checking your site: in progress…"
                               : s.site_check === "done" ? "Checking your site: done ✓" : "";
    $("now").textContent = s.platform ? `Last answer: ${s.platform}, “${s.question}”` : "";
    if (s.table) drawTable(s.table);
    setTimeout(poll, 2000);
  }
  // One row per question, one column per platform; built with textContent only.
  function cls(label) {
    return label.startsWith("Named") ? "c-named" : label === "Not named" ? "c-not"
         : label === "Didn't answer" ? "c-none" : "c-wait";
  }
  function drawTable(t) {
    const table = $("live");
    table.textContent = "";
    const head = document.createElement("tr");
    for (const h of ["Question", ...t.platforms]) {
      const th = document.createElement("th"); th.textContent = h; head.append(th);
    }
    table.append(head);
    t.questions.forEach((q, i) => {
      const tr = document.createElement("tr");
      const tq = document.createElement("td"); tq.className = "q"; tq.textContent = q; tr.append(tq);
      t.cells[i].forEach((runs) => {
        const td = document.createElement("td");
        runs.forEach((label, k) => {
          const div = document.createElement("div");
          div.className = cls(label);
          div.textContent = runs.length > 1 ? `Run ${k + 1}: ${label}` : label;
          td.append(div);
        });
        tr.append(td);
      });
      table.append(tr);
    });
    table.hidden = false;
  }
  poll();
</script>
</body></html>"""

MESSAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{{ title }}</title>
<style>{{ style|safe }}</style></head>
<body><div class="wrap"><h1>{{ title }}</h1>
<div class="panel"><p>{{ text }}</p><a class="btn" href="/">Check a website</a></div></div></body></html>"""


CONFIRM = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Is this right?</title><style>{{ style|safe }}
  .found { font-size:18px; margin:0 0 18px; }
  .choices { margin:0 0 18px; padding:0; list-style:none; }
  .choices li { margin:0 0 8px; }
  .choices label { font-weight:400; display:flex; gap:8px; align-items:flex-start; }
  .choices a, .found a { color:var(--accent); overflow-wrap:anywhere; }
  .tag { color:var(--muted); font-size:13px; }
</style></head>
<body><div class="wrap">
  <h1>Is this right?</h1>
  <p class="sub">{{ website }}</p>
  <form class="panel" method="post" action="{{ url_for('confirm', check_id=check_id) }}">
    {% if error %}<div class="error" role="alert">{{ error }}</div>{% endif %}
    {% if chosen %}
      <p class="found">We found: <strong>{{ name }}</strong>, based in <strong>{{ chosen.location }}</strong>
        {% if chosen.page %}(from <a href="{{ chosen.page }}" target="_blank" rel="noopener">{{ chosen.page }}</a>){% endif %}.
        Is this right?</p>
    {% else %}
      <p class="found">We found: <strong>{{ name }}</strong>, but we couldn't confirm where it is based.
        Please type its city and country.</p>
    {% endif %}
    {% if locations|length > 1 or (locations and not chosen) %}
      <p class="muted">Locations we found:</p>
      <ul class="choices">
      {% for l in locations %}
        <li><label><input type="radio" name="pick" value="{{ l.location }}"
               {% if chosen and l.location == chosen.location %}checked{% endif %}>
          <span>{{ l.location }}
            <span class="tag">· {{ "where it operates" if l.kind == "operating" else "registered address" }}
              · {{ "confirmed on its website" if l.check.confirmed else "not confirmed on its website" }}</span>
            {% if l.source %}<br><a href="{{ l.source }}" target="_blank" rel="noopener">{{ l.source }}</a>{% endif %}
          </span></label></li>
      {% endfor %}
      </ul>
    {% endif %}
    <div class="field">
      <label for="name">Company name</label>
      <input type="text" id="name" name="name" value="{{ name }}" maxlength="100">
    </div>
    <div class="field">
      <label for="location">Based in (city, country)</label>
      <input type="text" id="location" name="location" value="{{ chosen.location if chosen else '' }}"
             placeholder="City, Country" maxlength="100" {% if not chosen %}autofocus{% endif %}>
    </div>
    <button type="submit">Looks right, start the check</button>
  </form>
</div>
<script>
  // Picking a location fills the box; the box is what is used.
  for (const r of document.querySelectorAll('input[name="pick"]'))
    r.addEventListener("change", () => { document.getElementById("location").value = r.value; });
</script>
</body></html>"""


def home_page(error=None, status=200, **values):
    values = {k: values.get(k, "") for k in ("website", "name", "location", "exclude", "quick",
                                             "options")}
    return render_template_string(HOME, style=STYLE, error=error, **values), status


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


def _confirm_page(check_id, p, error=None, status=200, name=None):
    det = (p.get("company") or {}).get("detected") or {}
    locations = det.get("locations") or []
    chosen = None
    if det.get("location") and (det.get("location_check") or {}).get("confirmed"):
        chosen = {"location": det["location"], "page": det["location_check"].get("page")}
    name = name if name is not None else (p.get("name") or det.get("name")
                                          or util.domain_stem(p["website"]).capitalize())
    return render_template_string(CONFIRM, style=STYLE, check_id=check_id, website=p["website"],
                                  name=name, chosen=chosen, locations=locations,
                                  error=error), status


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
        if os.path.exists(results_path(check_id)):
            return redirect(url_for("report", check_id=check_id))
        abort(404)
    return render_template_string(PROGRESS, style=STYLE, check_id=check_id, website=p["website"])


@app.get("/status/<check_id>")
def status(check_id):
    if not ID_RE.match(check_id):
        return jsonify({"error": "not found"}), 404
    with _lock:
        p = json.loads(json.dumps({k: v for k, v in (_progress.get(check_id) or {}).items()
                                   if k != "company"}))  # deep copy under the lock
    if not p:
        if os.path.exists(results_path(check_id)):
            return jsonify({"state": "done"})
        return jsonify({"error": "not found"}), 404
    out = {k: p.get(k) for k in ("state", "stage", "done", "total", "platform", "question", "table",
                                 "site_check")}
    out["stage_text"] = STAGE_WORDS.get(p["stage"], "Working")
    if p["state"] == "confirm":
        out["confirm_url"] = url_for("confirm", check_id=check_id)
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
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return build_report(data, home_link=url_for("home"))


@app.errorhandler(404)
def not_found(_):
    return render_template_string(MESSAGE, style=STYLE, title="Not found",
                                  text="We couldn't find that page or check."), 404


@app.errorhandler(500)
def server_error(_):
    return render_template_string(MESSAGE, style=STYLE, title="Something went wrong",
                                  text=FRIENDLY_FAILURE), 500


if __name__ == "__main__":
    print(f"Open http://{HOST}:{PORT} in your browser (this computer only). Ctrl+C to stop.")
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
