"""Time limits and saving as you go.

- Every outside call has a time limit: a hanging call is cut off and recorded as
  "timed out" (a failure, never "not mentioned").
- A check is saved as soon as its questions are written ("running"), after every
  answer, and at the end ("complete"). A check that stops early keeps every answer
  so far as "incomplete", with the reason.
- Saving is safe: a failed write never leaves a broken file.

run_check runs here with fake platforms (no AI, no network): the site check,
brand extraction and the analyses are replaced by small stand-ins."""
import json
import os
import threading
import time

import pytest

from aivis import config, matching, pipeline, profile, storage
from aivis.analysis import competitors
from aivis.site import fetch
from aivis.util import TimedOut
from conftest import load_fixture
from report import build_report
from test_app import client, start, wait_for_state  # noqa: F401  (client is a fixture)
from test_failures import report_text

# A site check that ran (enough for the report to draw it).
CRAWL_OK = {"level": "ok", "verdict": "AI crawlers can read your site.", "checks": []}

QUESTIONS = ["Which coding bootcamp in Springfield should I join?",
             "Where can I learn data science in Springfield?"]


# ---------- Helpers ----------
@pytest.fixture
def release():
    """An event that hanging fakes wait on; set at the end so no thread is left waiting."""
    ev = threading.Event()
    yield ev
    ev.set()


class Hanging:
    """A fake AI endpoint that never answers (until the test ends)."""
    def __init__(self, release):
        self.release, self.calls = release, 0

    def create(self, **kwargs):
        self.calls += 1
        self.release.wait(30)
        raise RuntimeError("released at the end of the test")


def prepared():
    return {"website": "brightpath.test", "brand": "BrightPath", "location": "Springfield, Freedonia",
            "questions": list(QUESTIONS), "questions_source": "generated", "warnings": [],
            "profile": {"brand": "BrightPath", "match_names": ["BrightPath"]}}


def fake_ask(question):
    return f"1. BrightPath - a bootcamp.\n2. CodeNest - evening classes. ({question})"


@pytest.fixture
def offline_check(monkeypatch):
    """run_check with two fake platforms and no outside calls."""
    monkeypatch.setattr(pipeline, "crawl_check", lambda website: {"level": "ok", "checks": []})
    monkeypatch.setattr(pipeline, "extract_brands",
                        lambda answer: ["BrightPath", "CodeNest"])
    monkeypatch.setattr(pipeline, "analyze_competitors", lambda data, exclude: {"error": "stub"})
    monkeypatch.setattr(pipeline, "analyze_story", lambda data: {"status": "not_enough"})
    monkeypatch.setattr(pipeline, "ask_openai", lambda question, model=None: fake_ask(question))
    monkeypatch.setitem(pipeline.ALL_PLATFORMS, "gemini", ("Gemini", fake_ask))

    def run(**kwargs):
        args = dict(platforms=["openai", "gemini"], runs=2, workers=1, prepared=prepared(),
                    check_id="20261207-120000-brightpath-abc123", exclude=[])
        args.update(kwargs)
        return pipeline.run_check("brightpath.test", **args)
    return run


def saved(results_dir, check_id="20261207-120000-brightpath-abc123"):
    with open(results_dir / f"{check_id}.json", encoding="utf-8") as f:
        return json.load(f)


def leftovers(folder):
    return [p.name for p in folder.iterdir() if p.name.endswith(".tmp")]


# ---------- A hanging call is cut off by its time limit ----------
def test_hanging_brand_extraction_is_cut_off(fake_ai, monkeypatch, release):
    monkeypatch.setattr(config, "BRANDS_TIME_LIMIT", 0.2)
    fake_ai.openai.chat.completions = Hanging(release)
    t0 = time.monotonic()
    with pytest.raises(TimedOut, match=r"^brand extraction timed out after 0.2s$"):
        matching.extract_brands("1. BrightPath")
    assert time.monotonic() - t0 < 2


