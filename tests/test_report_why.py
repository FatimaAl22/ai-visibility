"""The report's "Why AI picks them" section, built from data["why"], read as the
person sees it (the report's real script under node; see tests/report_dom.js)."""
import re
from pathlib import Path

from aivis import storage
from test_failures import report_text

ROOT = Path(__file__).parent.parent
Q1 = "Which coding bootcamp in Springfield should I join?"
Q2 = "Where can I learn data science in Springfield?"
REPORT_FILE = "results/20260101-120000-brightpath-abc123.json"


def snippet(sid, company, platform, question, text):
    return {"id": sid, "company": company, "platform": platform, "question": question, "run": 1,
            "answer": f"{platform}|{question}|1", "text": text}


def item(key, text, answers, ids, quote):
    return {key: text, "answers": answers, "snippets": ids, "quote": quote, "quote_snippet": ids[0]}


def why():
    """A "why" as analyze_why saves it: us, then CodeNest and Data Forge."""
    return {
        "status": "ok", "model": "fake-why-model", "created": "2026-12-10T10:00:00",
        "snippets": [
            snippet("S1", "BrightPath", "OpenAI", Q1, "BrightPath runs hands-on bootcamps, but it is expensive."),
            snippet("S2", "CodeNest", "OpenAI", Q1, "CodeNest offers evening classes and a job guarantee."),
            snippet("S3", "CodeNest", "Gemini", Q2, "CodeNest has evening classes for people who work."),
            snippet("S4", "CodeNest", "Gemini", Q1, "CodeNest needs some programming experience."),
        ],
        "companies": [
            {"name": "BrightPath", "is_us": True, "snippets": 1, "answers_with_snippets": 1,
             "reasons": [item("reason", "hands-on bootcamps", 1, ["S1"], "runs hands-on bootcamps")],
             "cautions": [item("caution", "expensive", 1, ["S1"], "it is expensive")]},
            {"name": "CodeNest", "is_us": False, "snippets": 3, "answers_with_snippets": 3,
             "reasons": [item("reason", "evening classes", 2, ["S2", "S3"], "offers evening classes")],
             "cautions": [item("caution", "needs programming experience", 1, ["S4"],
                               "needs some programming experience")]},
            {"name": "Data Forge", "is_us": False, "snippets": 0, "answers_with_snippets": 0,
             "reasons": [], "cautions": []},
        ],
        "they_have_you_dont": [
            {"reason": "evening classes", "from": [{"company": "CodeNest", "reason": "evening classes"}]}],
        "our_cautions": [item("caution", "expensive", 1, ["S1"], "it is expensive")],
        "our_tone": {"tone": "positive", "quote": "runs hands-on bootcamps", "snippet": "S1"},
        "dropped": {"items": []},
    }


def section(lines):
    """The lines of the "Why AI picks them" section only."""
    i = lines.index("Why AI picks them")
    return lines[i + 1:lines.index("Can AI read your site?")]


def test_a_normal_why(full_check, tmp_path):
    full_check["why"] = why()
    s = section(report_text(full_check, tmp_path))
    # The fixture's Gemini answer timed out: said first, like the story section does.
    assert s.pop(0) == "Based on the 3 answers that came back. 1 didn't come back and isn't counted."
    # "They have, you don't" at the top, with the competitor and where it comes from.
    assert s[:6] == ["They have, you don't", "evening classes", "· CodeNest", "Where this comes from",
                     "CodeNest: evening classes", "“offers evening classes”"]
    assert s[6] == f"OpenAI, asked “{Q1}”"
    assert s[7:9] == ["Also said in:", f"Gemini, asked “{Q2}”"]
    # The tone, with its quote.
    t = s.index("Your tone")
    assert s[t + 1:t + 6] == ["negative", "neutral", "positive", "“runs hands-on bootcamps”",
                              f"OpenAI, asked “{Q1}”"]
    # Cards: you first, then the competitors, each with how many answers named it.
    us, cn, df = s.index("BrightPath (you)"), s.index("CodeNest"), s.index("Data Forge")
    assert us < cn < df and t < us
    assert s[us + 1] == "Named in 1 of 3 answers that came back"
    assert s[us + 2:us + 6] == ["hands-on bootcamps", "in 1 answer", "Why we say this", "“runs hands-on bootcamps”"]
    assert s[us + 7:us + 12] == ["AI warns about you:", "expensive", "in 1 answer", "Why we say this",
                                 "“it is expensive”"]
    assert s[cn + 1:cn + 4] == ["Named in 3 of 3 answers that came back", "evening classes", "in 2 answers"]
    # Cautions are a list of their own, after the reasons, never a reason.
    warn = s.index("AI warns:")
    assert cn < warn < df and s[warn + 1:warn + 3] == ["needs programming experience", "in 1 answer"]
    assert s[df + 1:df + 3] == ["Named in 2 of 3 answers that came back",
                                "AI didn't give clear reasons for this company."]
    assert "Coming soon" not in s


def test_a_failed_why(full_check, tmp_path):
    full_check["why"] = {"error": "TimeoutError: why AI picks them took longer than 120 seconds"}
    assert section(report_text(full_check, tmp_path)) == [
        "This part didn't run: TimeoutError: why AI picks them took longer than 120 seconds"]


def test_a_missing_why(full_check, tmp_path):
    full_check.pop("why")
    assert section(report_text(full_check, tmp_path)) == [
        f"No reasons for this check yet. Run: python check.py --rewhy {REPORT_FILE}"]


def test_a_skipped_why(full_check, tmp_path):
    full_check["why"] = {"status": "skipped", "reason": "there is no competitor analysis"}
    assert section(report_text(full_check, tmp_path)) == [
        "Why AI picks them was skipped: there is no competitor analysis."]


def test_the_banner_list_matches_aivis():
    """report/script.js has its own copy of the analyses list: same keys, names,
    commands and order as aivis/storage.py."""
    js = (ROOT / "report" / "script.js").read_text(encoding="utf-8")
    block = re.search(r"const ANALYSES = \[(.*?)\];", js, re.S).group(1)
    in_report = [tuple(x) for x in re.findall(r'\["([^"]+)", "([^"]+)", "([^"]+)"\]', block)]
    assert in_report == [tuple(a) for a in storage.ANALYSES]
    assert ("why", "why AI picks them", "--rewhy") in in_report


def test_the_section_uses_text_only():
    """Data goes into the page as text, never as HTML."""
    js = (ROOT / "report" / "script.js").read_text(encoding="utf-8")
    code = js[js.index("function buildWhy("):js.index("function buildReadable(")]
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code
