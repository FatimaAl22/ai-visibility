"""Check again: repeating a check with the same setup (--again and the report's
"Check again now"), comparing it with the previous check, and the calendar reminder.
Everything offline: no AI calls (the fake AI fails any unexpected call)."""
import copy
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import unquote

import pytest

from aivis import again, cli, pipeline, profile
from report import build_report
from test_app import client, wait_for_state  # noqa: F401  (client is a fixture)
from test_failures import report_text
from test_saving import QUESTIONS, offline_check, saved  # noqa: F401  (offline_check is a fixture)

ROOT = Path(__file__).parent.parent
OLD_ID = "20261207-120000-brightpath-abc123"     # the id offline_check saves under
NEW_ID = "20261214-090000-brightpath-def456"


def no_detection(monkeypatch):
    """Fail the test if the company is detected or questions are written."""
    def boom(*a, **k):
        raise AssertionError("detection or question writing was called")
    for mod in (profile, cli):
        for fn in ("detect_company", "prepare_check"):
            if hasattr(mod, fn):
                monkeypatch.setattr(mod, fn, boom)
    monkeypatch.setattr(profile, "generate_profile", boom)


def write_old(results_dir):
    """A finished check written straight to results/ (for the web tests, whose client
    fixture replaces run_check)."""
    d = prev_check()
    d.update(profile={"brand": "BrightPath", "location": "Springfield, Freedonia",
                      "match_names": ["BrightPath"]}, questions_source="generated", exclude=[],
             records=[])
    d["summary"]["runs_per_question"] = 2
    results_dir.mkdir(exist_ok=True)
    (results_dir / f"{OLD_ID}.json").write_text(json.dumps(d), encoding="utf-8")
    return d


def old_check(offline_check, results_dir):
    """A finished check saved by run_check (fake platforms), as read back from its file."""
    p = __import__("test_saving").prepared()
    p["profile"]["location"] = "Springfield, Freedonia"
    p["extra_questions"] = ["best weekend coding courses in Springfield, Freedonia"]
    offline_check(prepared=p, exclude=["CodeNest Partners"])
    return saved(results_dir)


# ---------- Re-checking with the same setup ----------
def test_again_setup_reuses_name_location_questions_and_platforms(offline_check, results_dir):
    old = old_check(offline_check, results_dir)
    s = pipeline.again_setup(old)
    prep = s["prepared"]
    assert s["website"] == "brightpath.test" and prep["brand"] == "BrightPath"
    assert prep["profile"]["location"] == "Springfield, Freedonia"
    assert prep["questions"] == QUESTIONS and prep["questions_source"] == "generated"
    assert prep["extra_questions"] == old["extra_questions"]
    assert prep["profile"]["match_names"] == ["BrightPath"]
    assert s["platforms"] == ["openai", "gemini"] and s["runs"] == 2
    assert s["openai_model"] == old["models"]["OpenAI"]
    assert s["exclude"] == ["CodeNest Partners"] and s["previous_check"] == OLD_ID


def test_again_saves_previous_check_and_asks_the_same(offline_check, results_dir, monkeypatch):
    old = old_check(offline_check, results_dir)
    no_detection(monkeypatch)
    s = pipeline.again_setup(old)
    asked = []
    monkeypatch.setitem(pipeline.ALL_PLATFORMS, "gemini",
                        ("Gemini", lambda q: asked.append(q) or "1. CodeNest"))
    offline_check(check_id=NEW_ID, **{k: v for k, v in s.items() if k != "website"})
    new = saved(results_dir, NEW_ID)
    assert new["previous_check"] == OLD_ID and new["status"] == "complete"
    assert new["questions"] == old["questions"] and new["brand"] == old["brand"]
    assert new["profile"] == old["profile"] and new["models"] == old["models"]
    assert sorted(set(asked)) == sorted(QUESTIONS) and len(asked) == 2 * len(QUESTIONS)