def test_hanging_call_counts_as_timed_out_not_as_not_named(fake_ai, monkeypatch, release):
    monkeypatch.setattr(config, "BRANDS_TIME_LIMIT", 0.2)
    fake_ai.openai.chat.completions = Hanging(release)
    r = pipeline._answer_one("Q?", "Gemini", fake_ask, 1, ["BrightPath"], deadline=5)
    assert r["timed_out"] is True and r["error"] == "brand extraction timed out after 0.2s"
    assert r["answer"]  # the answer is kept, but not counted
    s = pipeline.summarize([r], ["Q?"], ["Gemini"], runs=1, workers=1)
    assert (s["answers_succeeded"], s["answers_timed_out"], s["answers_named"]) == (0, 1, 0)


def test_hanging_answer_keeps_the_45_second_deadline_rule(release):
    def hang(question):
        release.wait(30)
    r = pipeline._answer_one("Q?", "Gemini", hang, 1, ["BrightPath"], deadline=0.2)
    assert r["timed_out"] is True and r["error"] == "timed out"
    assert config.DEADLINE == 45   # unchanged


def test_hanging_detection_is_a_failed_detection(fake_ai, monkeypatch, release):
    monkeypatch.setattr(config, "DETECTION_TIME_LIMIT", 0.2)
    monkeypatch.setattr(profile, "fetch_site_text", lambda website: (
        load_fixture("site_brightpath.txt"), ["https://brightpath.test/"]))
    fake_ai.openai.responses = Hanging(release)
    company = profile.detect_company("brightpath.test")
    assert company["detection_failed"] == "TimedOut: detection timed out after 0.2s"


def test_hanging_name_grouping_falls_back_and_says_why(fake_ai, monkeypatch, release):
    monkeypatch.setattr(config, "GROUPING_TIME_LIMIT", 0.2)
    fake_ai.openai.chat.completions = Hanging(release)
    groups, info = competitors.group_company_names(["CodeNest", "codenest", "Data Forge"])
    assert info == {"method": "lowercase",
                    "error": "TimedOut: name grouping timed out after 0.2s"}


def test_hanging_page_download_is_cut_off(monkeypatch, release):
    monkeypatch.setattr(config, "SITE_PAGE_TIME_LIMIT", 0.2)
    monkeypatch.setattr(fetch, "_download_page", lambda url: release.wait(30))
    with pytest.raises(TimedOut, match="page download timed out after 0.2s"):
        fetch._fetch_page("https://brightpath.test/")


def test_hanging_site_check_request_is_cut_off(monkeypatch, release):
    monkeypatch.setattr(config, "CRAWL_REQUEST_TIME_LIMIT", 0.2)
    monkeypatch.setattr(fetch._CrawlBudget, "_request",
                        lambda self, req, out, max_bytes: release.wait(30))
    r = fetch._CrawlBudget("brightpath.test").get("https://brightpath.test/robots.txt", "test")
    assert r["error"] == "request timed out after 0.2s" and r["status"] is None


def test_every_time_limit_is_in_config():
    for name in ("OPENAI_TIMEOUT", "GEMINI_TIMEOUT", "ANTHROPIC_TIMEOUT", "BRANDS_TIME_LIMIT",
                 "DETECTION_TIME_LIMIT", "REPAIR_TIME_LIMIT", "QUESTIONS_TIME_LIMIT",
                 "GROUPING_TIME_LIMIT", "STORY_TIME_LIMIT", "SITE_PAGE_TIME_LIMIT",
                 "SITE_READ_TIME_LIMIT", "CRAWL_REQUEST_TIME_LIMIT", "CHECK_TIME_LIMIT"):
        assert getattr(config, name) > 0, name


# ---------- A complete check is saved as before ----------
def test_complete_check_is_saved_as_before(offline_check, results_dir):
    results = offline_check()
    data = saved(results_dir)
    assert data["status"] == "complete" and "stopped_because" not in data
    assert data["answers_planned"] == 8 and len(data["records"]) == 8
    # Same order as before: question, then platform, then run.
    assert [(r["question"], r["platform"], r["run"]) for r in data["records"]] == [
        (q, p, run) for q in QUESTIONS for p in ("OpenAI", "Gemini") for run in (1, 2)]
    # Same score calculation as before.
    assert data["summary"] == pipeline.summarize(data["records"], QUESTIONS, ["OpenAI", "Gemini"],
                                                 runs=2, workers=1)
    assert data["summary"]["answers_named"] == 8
    for key in ("id", "brand", "website", "questions", "profile", "models", "records", "summary",
                "crawl", "analysis", "sources_analysis", "story", "fixes", "seconds"):
        assert key in data, key
    assert "file" not in data and results["file"] == str(results_dir / f"{data['id']}.json")
    assert storage.unfinished_text(data) is None
    assert leftovers(results_dir) == []


