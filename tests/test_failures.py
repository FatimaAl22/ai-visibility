"""Failures are never shown as "not mentioned".

An answer that failed or timed out, or a step that didn't run (detection, story,
site check, sources, competitor grouping), must read as a failure everywhere: in
the summary, the report, the fixes, the command line and the web app.

The report is checked by running its real script under node with a small DOM
stand-in (tests/report_dom.js) and reading the text a person would see."""
import json
import logging
import shutil
import subprocess
from pathlib import Path

import pytest

from aivis import cli, profile
from aivis.analysis import story as story_mod
from aivis.analysis.competitors import analyze_competitors
from aivis.analysis.fixes import analyze_fixes
from aivis.analysis.sources import analyze_sources
from aivis.pipeline import summarize
from aivis.storage import load_results, save_results
from conftest import load_fixture
from report import build_report
from test_app import client, start, wait_for_state  # noqa: F401  (client is a fixture)

HERE = Path(__file__).parent
Q1 = "Which coding bootcamp in Springfield should I join?"
Q2 = "Where can I learn data science in Springfield?"
Q3 = "Is BrightPath good for beginners?"   # every answer to it fails
ERROR = "RateLimitError: Error code: 429"


def failed(question, platform, timed_out=False):
    return {"question": question, "platform": platform, "run": 1, "answer": None,
            "brands": [], "position": None, "matched_as": None, "joint_entries": [],
            "other_brands": [], "error": "timed out" if timed_out else ERROR,
            "timed_out": timed_out, "seconds": 45.0 if timed_out else 1.2,
            "rate_limit_retries": 0, "retries": 0, "sources": []}


def analyzed(data):
    """Summary and analyses built by the real functions (no AI calls)."""
    data["summary"] = summarize(data["records"], data["questions"], list(data["models"]),
                                runs=1, workers=1)
    data["analysis"] = analyze_competitors(data, exclude=[])
    data["sources_analysis"] = analyze_sources(data)
    data["fixes"] = analyze_fixes(data)
    return data


@pytest.fixture
def failing_check(saved_check):
    """The BrightPath check plus failures: Anthropic never answered (2 errors), and
    nobody answered a third question (2 errors, 1 timeout). With the fixture's own
    Gemini timeout: 9 answers, 3 came back, 2 timed out, 4 errors."""
    d = json.loads(json.dumps(saved_check))
    d["models"]["Anthropic"] = "fake-anthropic-model"
    d["questions"].append(Q3)
    d["records"] += [failed(Q1, "Anthropic"), failed(Q2, "Anthropic"),
                     failed(Q3, "OpenAI"), failed(Q3, "Gemini", timed_out=True),
                     failed(Q3, "Anthropic")]
    return analyzed(d)