def test_a_new_check_has_no_previous_check(offline_check, results_dir):
    offline_check()
    assert "previous_check" not in saved(results_dir)


def test_again_needs_questions_and_platforms():
    good = {"id": OLD_ID, "website": "a.test", "brand": "A", "questions": ["q"],
            "profile": {"match_names": ["A"]}, "models": {"OpenAI": "m"}}
    pipeline.again_setup(good)
    for broken in ({"questions": []}, {"models": {}, "summary": {}}, {"profile": {}}, {"id": None}):
        with pytest.raises(pipeline.CantCheckAgain):
            pipeline.again_setup({**good, **broken})
    # An old check without "models": the platforms come from the summary.
    old = {**good, "models": None, "summary": {"per_platform": {"Gemini": {}}, "runs_per_question": 1}}
    s = pipeline.again_setup(old)
    assert s["platforms"] == ["gemini"] and s["runs"] == 1 and s["openai_model"] is None


def test_command_line_again(offline_check, results_dir, monkeypatch, tmp_path, capsys):
    old_check(offline_check, results_dir)
    no_detection(monkeypatch)
    for stubbed in ("print_crawl", "print_story"):        # the fakes have no details to print
        monkeypatch.setattr(cli, stubbed, lambda x: None)
    calls = []
    real = pipeline.run_check

    def run_check(website, *a, **k):
        calls.append((website, k))
        return real(website, *a, **{**k, "check_id": NEW_ID})
    monkeypatch.setattr(cli, "run_check", run_check)
    monkeypatch.setattr(cli, "HERE", str(tmp_path))       # results.json goes here, not the project
    monkeypatch.setattr(sys, "argv", ["check.py", "--again", str(results_dir / f"{OLD_ID}.json"),
                                      "--workers", "1"])
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("--again asked a question"))
    cli.main()
    website, k = calls[0]
    assert website == "brightpath.test" and k["previous_check"] == OLD_ID
    assert k["platforms"] == ["openai", "gemini"] and k["runs"] == 2
    assert k["prepared"]["questions"] == QUESTIONS
    assert saved(results_dir, NEW_ID)["previous_check"] == OLD_ID
    out = capsys.readouterr().out
    assert f"with the same setup as {OLD_ID}" in out and "Location:  Springfield, Freedonia" in out
    assert f"=== CHANGES SINCE {OLD_ID} ===" in out and "Score: 100% (8 of 8) -> 100% (8 of 8) (no change)" in out


def test_command_line_again_refuses_other_setup_options(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["check.py", "--again", "x.json", "--runs", "1"])
    with pytest.raises(SystemExit):
        cli.parse_args()
    assert "--again repeats the saved setup" in capsys.readouterr().err


def test_web_check_again_now_starts_the_same_setup(client, results_dir, monkeypatch):
    old = write_old(results_dir)
    detected = []
    monkeypatch.setattr(profile, "detect_company", lambda *a, **k: detected.append(1))
    r = client.post(f"/again/{OLD_ID}")
    assert r.status_code == 303
    new_id = re.search(r"/progress/([^/?]+)$", r.headers["Location"]).group(1)
    assert new_id != OLD_ID
    wait_for_state(client, new_id, "done")
    call = client.run_calls[0]
    assert call["website"] == "brightpath.test" and call["previous_check"] == OLD_ID
    assert call["prepared"]["questions"] == old["questions"] and call["platforms"] == ["openai", "gemini"]
    assert call["prepared"]["profile"]["location"] == "Springfield, Freedonia"
    assert call["runs"] == 2 and call["allow_fallback"] is False
    assert "company" not in call and "name" not in call and not detected