def test_saved_while_running(offline_check, results_dir):
    seen = []

    def on_answer(record):
        seen.append(saved(results_dir))   # the file as it is right after each answer
    offline_check(on_answer=on_answer)
    assert [d["status"] for d in seen] == ["running"] * 8
    assert [len(d["records"]) for d in seen] == list(range(1, 9))
    assert seen[2]["summary"]["answers_succeeded"] == 3   # readable at any moment


# ---------- A check that stops halfway ----------
def test_check_that_stops_halfway_keeps_its_answers(offline_check, results_dir):
    def on_answer(record):
        if on_answer.n == 2:
            raise RuntimeError("boom")
        on_answer.n += 1
    on_answer.n = 0
    with pytest.raises(RuntimeError, match="boom"):
        offline_check(on_answer=on_answer)
    data = saved(results_dir)   # readable JSON
    assert data["status"] == "incomplete"
    assert data["stopped_because"] == "RuntimeError: boom"
    assert len(data["records"]) == 3 and data["answers_planned"] == 8
    assert data["summary"]["answers_succeeded"] == 3
    assert storage.unfinished_text(data) == (
        "This check didn't finish (RuntimeError: boom): 3 of 8 answers were saved. The score uses "
        "those 3. The analyses didn't run: competitors, why AI picks them, sources, story, site check "
        "and fixes. To add them: python check.py --reanalyze / --rewhy / --resources / --restory / "
        "--recrawl / --refixes results/20261207-120000-brightpath-abc123.json")
    assert leftovers(results_dir) == []


def test_ctrl_c_keeps_the_answers_so_far(offline_check, results_dir, monkeypatch):
    calls = []

    def ask(question):
        calls.append(question)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return fake_ask(question)
    monkeypatch.setitem(pipeline.ALL_PLATFORMS, "gemini", ("Gemini", ask))
    with pytest.raises(KeyboardInterrupt):
        offline_check(platforms=["gemini"])
    data = saved(results_dir)
    assert data["status"] == "incomplete" and data["stopped_because"] == "stopped with Ctrl+C"
    assert len(data["records"]) == 2 and data["answers_planned"] == 4


def test_overall_time_limit_stops_the_check(offline_check, results_dir, monkeypatch):
    monkeypatch.setattr(config, "CHECK_TIME_LIMIT", 0.5)

    def slow(question):
        time.sleep(0.2)
        return fake_ask(question)
    monkeypatch.setitem(pipeline.ALL_PLATFORMS, "gemini", ("Gemini", slow))
    results = offline_check(platforms=["gemini"], runs=3)       # 6 answers x 0.2 s > 0.5 s
    data = saved(results_dir)
    reason = "the check hit its overall time limit (0.5 seconds)"
    assert results["status"] == data["status"] == "incomplete"
    assert data["stopped_because"] == reason
    assert 1 <= len(data["records"]) < 6
    # The steps that need more time say they didn't run, with the reason.
    assert data["story"] == {"error": f"didn't run: {reason}"}
    assert data["analysis"] == {"error": f"didn't run: {reason}"}


def test_stopping_the_app_saves_running_checks_as_incomplete(offline_check, results_dir,
                                                             monkeypatch, release):
    first = threading.Event()

    def ask(question):
        if first.is_set():
            release.wait(30)       # the second answer hangs: the check is "running"
        first.set()
        return fake_ask(question)
    monkeypatch.setitem(pipeline.ALL_PLATFORMS, "gemini", ("Gemini", ask))
    t = threading.Thread(target=lambda: offline_check(platforms=["gemini"], deadline=30), daemon=True)
    t.start()
    deadline = time.time() + 5
    while time.time() < deadline:
        if (results_dir / "20261207-120000-brightpath-abc123.json").exists() \
                and len(saved(results_dir)["records"]) == 1:
            break
        time.sleep(0.02)
    assert pipeline.stop_running_checks("the app stopped") == [
        "Saved check 20261207-120000-brightpath-abc123 as incomplete (the app stopped): "
        "1 of 4 answers saved."]
    data = saved(results_dir)
    assert data["status"] == "incomplete" and data["stopped_because"] == "the app stopped"
    assert len(data["records"]) == 1
    release.set()
    t.join(5)
    assert saved(results_dir)["status"] == "incomplete"   # never turns back into "complete"