def report_text(data, tmp_path):
    """The report's text as the reader sees it, one element per line."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to run the report's script")
    page = tmp_path / "report.html"
    page.write_text(build_report(data), encoding="utf-8")
    out = subprocess.run([node, str(HERE / "report_dom.js"), str(page)],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout.split("\n")


def no_zero_of_zero(lines):
    text = "\n".join(lines)
    assert "0/0" not in text and "0 of 0" not in text
    return text


# ---------- A check with failed and timed-out answers ----------
def test_summary_keeps_failures_apart(failing_check):
    s = failing_check["summary"]
    assert (s["answers_succeeded"], s["answers_timed_out"], s["answers_failed"]) == (3, 2, 4)
    assert s["answers_named"] == 1 and s["percent_named"] == 33.3   # 1 of the 3 that came back


def test_report_says_how_many_answers_did_not_come_back(failing_check, tmp_path):
    lines = report_text(failing_check, tmp_path)
    line = ("6 of 9 answers didn't come back (2 timed out, 4 errors). "
            "The score uses the 3 that did.")
    # Near the score: right under the score's own lines, before the platform boxes.
    i = lines.index(line)
    assert lines[i - 3:i] == ["33%", "AI named you in 1 of 3 answers", "Named first in 1 answer(s)"]
    assert lines.index("OpenAI") > i


def test_report_without_failures_has_no_such_line(saved_check, tmp_path):
    d = json.loads(json.dumps(saved_check))
    d["records"] = [r for r in d["records"] if not r["error"]]
    text = "\n".join(report_text(analyzed(d), tmp_path))
    assert "didn't come back" not in text and "This part didn't run" not in text


def test_report_when_no_answer_came_back(saved_check, tmp_path):
    d = json.loads(json.dumps(saved_check))
    d["records"] = [failed(r["question"], r["platform"], timed_out=i % 2 == 0)
                    for i, r in enumerate(d["records"])]
    text = no_zero_of_zero(report_text(analyzed(d), tmp_path))
    assert "No AI answers came back" in text
    assert "4 of 4 answers didn't come back (2 timed out, 2 errors). So there is no score." in text
    assert "0%" not in text and "AI named you in" not in text
    assert "No other company was named" not in text and "No answer linked" not in text
    assert "No AI answers came back, so there is nothing to rank." in text


# ---------- A platform with only failures ----------
def test_report_platform_with_only_failures(failing_check, tmp_path):
    lines = report_text(failing_check, tmp_path)
    no_zero_of_zero(lines)
    i = lines.index("Anthropic")                  # its tally box under the score
    assert lines[i + 1:i + 3] == ["no answers", "3 didn't come back"]


def test_fixes_never_use_a_platform_with_only_failures(failing_check):
    gap = next(f for f in failing_check["fixes"] if f["type"] == "gap")
    assert "Anthropic" not in gap["proof"]["per_platform"]
    assert gap["proof"]["no_answers"] == ["Anthropic"]
    assert gap["sentence"].endswith("6 answers didn't come back and aren't counted.")


def test_cli_fix_shows_no_answers_for_that_platform(failing_check, capsys):
    cli.print_fixes(failing_check["fixes"])
    out = capsys.readouterr().out
    assert "Anthropic: no answers" in out and "of 0" not in out


# ---------- A question with only failures ----------
def test_report_question_with_only_failures(failing_check, tmp_path):
    lines = report_text(failing_check, tmp_path)
    no_zero_of_zero(lines)
    # Vs top competitor: the Q3 row shows "no answers" in every platform, no dots.
    i = lines.index(Q3)
    assert lines[i + 1:i + 4] == ["no answers"] * 3


def test_fixes_never_use_a_question_with_only_failures(failing_check):
    q = next(f for f in failing_check["fixes"] if f["type"] == "question")
    assert q["question"] == Q2            # not Q3, where nothing came back
    assert q["sentence"] == (f'None of the 1 answer that came back for "{Q2}" named you '
                             "(2 answers didn't come back).")
    assert q["proof"]["didnt_answer"] == 2


def test_no_question_fix_when_nothing_came_back_for_any_unnamed_question(failing_check):
    d = json.loads(json.dumps(failing_check))
    d["records"] = [r if r["question"] != Q2 else failed(Q2, r["platform"]) for r in d["records"]]
    assert "question" not in [f["type"] for f in analyze_fixes(analyzed(d))]


def test_summary_counts_a_failed_platform_and_question(failing_check):
    pq = next(q for q in failing_check["summary"]["per_question"] if q["question"] == Q3)
    assert (pq["answers"], pq["failed"], pq["timed_out"]) == (0, 2, 1)
    assert failing_check["summary"]["per_platform"]["Anthropic"] == {
        "named": 0, "answers": 0, "failed": 3, "timed_out": 0, "best_position": None}


# ---------- A failed story step (and the other analysis steps) ----------
def test_failed_story_step_is_saved_with_its_reason(full_check, results_dir, monkeypatch):
    path = results_dir / "check.json"
    results_dir.mkdir(parents=True, exist_ok=True)
    save_results(full_check, str(path))

    def broken(data):
        raise TimeoutError("the story model didn't reply")
    monkeypatch.setattr(story_mod, "analyze_story", broken)
    assert story_mod.restory_file(str(path)) == {
        "error": "TimeoutError: the story model didn't reply"}
    assert load_results(str(path))["story"]["error"].startswith("TimeoutError")


@pytest.mark.parametrize("key, value, title", [
    ("story", {"error": "TimeoutError: the story model didn't reply"}, "Your story"),
    ("crawl", {"error": "ConnectionError: robots.txt couldn't be read"}, None),
    ("sources_analysis", {"available": False, "error": "KeyError: 'sources'"}, None),
    ("analysis", {"error": "ValueError: bad grouping reply"}, "Who AI recommends"),
])
def test_failed_step_says_it_did_not_run(full_check, tmp_path, key, value, title):
    d = json.loads(json.dumps(full_check))
    d[key] = value
    lines = report_text(d, tmp_path)
    reason = value["error"]
    assert f"This part didn't run: {reason}" in lines
    if title:  # shown in that section, not somewhere else
        assert lines[lines.index(title) + 1] == f"This part didn't run: {reason}"


def test_failed_story_with_long_reason_is_shortened(full_check, tmp_path):
    d = json.loads(json.dumps(full_check))
    d["story"] = {"error": "RuntimeError: " + "x" * 400}
    line = next(l for l in report_text(d, tmp_path) if l.startswith("This part didn't run"))
    assert len(line) < 240 and line.endswith("...")


def test_story_section_says_it_read_only_the_answers_that_came_back(failing_check, tmp_path):
    lines = report_text(failing_check, tmp_path)
    assert lines[lines.index("Your story") + 1] == (
        "Based on the 3 answers that came back. 6 didn't come back and aren't counted.")


def test_failed_name_grouping_is_shown(full_check, tmp_path):
    d = json.loads(json.dumps(full_check))
    d["analysis"]["grouping"] = {"method": "lowercase", "error": "APIError: overloaded"}
    text = "\n".join(report_text(d, tmp_path))
    assert ("Name grouping didn't run, so names were only merged when spelled the same: "
            "APIError: overloaded") in text


# ---------- Detection ----------
def test_detection_failure_is_flagged(monkeypatch):
    monkeypatch.setattr(profile, "fetch_site_text",
                        lambda website: (load_fixture("site_brightpath.txt"), ["https://brightpath.test/"]))

    def broken(website, site_text=""):
        raise ConnectionError("Connection error.")
    monkeypatch.setattr(profile, "detect_identity", broken)
    company = profile.detect_company("brightpath.test")
    assert company["detection_failed"] == "ConnectionError: Connection error."
    assert company["warnings"] == ["Detection failed: ConnectionError: Connection error."]


def test_detection_that_finds_nothing_is_not_a_failure(monkeypatch):
    monkeypatch.setattr(profile, "fetch_site_text",
                        lambda website: (load_fixture("site_brightpath.txt"), ["https://brightpath.test/"]))
    monkeypatch.setattr(profile, "detect_identity", lambda website, site_text="": {
        "name": "BrightPath", "locations": [], "location": None, "countries_served": [],
        "sources": []})
    company = profile.detect_company("brightpath.test")
    assert company["detection_failed"] is None and company["warnings"] == []


# ---------- Web app: a failed detection ----------
def _company(detection_failed):
    warnings = [f"Detection failed: {detection_failed}"] if detection_failed else []
    return {"site": (load_fixture("site_brightpath.txt"), ["https://brightpath.test/"]),
            "detected": {"name": None, "locations": [], "location": None,
                         "location_source": None, "location_check": {"confirmed": False},
                         "countries_served": [], "sources": []},
            "warnings": warnings, "detection_failed": detection_failed}


def test_web_failed_detection_says_so_and_logs_the_reason(client, monkeypatch, caplog):
    reason = "APIConnectionError: Connection error."
    monkeypatch.setattr(profile, "detect_company", lambda website, on_progress=None: _company(reason))
    with caplog.at_level(logging.WARNING):
        check_id = start(client)
        wait_for_state(client, check_id, "confirm")
    html = client.get(f"/confirm/{check_id}").get_data(as_text=True)
    assert "We couldn't reach the AI service to detect the company." in html
    assert "Type the location, or" in html and 'href="/?website=brightpath.test">try again</a>' in html
    assert "couldn't confirm where it is based" not in html
    # The reason goes to the app's terminal, like the command line prints it.
    assert f"check {check_id}: Detection failed: {reason}" in caplog.text
    assert client.run_calls == []      # nothing starts until a location is typed


def test_web_detection_that_found_nothing_still_asks_to_confirm(client, monkeypatch):
    monkeypatch.setattr(profile, "detect_company", lambda website, on_progress=None: _company(None))
    check_id = start(client)
    wait_for_state(client, check_id, "confirm")
    html = client.get(f"/confirm/{check_id}").get_data(as_text=True)
    assert "couldn't confirm where it is based" in html
    assert "reach the AI service" not in html