def test_web_check_again_refuses_unknown_and_running_checks(client, results_dir):
    assert client.post("/again/20260101-000000-nothere-aaaaaa").status_code == 404
    assert client.post("/again/..%2Fsecret").status_code == 404
    assert client.get(f"/again/{OLD_ID}").status_code == 405       # a button posts; links can't
    results_dir.mkdir(exist_ok=True)
    (results_dir / f"{OLD_ID}.json").write_text(json.dumps({"id": OLD_ID, "status": "running"}),
                                                encoding="utf-8")
    from web import app as webapp
    webapp._progress[OLD_ID] = {"state": "running"}               # running in this app
    assert client.post(f"/again/{OLD_ID}").status_code == 409


def test_web_report_has_the_button(client, results_dir):
    write_old(results_dir)
    html = client.get(f"/report/{OLD_ID}").get_data(as_text=True)
    ca = embedded(html)["check_again"]
    assert ca["again_url"] == f"/again/{OLD_ID}"
    assert f"http://localhost/report/{OLD_ID}" in unfold(ca["reminder"]["ics"])


# ---------- Comparing two checks ----------
def tally(named, answers, failed=0, timed_out=0):
    return {"named": named, "answers": answers, "failed": failed, "timed_out": timed_out}


def company(name, named, variants=(), answers=12):
    return {"name": name, "is_us": False, "variants": list(variants), "named": named, "answers": answers}


def fake_check(cid, day, named, answers, per_platform, per_question, companies, fixes,
               failed=0, timed_out=0, status="complete", **extra):
    return {"id": cid, "date": f"2026-12-{day:02d}T10:00:00", "website": "brightpath.test",
            "brand": "BrightPath", "status": status, "questions": [q for q, *_ in per_question],
            "models": {p: "m" for p in per_platform},
            "summary": {"answers_named": named, "answers_succeeded": answers,
                        "answers_failed": failed, "answers_timed_out": timed_out,
                        "per_platform": {p: tally(*t) for p, t in per_platform.items()},
                        "per_question": [{"question": q, **tally(*t)} for q, *t in per_question]},
            "analysis": {"companies": [{"name": "BrightPath", "is_us": True, "named": named}] + companies},
            "fixes": [{"type": "x", "title": t, "sentence": f"Because {t.lower()}."} for t in fixes],
            "records": [], **extra}


Q1, Q2, Q3 = QUESTIONS + ["Who teaches evening coding classes in Springfield?"]


def prev_check():
    return fake_check(OLD_ID, 7, 3, 12, {"OpenAI": (1, 6), "Gemini": (2, 6)},
                      [(Q1, 2, 4), (Q2, 1, 4), (Q3, 0, 4)],
                      [company("CodeNest", 8), company("DataDojo", 6), company("Old School", 4),
                       company("Learnly", 2, ["Learnly Academy"])],
                      ["Close the gap with CodeNest", "Get mentioned on example.test"])


def cur_check(**extra):
    d = fake_check(NEW_ID, 14, 6, 10, {"OpenAI": (2, 4), "Gemini": (4, 6)},
                      [(Q1, 3, 4), (Q2, 0, 2, 2), (Q3, 3, 4)],
                      [company("DataDojo", 9), company("CodeNest", 7), company("Learnly Academy", 5),
                       company("NewCo", 3), company("Old School", 1)],
                      ["Get mentioned on example.test", "Tell AI what it's missing"],
                      failed=1, timed_out=1, previous_check=OLD_ID)
    d.update(extra)
    return d


def test_compare_score_and_platforms():
    c = again.compare_checks(prev_check(), cur_check())
    assert c["previous_check"] == OLD_ID and c["previous_date"].startswith("2026-12-07")
    assert c["score"] == {"before": {"named": 3, "answers": 12, "percent": 25.0},
                          "now": {"named": 6, "answers": 10, "percent": 60.0}, "change": 35.0}
    pp = {p["platform"]: p for p in c["per_platform"]}
    assert pp["OpenAI"]["before"]["percent"] == 16.7 and pp["OpenAI"]["now"]["percent"] == 50.0
    assert pp["OpenAI"]["change"] == 33.3 and pp["Gemini"]["change"] == 33.4