# ---------- Safe write ----------
def test_failed_write_leaves_the_old_file(tmp_path):
    path = tmp_path / "check.json"
    storage.save_results({"id": "x", "records": [1, 2]}, str(path))
    with pytest.raises(TypeError):
        storage.save_results({"id": "x", "records": [object()]}, str(path))  # dies mid-write
    assert json.loads(path.read_text(encoding="utf-8")) == {"id": "x", "records": [1, 2]}
    assert leftovers(tmp_path) == []


def test_failed_replace_leaves_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "check.json"
    storage.save_results({"id": "x", "n": 1}, str(path))

    def crash(src, dst):
        raise OSError("disk gone")
    monkeypatch.setattr(storage.os, "replace", crash)
    with pytest.raises(OSError):
        storage.save_results({"id": "x", "n": 2}, str(path))
    assert json.loads(path.read_text(encoding="utf-8")) == {"id": "x", "n": 1}
    assert leftovers(tmp_path) == []


def test_write_retries_when_the_file_is_briefly_locked(tmp_path, monkeypatch):
    path = tmp_path / "check.json"
    real, tries = os.replace, []

    def locked_twice(src, dst):
        tries.append(1)
        if len(tries) <= 2:
            raise PermissionError("in use")
        real(src, dst)
    monkeypatch.setattr(storage.os, "replace", locked_twice)
    storage.save_results({"id": "x"}, str(path))
    assert json.loads(path.read_text(encoding="utf-8")) == {"id": "x"} and len(tries) == 3
    assert leftovers(tmp_path) == []


def test_no_new_file_is_left_when_the_first_write_fails(tmp_path):
    path = tmp_path / "check.json"
    with pytest.raises(TypeError):
        storage.save_results({"bad": object()}, str(path))
    assert not path.exists() and leftovers(tmp_path) == []


# ---------- Shown in the report and the command line ----------
def _with_status(full_check, **fields):
    d = json.loads(json.dumps(full_check))
    d.update(fields)
    return d


def test_report_says_the_check_did_not_finish(full_check, tmp_path):
    d = _with_status(full_check, status="incomplete", stopped_because="stopped with Ctrl+C",
                     answers_planned=12, crawl=CRAWL_OK)
    lines = report_text(d, tmp_path)
    line = ("This check didn't finish (stopped with Ctrl+C): 4 of 12 answers were saved. "
            "The score uses the 3 of them that came back.")
    assert lines[lines.index("Your score") + 1] == line
    assert line == storage.unfinished_text(d)   # the command line says the same


def test_report_of_a_check_that_never_saved_why(full_check, tmp_path):
    d = _with_status(full_check, status="running", answers_planned=4)
    text = "\n".join(report_text(d, tmp_path))
    assert ("This check hasn't finished: it is still running, or it stopped without saving why. "
            "All 4 answers were saved, but the analysis didn't run: site check.") in text


def test_old_check_without_status_is_complete(full_check, tmp_path):
    assert "status" not in full_check
    assert storage.check_status(full_check) == "complete"
    assert storage.unfinished_text(full_check) is None
    text = "\n".join(report_text(full_check, tmp_path))
    assert "didn't finish" not in text and "hasn't finished" not in text


# ---------- Shown in the web app ----------
def _save(results_dir, data):
    results_dir.mkdir(parents=True, exist_ok=True)
    storage.save_results(data, str(results_dir / f"{data['id']}.json"))
    return data["id"]


def test_web_shows_an_incomplete_check_as_incomplete(client, full_check, results_dir):
    check_id = _save(results_dir, _with_status(
        full_check, id="20261207-120000-brightpath-abc123", status="incomplete",
        stopped_because="the app stopped", answers_planned=12))
    s = client.get(f"/status/{check_id}").get_json()
    assert s["state"] == "incomplete"
    assert s["message"].startswith("This check didn't finish (the app stopped): 4 of 12 answers")
    assert s["report_url"] == f"/report/{check_id}"
    assert client.get(f"/report/{check_id}").status_code == 200


