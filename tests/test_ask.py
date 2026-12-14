"""Ask AI yourself: the extra questions (written in the same call as the asked
ones, checked by the same rules, never asked) and the report section that lists
every question with our result, a Copy button and links that open it filled in."""
import re
from pathlib import Path
from urllib.parse import quote

import pytest

from aivis import config, profile
from conftest import chat_json
from report import build_report
from test_failures import report_text
from test_saving import offline_check, saved  # noqa: F401  (offline_check is a fixture)

ROOT = Path(__file__).parent.parent
LOC = "Springfield, Freedonia"
SITE = ("BrightPath runs coding bootcamps in Springfield. " * 12, ["https://brightpath.test/"])
ASKED = ["best coding bootcamps in Springfield, Freedonia",
         "top-rated data science courses in Springfield, Freedonia",
         "who offers evening coding classes in Springfield, Freedonia",
         "recommend coding bootcamps for beginners in Springfield, Freedonia",
         "which company offers corporate coding training in Springfield, Freedonia",
         "best affordable programming schools in Springfield, Freedonia"]
EXTRAS = ["best weekend coding courses in Springfield, Freedonia",
          "which bootcamp is best for career changers in Springfield, Freedonia",
          "top web development schools in Springfield, Freedonia",
          "recommend online coding programs in Springfield, Freedonia"]


def company():
    return {"site": SITE, "detected": None, "warnings": []}


def reply(extras):
    return chat_json({"name": "BrightPath", "summary": "Coding bootcamps.", "location": LOC,
                      "category": "coding bootcamp", "questions": ASKED, "extra_questions": extras})


def prep(fake_ai, extras):
    fake_ai.openai.chat.completions.reply(reply(extras))
    return profile.prepare_check("brightpath.test", name="BrightPath", location=LOC, company=company())


# ---------- The extra questions ----------
def test_extras_come_from_the_same_call(fake_ai):
    p = prep(fake_ai, EXTRAS)
    assert p["questions"] == ASKED and p["extra_questions"] == EXTRAS
    assert len(fake_ai.openai.chat.completions.calls) == 1        # no new AI call
    asked_for = " ".join(m["content"] for m in fake_ai.openai.chat.completions.calls[0]["messages"]
                         if m["role"] == "system")
    assert f'"extra_questions": exactly {config.EXTRA_QUESTIONS} more questions' in asked_for
    assert "extra_questions" not in p["profile"]                  # saved once, at the top


def test_an_extra_breaking_a_rule_is_dropped(fake_ai):
    bad = ["best BrightPath courses in Springfield, Freedonia",     # names the company
           "best coding bootcamps near me",                         # vague place, no location
           "how much does a bootcamp cost in Springfield, Freedonia",  # a price question
           ASKED[0]]                                                # one we already ask
    p = prep(fake_ai, bad + EXTRAS[:2])
    assert p["extra_questions"] == EXTRAS[:2]
    assert p["questions"] == ASKED                                  # the asked ones are untouched


def test_all_extras_failing_gives_an_empty_list(fake_ai):
    assert prep(fake_ai, ["best BrightPath courses in Springfield, Freedonia"])["extra_questions"] == []
    assert prep(fake_ai, "not a list")["extra_questions"] == []


def test_no_more_extras_than_the_setting(fake_ai, monkeypatch):
    monkeypatch.setattr(config, "EXTRA_QUESTIONS", 2)
    assert prep(fake_ai, EXTRAS)["extra_questions"] == EXTRAS[:2]


def test_questions_txt_gives_no_extras(monkeypatch):
    monkeypatch.setattr(profile, "GENERATE_QUESTIONS", False)   # no AI call at all
    p = profile.prepare_check("brightpath.test", name="BrightPath", location=LOC, company=company())
    assert p["questions_source"] == "questions.txt" and p["extra_questions"] == []


def test_extras_are_saved_and_never_asked(offline_check, results_dir, monkeypatch):
    from test_saving import prepared, fake_ask
    from aivis import pipeline
    asked = []
    monkeypatch.setitem(pipeline.ALL_PLATFORMS, "gemini",
                        ("Gemini", lambda q: asked.append(q) or fake_ask(q)))
    p = prepared()
    p["extra_questions"] = EXTRAS[:2]
    offline_check(prepared=p)
    d = saved(results_dir)
    assert d["extra_questions"] == EXTRAS[:2]
    assert asked and not set(asked) & set(EXTRAS)