def test_compare_competitors():
    comp = again.compare_checks(prev_check(), cur_check())["competitors"]
    rows = {r["name"]: r for r in comp["now"]}
    assert [r["name"] for r in comp["now"]] == ["DataDojo", "CodeNest", "Learnly Academy", "NewCo",
                                                 "Old School"]
    assert rows["DataDojo"]["change"] == "up" and rows["DataDojo"]["before_rank"] == 2
    assert rows["CodeNest"]["change"] == "down" and rows["CodeNest"]["before_rank"] == 1
    # "Learnly" became "Learnly Academy": the same company (a name variant in common).
    assert rows["Learnly Academy"]["change"] == "up" and rows["Learnly Academy"]["before_rank"] == 4
    assert rows["NewCo"]["change"] == "new" and rows["NewCo"]["before_rank"] is None
    assert rows["Old School"]["change"] == "down" and comp["new"] == ["NewCo"]
    assert comp["dropped"] == []


def test_a_competitor_dropping_out_of_the_top():
    cur = cur_check()
    cur["analysis"]["companies"] = [c for c in cur["analysis"]["companies"] if c["name"] != "CodeNest"]
    comp = again.compare_checks(prev_check(), cur)["competitors"]
    assert comp["dropped"] == [{"name": "CodeNest", "before_rank": 1, "before_named": 8,
                                "before_answers": 12, "rank": None, "named": 0}]


def test_compare_questions_counts_only_answers_that_came_back():
    qs = {q["question"]: q for q in again.compare_checks(prev_check(), cur_check())["questions"]}
    assert qs[Q1]["before"] == {"named": 2, "answers": 4, "percent": 50.0}
    assert qs[Q2]["now"] == {"named": 0, "answers": 2, "percent": 0.0}    # 2 didn't come back
    assert qs[Q3]["before"]["named"] == 0 and qs[Q3]["now"]["named"] == 3


def test_compare_fixes():
    fx = again.compare_checks(prev_check(), cur_check())["fixes"]
    assert fx["now_first"]["title"] == "Get mentioned on example.test"
    assert fx["before_first"]["title"] == "Close the gap with CodeNest"
    assert fx["before_first"]["status"] == "gone"
    cur = cur_check()
    cur["fixes"].append({"title": "Close the gap with CodeNest"})
    assert again.compare_checks(prev_check(), cur)["fixes"]["before_first"]["now_position"] == 3
    cur["fixes"].insert(0, cur["fixes"].pop())
    assert again.compare_checks(prev_check(), cur)["fixes"]["before_first"]["status"] == "first"


def test_failures_and_unfinished_checks_are_said():
    notes = again.compare_checks(prev_check(), cur_check())["notes"]
    assert "This check: 2 of 12 answers didn't come back." in notes
    assert notes[-1] == "Only answers that came back are compared."
    prev = prev_check()
    prev.update(status="incomplete", stopped_because="stopped with Ctrl+C")
    notes = again.compare_checks(prev, cur_check())["notes"]
    assert "The previous check didn't finish (stopped with Ctrl+C)." in notes
    assert again.compare_checks(prev_check(), prev_check())["notes"] == []     # nothing to say


def test_missing_or_unreadable_analyses_dont_break_it():
    cur = cur_check(analysis={"error": "stub"}, fixes=None)
    c = again.compare_checks(prev_check(), cur)
    assert c["competitors"] == {"available": False, "missing": ["this"]}
    assert c["fixes"]["now_first"] is None and c["fixes"]["now_available"] is False


def test_missing_previous_file(results_dir):
    assert again.comparison_for(cur_check()) == {"previous_check": OLD_ID, "missing": True}
    # Only a check id is read, never a path.
    assert again.comparison_for({"previous_check": "../../.env"})["missing"] is True
    assert again.comparison_for({"id": NEW_ID}) is None