def test_web_running_check_from_a_stopped_app_is_incomplete(client, full_check, results_dir):
    check_id = _save(results_dir, _with_status(
        full_check, id="20261207-120000-brightpath-abc123", status="running", answers_planned=12))
    s = client.get(f"/status/{check_id}").get_json()
    assert s["state"] == "incomplete"     # not "still running": nothing runs it any more
    assert "(the app stopped while it was running)" in s["message"]
    html = client.get(f"/report/{check_id}").get_data(as_text=True)
    assert '"stopped_because": "the app stopped while it was running"' in html


def test_web_old_check_without_status_is_done(client, full_check, results_dir):
    check_id = _save(results_dir, _with_status(full_check, id="20261207-120000-brightpath-abc123"))
    assert client.get(f"/status/{check_id}").get_json() == {"state": "done"}


def test_web_check_that_stops_early_is_incomplete_not_failed(client, monkeypatch):
    def stopped_early(website, **kwargs):
        return {"status": "incomplete", "stopped_because": "the check hit its overall time limit",
                "answers_planned": 18, "records": [{"error": None}] * 11,
                "summary": {"answers_succeeded": 11, "answers_timed_out": 0}}
    monkeypatch.setattr(pipeline, "run_check", stopped_early)
    check_id = start(client, location="Springfield, Freedonia")
    s = wait_for_state(client, check_id, "incomplete")
    assert s["message"] == (
        "This check didn't finish (the check hit its overall time limit): 11 of 18 answers were "
        "saved. The score uses those 11. The analyses didn't run: competitors, why AI picks them, "
        "sources, story, site check and fixes. To add them: python check.py --reanalyze / --rewhy / "
        "--resources / --restory / --recrawl / --refixes results/<id>.json")
    assert s["report_url"] == f"/report/{check_id}"


# ---------- After a real test: the three polish items ----------
ID = "20261207-120000-brightpath-abc123"


def _unfinished(full_check, **fields):
    """The BrightPath check saved early: its 4 answers, none of the analyses."""
    d = _with_status(full_check, id=ID, status="incomplete", stopped_because="the app stopped",
                     answers_planned=4)
    for key in ("analysis", "why", "sources_analysis", "story", "crawl", "fixes"):
        d.pop(key, None)
    d.update(fields)
    return d


def test_progress_link_after_restart_shows_the_didnt_finish_screen(client, full_check, results_dir):
    check_id = _save(results_dir, _unfinished(full_check))
    r = client.get(f"/progress/{check_id}")          # the app has no memory of this check
    assert r.status_code == 200                        # not a jump to the report
    html = r.get_data(as_text=True)
    assert "Checking brightpath.test" in html
    assert "This check didn't finish" in html and "See the answers saved so far" in html
    s = client.get(f"/status/{check_id}").get_json()   # what the page shows, from /status
    assert s["state"] == "incomplete" and s["report_url"] == f"/report/{check_id}"


def test_progress_link_of_a_stale_running_check_shows_the_screen_too(client, full_check, results_dir):
    check_id = _save(results_dir, _with_status(full_check, id=ID, status="running", answers_planned=8))
    assert client.get(f"/progress/{check_id}").status_code == 200
    assert client.get(f"/status/{check_id}").get_json()["state"] == "incomplete"


def test_progress_link_of_a_complete_check_still_opens_the_report(client, full_check, results_dir):
    check_id = _save(results_dir, _with_status(full_check, id=ID))   # old check: no status
    r = client.get(f"/progress/{check_id}")
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/report/{check_id}")


def test_app_shutdown_prints_each_check_saved_as_incomplete(monkeypatch, capsys):
    from web import app as webapp
    monkeypatch.setattr(pipeline, "_running", {
        ID: lambda reason: f"Saved check {ID} as incomplete ({reason}): 18 of 18 answers saved.",
        "already-saved": lambda reason: None})       # one that had already stopped: nothing
    webapp._save_running_checks_on_exit()
    assert capsys.readouterr().out == (
        f"Saved check {ID} as incomplete (the app stopped): 18 of 18 answers saved.\n")


def test_app_shutdown_prints_nothing_when_no_check_is_running(monkeypatch, capsys):
    from web import app as webapp
    monkeypatch.setattr(pipeline, "_running", {})
    webapp._save_running_checks_on_exit()
    assert capsys.readouterr().out == ""