def test_an_old_prepared_check_saves_none(offline_check, results_dir):
    offline_check()                       # prepared without "extra_questions"
    assert saved(results_dir)["extra_questions"] == []


# ---------- The report section ----------
ODD = "best courses for Q&A bots? في بيروت"


def section(lines):
    i = lines.index("Ask AI yourself")
    return lines[i + 1:]


def test_the_section_shows_results_and_buttons(full_check, tmp_path):
    full_check["extra_questions"] = ["best weekend coding courses in Springfield"]
    s = section(report_text(full_check, tmp_path))
    q1, q2 = full_check["questions"]
    assert s[0] == ("Paste these into ChatGPT, Gemini, Claude or Google and see who comes up. "
                    "ChatGPT, Perplexity and Google open with the question filled in.")
    assert s[1] == "The questions we asked"
    item = ["Copy", "Ask ChatGPT", "Ask Perplexity", "Search Google"]
    # From the per-question counts: the fixture's Q1 was named once in 2 answers, and its
    # Gemini answer to Q2 timed out.
    per = {q["question"]: q for q in full_check["summary"]["per_question"]}
    assert s[2:4] == [q1, f"We tested this: you were named in {per[q1]['named']} of "
                          f"{per[q1]['answers']} answer{'' if per[q1]['answers'] == 1 else 's'}" +
                      (f" ({per[q1]['failed'] + per[q1]['timed_out']} didn't come back)"
                       if per[q1]['failed'] + per[q1]['timed_out'] else "")]
    assert s[4:8] == item and s[8] == q2
    assert s[14:21] == ["More questions to try", "best weekend coding courses in Springfield",
                        "Not tested yet"] + item


def test_no_answers_came_back_for_a_question(full_check, tmp_path):
    q = full_check["questions"][0]
    for r in full_check["summary"]["per_question"]:
        if r["question"] == q:
            r.update(named=0, answers=0, failed=1, timed_out=1)
    s = section(report_text(full_check, tmp_path))
    assert s[s.index(q) + 1] == "We tested this: no answers came back"


def test_links_are_encoded(full_check, tmp_path):
    """Run the real script in node and read each link's href as built."""
    full_check["extra_questions"] = [ODD]
    bases = ("https://chatgpt.com/?q=", "https://www.perplexity.ai/search?q=", "https://www.google.com/search?q=")
    hrefs = [h for h in report_hrefs(full_check, tmp_path) if h[0].startswith(bases)]
    assert len(hrefs) == 3 * (len(full_check["questions"]) + 1)
    enc = quote(ODD, safe="-_.!~*'()")          # what encodeURIComponent gives
    assert "Q%26A%20bots%3F%20" in enc and "%D9%81" in enc
    assert {"https://chatgpt.com/?q=" + enc, "https://www.perplexity.ai/search?q=" + enc,
            "https://www.google.com/search?q=" + enc} <= set(h for h, _, _ in hrefs)
    assert all(t == "_blank" and r == "noopener noreferrer" for _, t, r in hrefs)


def test_an_old_check_without_extras(full_check, tmp_path):
    full_check.pop("extra_questions", None)
    s = section(report_text(full_check, tmp_path))
    assert "More questions to try" not in s and "Not tested yet" not in s
    assert s.count("Copy") == len(full_check["questions"])


def test_printing_hides_the_buttons_and_links():
    css = (ROOT / "report" / "style.css").read_text(encoding="utf-8")
    printing = css[css.index("@media print"):]
    assert re.search(r"\.ask-actions\s*\{\s*display:\s*none !important;", printing)
    js = (ROOT / "report" / "script.js").read_text(encoding="utf-8")
    code = js[js.index("function buildAsk("):js.index("function buildReadable(")]
    assert 'el("div", "ask-actions")' in code     # Copy and every link sit inside it
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code


# ---------- helper: the hrefs the script builds ----------
def report_hrefs(data, tmp_path):
    import json
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to run the report's script")
    page = tmp_path / "report.html"
    page.write_text(build_report(data), encoding="utf-8")
    out = subprocess.run([node, str(Path(__file__).parent / "report_dom.js"), str(page), "--links"],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return [tuple(x) for x in json.loads(out.stdout)]