def test_comparison_reads_the_previous_file(results_dir):
    results_dir.mkdir(exist_ok=True)
    (results_dir / f"{OLD_ID}.json").write_text(json.dumps(prev_check()), encoding="utf-8")
    c = again.comparison_for(cur_check())
    assert not c.get("missing") and c["score"]["change"] == 35.0


# ---------- The report section ----------
def section(lines):
    return lines[lines.index("Check again") + 1:lines.index("Ask AI yourself")]


def test_section_shows_what_changed(results_dir, tmp_path):
    results_dir.mkdir(exist_ok=True)
    (results_dir / f"{OLD_ID}.json").write_text(json.dumps(prev_check()), encoding="utf-8")
    text = "\n".join(section(report_text(cur_check(), tmp_path)))
    for want in ["What changed since December 7, 2026",
                 "Previous check: December 7, 2026. This check: December 14, 2026.",
                 "This check: 2 of 12 answers didn't come back.",
                 "Only answers that came back are compared.",
                 "25% → 60%", "(+35 points)", "Named in 3 of 12 answers before, 6 of 10 answers now.",
                 "16.7% (1 of 6)", "50% (2 of 4)", "+33.3 points",
                 "Who AI picks", "DataDojo", "Up from #2 (6 of 12)", "Down from #1 (8 of 12)",
                 "New in the top 5", "Each question", "Named in 2 of 4", "Not named (0 of 2)",
                 "Not named (0 of 4)", "Named in 3 of 4",
                 "Your next fix", "Get mentioned on example.test",
                 'Last time\'s first fix, "Close the gap with CodeNest", is no longer on the list.']:
        assert want in text, want
    assert "Coming soon" not in text and "0 of 0" not in text


def test_section_says_when_the_previous_file_is_missing(tmp_path):
    text = "\n".join(section(report_text(cur_check(), tmp_path)))
    assert f"The previous check ({OLD_ID}) wasn't found in the results folder" in text
    assert "What changed" not in text


def test_first_check_shows_reminder_button_and_one_line(full_check, tmp_path):
    full_check["date"] = "2026-12-12T09:30:00"
    lines = section(report_text(full_check, tmp_path))
    text = "\n".join(lines)
    assert lines[0].startswith("When you check again, the new check will be compared with this one")
    assert "Check again in 7 days" in text and "Add to calendar" in text
    assert "December 19, 2026" in text or "time to check again" in text
    # The saved report (no web app): the command instead of the button.
    assert f"python check.py --again results/{full_check['id']}.json" in text
    assert "Check again now" not in text


def test_web_report_shows_check_again_now(full_check, tmp_path):
    page = tmp_path / "web.html"
    page.write_text(build_report(full_check, home_link="/", again_url=f"/again/{full_check['id']}"),
                    encoding="utf-8")
    text = "\n".join(section(node_text(page)))
    assert "Check again now" in text and "Same name, location, questions and platforms" in text


def test_unfinished_check_has_no_reminder_but_can_be_repeated(full_check, tmp_path):
    full_check.update(status="incomplete", stopped_because="the app stopped")
    text = "\n".join(section(report_text(full_check, tmp_path)))
    assert "Check again in" not in text and "Add to calendar" not in text
    assert "python check.py --again" in text


def test_old_checks_work(full_check, tmp_path):
    old = copy.deepcopy(full_check)
    for k in ("date", "fixes", "status", "id"):
        old.pop(k, None)
    text = "\n".join(section(report_text(old, tmp_path)))
    assert "When you check again" in text and "Check again in 7 days" in text
    assert "python check.py --again results/<id>.json" in text


def test_printing_hides_the_buttons():
    css = (ROOT / "report" / "style.css").read_text(encoding="utf-8")
    printing = css[css.index("@media print"):]
    assert re.search(r"\.again-actions\s*\{\s*display:\s*none !important;", printing)
    js = (ROOT / "report" / "script.js").read_text(encoding="utf-8")
    code = js[js.index("function buildAgain("):js.index("function buildAsk(")]
    # "Add to calendar" and "Check again now" sit inside .again-actions.
    assert 'el("div", "again-actions")' in code and 'el("form", "again-actions")' in code
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code