def test_all_answers_in_but_no_analyses(full_check, tmp_path):
    d = _unfinished(full_check)
    line = ("This check didn't finish (the app stopped). All 4 answers were saved, but the analyses "
            "didn't run: competitors, why AI picks them, sources, story, site check and fixes. To add "
            "them: python check.py --reanalyze / --rewhy / --resources / --restory / --recrawl / "
            f"--refixes results/{ID}.json")
    assert storage.unfinished_text(d) == line            # command line and web app
    lines = report_text(d, tmp_path)
    # The report (report/script.js) has its own list and doesn't know "why" yet: it is
    # added there with the "Why AI picks them" section. Until then it leaves "why" out.
    report_line = ("This check didn't finish (the app stopped). All 4 answers were saved, but the "
                   "analyses didn't run: competitors, sources, story, site check and fixes. To add "
                   "them: python check.py --reanalyze / --resources / --restory / --recrawl / "
                   f"--refixes results/{ID}.json")
    assert lines[lines.index("Your score") + 1] == report_line


def test_the_users_example_wording(full_check):
    d = _unfinished(full_check, crawl=CRAWL_OK)   # the site check had run
    assert storage.unfinished_text(d) == (
        "This check didn't finish (the app stopped). All 4 answers were saved, but the analyses "
        "didn't run: competitors, why AI picks them, sources, story and fixes. To add them: python "
        f"check.py --reanalyze / --rewhy / --resources / --restory / --refixes results/{ID}.json")


def test_some_answers_and_one_analysis_missing(full_check):
    d = _with_status(full_check, id=ID, status="incomplete", stopped_because="stopped with Ctrl+C",
                     answers_planned=12, crawl=CRAWL_OK,
                     story={"error": "didn't run: the check hit its overall time limit (30 minutes)"})
    assert storage.unfinished_text(d) == (
        "This check didn't finish (stopped with Ctrl+C): 4 of 12 answers were saved. "
        "The score uses the 3 of them that came back. The analysis didn't run: story. "
        f"To add it: python check.py --restory results/{ID}.json")


def test_all_answers_in_and_all_analyses_done(full_check):
    d = _with_status(full_check, id=ID, status="incomplete", stopped_because="the app stopped",
                     answers_planned=4, crawl=CRAWL_OK)
    assert storage.unfinished_text(d) == ("This check didn't finish (the app stopped). "
                                          "All 4 answers were saved. The score uses the 3 of them "
                                          "that came back.")


def test_sections_of_an_incomplete_check_point_to_their_command(full_check, tmp_path):
    lines = report_text(_unfinished(full_check), tmp_path)
    text = "\n".join(lines)
    assert "Run a new check" not in text
    for title, what, flag in [("Who AI recommends", "The competitor analysis", "--reanalyze"),
                              ("Your story", "The story comparison", "--restory"),
                              ("Your fixes", "The fixes", "--refixes"),
                              ("Sites AI relied on", "The sources analysis", "--resources")]:
        assert lines[lines.index(title) + 1] == (
            f"{what} didn't run because this check didn't finish. "
            f"To add it: python check.py {flag} results/{ID}.json"), title
    assert (f"The site check didn't run because this check didn't finish. "
            f"To add it: python check.py --recrawl results/{ID}.json") in lines


def test_step_skipped_by_the_time_limit_points_to_its_command(full_check, tmp_path):
    d = _with_status(full_check, id=ID, status="incomplete", answers_planned=4, crawl=CRAWL_OK,
                     stopped_because="the check hit its overall time limit (30 minutes)",
                     analysis={"error": "didn't run: the check hit its overall time limit (30 minutes)"})
    lines = report_text(d, tmp_path)
    assert lines[lines.index("Who AI recommends") + 1] == (
        "This part didn't run: the check hit its overall time limit (30 minutes). "
        f"To add it: python check.py --reanalyze results/{ID}.json")


def test_complete_check_keeps_its_usual_section_texts(full_check, tmp_path):
    d = _with_status(full_check, id=ID)
    del d["story"]
    lines = report_text(d, tmp_path)
    assert lines[lines.index("Your story") + 1] == (
        f"No story comparison for this check yet. Run: python check.py --restory results/{ID}.json")