# ---------- The calendar file ----------
def unfold(ics):
    return ics.replace("\r\n ", "")


def parse_ics(ics):
    assert ics.endswith("\r\n") and "\n" not in ics.replace("\r\n", "")   # CRLF lines only
    for line in ics.split("\r\n")[:-1]:
        assert len(line.encode("utf-8")) <= 75, line                       # folded
    props, stack = {}, []
    for line in unfold(ics).split("\r\n")[:-1]:
        name, _, value = line.partition(":")
        if name == "BEGIN":
            stack.append(value)
        elif name == "END":
            assert stack.pop() == value
        else:
            assert stack, line
            props[(stack[-1], name)] = value
    assert not stack
    return props


def ics_value(text):
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), text)


def test_ics_file_is_valid(full_check):
    full_check["date"] = "2026-12-12T09:30:00"
    url = "http://127.0.0.1:5000/report/" + full_check["id"] + "?a=1;b=2,c=" + "بيروت" * 12
    r = again.reminder(full_check, url, today=date(2026, 12, 13),
                       now=datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc))
    assert r["date"] == "2026-12-19" and r["overdue"] is False and r["days"] == 7
    assert r["filename"] == "check-again-brightpath.test-2026-12-19.ics"
    p = parse_ics(r["ics"])
    assert p[("VCALENDAR", "VERSION")] == "2.0" and p[("VCALENDAR", "PRODID")]
    ev = {k[1]: v for k, v in p.items() if k[0] == "VEVENT"}
    assert ev["DTSTART;VALUE=DATE"] == "20261219" and ev["DTEND;VALUE=DATE"] == "20261220"
    assert ev["DTSTAMP"] == "20261213T080000Z" and ev["UID"].endswith("@ai-visibility.local")
    assert ics_value(ev["SUMMARY"]) == "Check AI visibility again: brightpath.test"
    desc = ics_value(ev["DESCRIPTION"])
    assert f"Command: python check.py --again results/{full_check['id']}.json" in desc
    assert f"Report: {url} (press Check again now)" in desc      # ; and , escaped, then read back
    assert "\\;" in ev["DESCRIPTION"] and "\\," in ev["DESCRIPTION"]


def test_overdue_reminder_is_for_7_days_from_today(full_check):
    full_check["date"] = "2026-11-01T09:30:00"
    r = again.reminder(full_check, today=date(2026, 12, 15))
    assert r["overdue"] is True and r["date"] == "2026-12-22"
    assert "DTSTART;VALUE=DATE:20261222" in r["ics"]


def test_report_calendar_link_downloads_the_ics(full_check, tmp_path):
    full_check["date"] = "2026-12-12T09:30:00"
    page = tmp_path / "r.html"
    page.write_text(build_report(full_check, report_url="http://127.0.0.1:5000/report/x",
                                 today=date(2026, 12, 13)), encoding="utf-8")
    cal = [h for h, *_ in node_links(page) if h.startswith("data:text/calendar")]
    assert len(cal) == 1
    ics = unquote(cal[0].split(",", 1)[1])
    assert ics == embedded(page.read_text(encoding="utf-8"))["check_again"]["reminder"]["ics"]
    parse_ics(ics)
    js = (ROOT / "report" / "script.js").read_text(encoding="utf-8")
    assert 'cal.setAttribute("download", r.filename)' in js


# ---------- helpers ----------
def embedded(html):
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(m.group(1))


def _node(page, *extra):
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to run the report's script")
    out = subprocess.run([node, str(Path(__file__).parent / "report_dom.js"), str(page), *extra],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout


def node_text(page):
    return _node(page).split("\n")


def node_links(page):
    return [tuple(x) for x in json.loads(_node(page, "--links"))]
