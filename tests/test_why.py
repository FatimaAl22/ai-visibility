"""Why AI picks them (aivis/analysis/why.py): the snippets about us and the top
competitors, one model call, and the evidence check done in code."""
import json
import sys
import time
import types

import pytest

from aivis import config, pipeline
from aivis.analysis import why
from aivis.analysis.why import analyze_why, clean_text, collect_snippets, pick_companies, rewhy_file, run_why
from aivis.providers import openai as openai_provider
from aivis.storage import load_results, save_results
from conftest import openai_text
from test_saving import offline_check  # noqa: F401  (a fixture: run_check with fake platforms)

ANSWER_1 = ("1. **BrightPath** ([brightpath.test](https://brightpath.test/?utm_source=openai)) - "
            "hands-on bootcamps with job support.\n"
            "2. **CodeNest** - evening classes &amp; weekend workshops.\n"
            "3. **DataForge** - free online courses.")
ANSWER_2 = ("BrightPath offers hands-on bootcamps in Springfield. CodeNest has evening classes "
            "for working adults.https://codenest.test/courses DataForge is cheap [1].")
FAILED = "BrightPath is terrible, avoid it. CodeNest is a scam."
ANSWER_3 = ("CodeNest runs evening classes and has a job guarantee. "
            "Students like CodeNest for its evening classes.")


def record(platform, question, run, answer, error=None):
    return {"platform": platform, "question": question, "run": run, "answer": answer,
            "error": error, "position": 1 if "BrightPath" in answer else None}


def check(analysis="default"):
    data = {"brand": "BrightPath", "website": "brightpath.test",
            "profile": {"match_names": ["brightpath"]},
            "records": [record("OpenAI", "Best bootcamp?", 1, ANSWER_1),
                        record("Gemini", "Best bootcamp?", 1, ANSWER_2),
                        record("OpenAI", "Best bootcamp?", 2, FAILED, error="timed out after 45s"),
                        record("OpenAI", "Evening classes?", 1, ANSWER_3)]}
    if analysis == "default":
        analysis = {"companies": [{"name": "CodeNest", "variants": ["CodeNest", "Code Nest"]},
                                  {"name": "Left Out Co", "variants": ["Left Out Co"]},
                                  {"name": "DataForge", "variants": ["DataForge"]},
                                  {"name": "Fourth Co", "variants": ["Fourth Co"]},
                                  {"name": "Fifth Co", "variants": ["Fifth Co"]}],
                    "excluded": ["Left Out Co"]}
    if analysis is not None:
        data["analysis"] = analysis
    return data


def ids(data):
    """snippet text start -> id, for writing fake replies."""
    companies, _ = pick_companies(data)
    snippets = collect_snippets(data, companies)

    def sid(start):
        return next(s["id"] for s in snippets if s["text"].startswith(start))
    return sid, snippets


def good_reply(sid):
    return {
        "companies": [
            {"name": "BrightPath", "reasons": [
                {"reason": "hands-on bootcamps", "snippets": [sid("BrightPath - hands-on"), sid("BrightPath offers")],
                 "quote": "hands-on   bootcamps"}]},          # extra spaces: still found
            {"name": "CodeNest", "reasons": [
                {"reason": "evening classes",
                 "snippets": [sid("CodeNest - evening"), sid("CodeNest has"), sid("CodeNest runs"),
                              sid("Students like CodeNest")],
                 "quote": "evening classes for working adults"},
                {"reason": "job guarantee", "snippets": [sid("CodeNest runs")], "quote": "has a job guarantee"}]},
            {"name": "DataForge", "reasons": [
                {"reason": "free online courses", "snippets": [sid("DataForge - free")],
                 "quote": "free online courses"}]},
        ],
        "they_have_you_dont": [
            {"reason": "evening classes", "from": [{"company": "CodeNest", "reason": "evening classes"}]},
            {"reason": "job guarantee", "from": [{"company": "CodeNest", "reason": "job guarantee"}]}],
        "our_tone": {"tone": "positive", "snippet": sid("BrightPath offers"),
                     "quote": "offers hands-on bootcamps"},
    }


def reply_with(fake_ai, obj):
    fake_ai.openai.responses.reply(openai_text(json.dumps(obj)))


def company(result, name):
    return next(c for c in result["companies"] if c["name"] == name)


# ---------- which companies, which snippets ----------
def test_us_and_the_top_three_competitors_without_the_left_out_one():
    companies, why_not = pick_companies(check())
    assert why_not is None
    assert [c["name"] for c in companies] == ["BrightPath", "CodeNest", "DataForge", "Fourth Co"]
    assert companies[0]["is_us"]


def test_html_entities_and_glued_links_are_cleaned():
    _, snippets = ids(check())
    texts = [s["text"] for s in snippets]
    assert "CodeNest - evening classes & weekend workshops." in texts
    assert "CodeNest has evening classes for working adults." in texts
    assert "BrightPath - hands-on bootcamps with job support." in texts   # citation link gone
    assert "DataForge is cheap." in texts                                  # [1] gone
    assert not any("http" in t or "&amp;" in t or "utm_source" in t for t in texts)


JOINT = ("| Program | Best for |\n"
         "|---|:--:|\n"
         "| CodeNest + BrightPath | A joint evening bootcamp with mentors |\n"
         "| CodeNest | Weekend workshops |\n\n"
         "- **CodeNest / BrightPath Bootcamps:** project-based learning in Springfield.")


def test_a_joint_entry_is_used_for_us_not_for_the_competitor():
    data = check()
    data["records"].append(record("Gemini", "Evening classes?", 1, JOINT))
    _, snippets = ids(data)
    ours = [s["text"] for s in snippets if s["company"] == "BrightPath"]
    theirs = [s["text"] for s in snippets if s["company"] == "CodeNest"]
    assert "CodeNest + BrightPath - A joint evening bootcamp with mentors" in ours
    assert "CodeNest / BrightPath Bootcamps: project-based learning in Springfield." in ours
    assert not any("BrightPath" in t for t in theirs)              # no joint entry for CodeNest
    assert "CodeNest - Weekend workshops" in theirs                 # its own row still counts


# Shaped like the real Gemini answer: category headings, then one list entry per
# company with indented sub-items.
ENTRIES = (
    "The top providers include:\n\n---\n\n"
    "### 1. Specialized Hubs & Bootcamps (Best for Hands-On Skills)\n"
    "* **BrightPath (in partnership with CodeNest):**  \n"
    "  * **Overview:** BrightPath is widely regarded as the premier bootcamp in the region.  \n"
    "  * **What they offer:** Intensive bootcamps and NLP tracks. They partner frequently with "
    "**CodeNest** (a local community) to provide subsidized workshops for residents.\n"
    "  * **Best for:** Developers who want practical coding experience.\n\n"
    "* **Northside Academy:**  \n"
    "  * **Overview:** A coding academy offering practical training.\n"
    "  * **What they offer:** Evening classes run together with CodeNest mentors.\n\n"
    "### 2. Community Programs\n"
    "* **CodeNest**\n"
    "  * **Why it stands out:** One of the most active tech communities, with meetups and "
    "direct access to hiring managers.\n\n"
    "Overall, CodeNest and DataForge are both good value.")


def entries_check():
    data = check()
    data["records"] = [dict(record("Gemini", "Best bootcamp?", 1, ENTRIES),
                            brands=["BrightPath", "CodeNest", "Northside Academy", "DataForge"])]
    return data


def texts_for(snippets, company):
    return [s["text"] for s in snippets if s["company"] == company]


def test_a_partner_line_under_our_entry_is_ours_only():
    _, snippets = ids(entries_check())
    ours, theirs = texts_for(snippets, "BrightPath"), texts_for(snippets, "CodeNest")
    partner = [t for t in ours if t.startswith("What they offer: Intensive bootcamps")]
    assert partner and "They partner frequently with CodeNest" in partner[0]
    assert not any("partner frequently" in t for t in theirs)
    # The sub-items that don't name us are ours too, as they sit under our entry.
    assert "Best for: Developers who want practical coding experience." in ours


def test_lines_under_another_companys_entry_are_nobodys():
    # Northside Academy isn't compared; its line naming CodeNest is still Northside's.
    _, snippets = ids(entries_check())
    assert not any("Evening classes run together" in s["text"] for s in snippets)


def test_lines_under_a_competitor_entry_are_the_competitors():
    _, snippets = ids(entries_check())
    theirs = texts_for(snippets, "CodeNest")
    assert "CodeNest: Why it stands out: One of the most active tech communities, with meetups and " \
           "direct access to hiring managers." in theirs
    assert not any("active tech communities" in t for t in texts_for(snippets, "BrightPath"))


def test_a_heading_entry_owns_its_paragraph():
    answer = ("## CodeNest\nEvening classes for adults, and BrightPath sends students there.\n\n"
              "## DataForge\nFree online courses.")
    data = check()
    data["records"] = [record("OpenAI", "Evening classes?", 1, answer)]
    _, snippets = ids(data)
    assert texts_for(snippets, "CodeNest") == [
        "CodeNest: Evening classes for adults, and BrightPath sends students there."]
    assert texts_for(snippets, "BrightPath") == []
    assert texts_for(snippets, "DataForge") == ["DataForge: Free online courses."]


def test_a_paragraph_after_a_numbered_list_ends_the_last_entry():
    # As in a real OpenAI answer: the closing paragraph isn't part of the last item.
    answer = ("1. **DataForge Online Certificate - best for foundations**\n"
              "   - A six-month online certificate.\n\n"
              "**My pick:** Start with DataForge.\n\n"
              "One option I'd treat cautiously: CodeNest lists a discounted bootcamp for $200.")
    data = check()
    data["records"] = [record("OpenAI", "Evening classes?", 1, answer)]
    _, snippets = ids(data)
    assert texts_for(snippets, "CodeNest") == [
        "One option I'd treat cautiously: CodeNest lists a discounted bootcamp for $200."]
    assert not any("CodeNest" in t for t in texts_for(snippets, "DataForge"))


def test_a_line_outside_every_entry_goes_to_the_companies_it_names():
    _, snippets = ids(entries_check())
    assert "Overall, CodeNest and DataForge are both good value." in texts_for(snippets, "CodeNest")
    assert "Overall, CodeNest and DataForge are both good value." in texts_for(snippets, "DataForge")


def test_an_answer_with_no_entries_keeps_the_sentence_rule():
    # ANSWER_2 is plain sentences: each sentence goes to the company it names.
    data = check()
    data["records"] = [record("Gemini", "Best bootcamp?", 1, ANSWER_2)]
    _, snippets = ids(data)
    assert texts_for(snippets, "BrightPath") == ["BrightPath offers hands-on bootcamps in Springfield."]
    assert texts_for(snippets, "CodeNest") == ["CodeNest has evening classes for working adults."]


def test_table_separators_are_removed():
    data = check()
    data["records"].append(record("Gemini", "Evening classes?", 1, JOINT))
    _, snippets = ids(data)
    assert not any("|" in s["text"] or "---" in s["text"] or "--:" in s["text"] for s in snippets)
    assert clean_text("| A | B | C |") == "A - B - C"
    assert clean_text("|---|:--:|") == ""


def test_clean_text_examples():
    assert clean_text("A &amp; B &amp;amp; C") == "A & B & C"
    assert clean_text("Great courses ([site.com](https://site.com/x?utm_source=openai)).") == "Great courses."
    assert clean_text("See [the site](https://x.test) now") == "See the site now"
    assert clean_text("bootcamps.https://zaka.ai/x and more www.zaka.ai") == "bootcamps. and more"
    assert clean_text("Cheap [cite: 2, 3] and good [4].") == "Cheap and good."


def test_failed_answers_are_not_used(fake_ai):
    data = check()
    _, snippets = ids(data)
    assert not any("terrible" in s["text"] or "scam" in s["text"] for s in snippets)
    sid, _ = ids(data)
    reply_with(fake_ai, good_reply(sid))
    analyze_why(data)
    sent = fake_ai.openai.responses.calls[0]["input"]
    assert "terrible" not in sent and "scam" not in sent


def test_snippets_keep_id_platform_and_question_and_are_capped(monkeypatch):
    s = ids(check())[1][0]
    assert {"id", "company", "platform", "question", "run", "answer", "text"} <= set(s)
    monkeypatch.setattr(config, "WHY_MAX_SNIPPETS", 2)
    _, snippets = ids(check())
    assert sum(1 for s in snippets if s["company"] == "CodeNest") == 2
    # One per answer first: the two kept come from two different answers.
    assert len({s["answer"] for s in snippets if s["company"] == "CodeNest"}) == 2


# ---------- the call and the evidence check ----------
def test_a_normal_reply(fake_ai):
    data = check()
    sid, _ = ids(data)
    reply_with(fake_ai, good_reply(sid))
    w = analyze_why(data)

    call = fake_ai.openai.responses.calls[0]
    assert call["model"] == config.WHY_MODEL == "gpt-6-luna"
    assert "tools" not in call
    assert call["text"] == {"format": {"type": "json_object"}}
    assert w["status"] == "ok"
    assert [c["name"] for c in w["companies"]] == ["BrightPath", "CodeNest", "DataForge", "Fourth Co"]
    us = company(w, "BrightPath")
    assert us["is_us"] and us["reasons"] == [{
        "reason": "hands-on bootcamps", "answers": 2,
        "snippets": [sid("BrightPath - hands-on"), sid("BrightPath offers")],
        "quote": "hands-on bootcamps", "quote_snippet": sid("BrightPath - hands-on")}]
    assert [r["reason"] for r in company(w, "CodeNest")["reasons"]] == ["evening classes", "job guarantee"]
    assert company(w, "Fourth Co")["reasons"] == []
    assert w["they_have_you_dont"] == [
        {"reason": "evening classes", "from": [{"company": "CodeNest", "reason": "evening classes"}]},
        {"reason": "job guarantee", "from": [{"company": "CodeNest", "reason": "job guarantee"}]}]
    assert w["our_tone"] == {"tone": "positive", "quote": "offers hands-on bootcamps",
                             "snippet": sid("BrightPath offers")}
    assert w["dropped"] == {"snippet_ids": 0, "reasons": 0, "they_have_you_dont": 0, "tone": 0,
                            "cautions": 0, "items": []}
    assert all(c["cautions"] == [] for c in w["companies"]) and w["our_cautions"] == []


def test_counts_are_distinct_answers(fake_ai):
    data = check()
    sid, _ = ids(data)
    reply_with(fake_ai, good_reply(sid))
    w = analyze_why(data)
    evening = company(w, "CodeNest")["reasons"][0]
    assert len(evening["snippets"]) == 4     # two of them from the same answer
    assert evening["answers"] == 3


def test_an_invented_quote_is_dropped(fake_ai):
    data = check()
    sid, _ = ids(data)
    reply = good_reply(sid)
    reply["companies"][1]["reasons"][1]["quote"] = "the only school with a job guarantee"
    reply["our_tone"]["quote"] = "the best bootcamp in the world"
    reply_with(fake_ai, reply)
    w = analyze_why(data)
    assert [r["reason"] for r in company(w, "CodeNest")["reasons"]] == ["evening classes"]
    # The gap that came from the dropped reason goes too.
    assert [g["reason"] for g in w["they_have_you_dont"]] == ["evening classes"]
    assert w["our_tone"] is None
    d = w["dropped"]
    assert (d["snippet_ids"], d["reasons"], d["they_have_you_dont"], d["tone"]) == (0, 1, 1, 1)
    # Every dropped item, with why.
    assert [(i["kind"], i["why"]) for i in d["items"]] == [
        ("reason", "the quote isn't in the snippets it cites"),
        ("they have, you don't", "none of the competitor reasons it comes from was kept"),
        ("tone", "the quote isn't in the snippet")]
    assert d["items"][0]["company"] == "CodeNest" and d["items"][0]["reason"] == "job guarantee"
    assert d["items"][1]["comes_from"] == ["CodeNest: job guarantee"]


def test_a_quote_from_a_snippet_it_doesnt_cite_is_dropped(fake_ai):
    data = check()
    sid, _ = ids(data)
    reply = good_reply(sid)
    # The words are in S(CodeNest has ...), but the reason only cites another snippet.
    reply["companies"][1]["reasons"][1] = {"reason": "for adults", "snippets": [sid("CodeNest runs")],
                                           "quote": "for working adults"}
    reply["they_have_you_dont"] = []
    reply_with(fake_ai, reply)
    w = analyze_why(data)
    assert [r["reason"] for r in company(w, "CodeNest")["reasons"]] == ["evening classes"]


def test_a_bad_snippet_id_is_dropped(fake_ai):
    data = check()
    sid, _ = ids(data)
    reply = good_reply(sid)
    reply["companies"][0]["reasons"][0]["snippets"] = ["S99", sid("BrightPath offers")]
    reply["companies"][0]["reasons"][0]["quote"] = "offers hands-on bootcamps"
    reply["companies"][2]["reasons"] = [   # only a bad id, and an id about another company
        {"reason": "cheap", "snippets": ["S99"], "quote": "cheap"},
        {"reason": "evening classes", "snippets": [sid("CodeNest has")], "quote": "evening classes"}]
    reply_with(fake_ai, reply)
    w = analyze_why(data)
    assert company(w, "BrightPath")["reasons"][0]["snippets"] == [sid("BrightPath offers")]
    assert company(w, "BrightPath")["reasons"][0]["answers"] == 1
    assert company(w, "DataForge")["reasons"] == []
    assert w["dropped"]["snippet_ids"] == 3 and w["dropped"]["reasons"] == 2
    assert [(i["kind"], i.get("snippet"), i["why"]) for i in w["dropped"]["items"]] == [
        ("snippet id", "S99", "no such snippet"),
        ("snippet id", "S99", "no such snippet"),
        ("reason", None, "no valid snippet cited"),
        ("snippet id", sid("CodeNest has"), "the snippet is about CodeNest"),
        ("reason", None, "no valid snippet cited")]


def test_names_written_differently_in_the_reply_still_match(fake_ai):
    # As the real zaka.ai run showed: the model may not copy the names exactly.
    data = check()
    sid, _ = ids(data)
    reply = good_reply(sid)
    reply["companies"][0]["name"] = "BrightPath (us)"
    reply["companies"][1]["name"] = "Code Nest"              # a merged variant
    reply["companies"][2]["name"] = "DataForge Academy (DF)"  # longer, with brackets
    reply["companies"].append({"name": "Some Other School", "reasons": [
        {"reason": "cheap", "snippets": [sid("DataForge is")], "quote": "cheap"}]})
    reply["they_have_you_dont"][0]["from"][0]["company"] = "codenest"
    reply_with(fake_ai, reply)
    w = analyze_why(data)
    assert [len(c["reasons"]) for c in w["companies"]] == [1, 2, 1, 0]
    assert len(w["they_have_you_dont"]) == 2
    assert w["dropped"]["companies_not_matched"] == ["Some Other School"]
    assert w["dropped"]["reasons"] == 1
    assert w["dropped"]["items"] == [{"kind": "company", "company": "Some Other School", "reasons": 1,
                                      "cautions": 0, "why": "the name is none of the companies compared"}]
    assert w["reply"] == reply   # kept as received, to check the evidence check


# ---------- cautions ----------
CAUTION_ANSWER = ("1. **DataForge** - free online courses.\n"
                  "2. One option I'd treat cautiously: **CodeNest** lists a discounted bootcamp, "
                  "but participants should be comfortable with programming.\n"
                  "3. **BrightPath** - hands-on bootcamps, but expensive for beginners.")


def caution_check():
    data = check()
    data["records"].append(record("Gemini", "Evening classes?", 1, CAUTION_ANSWER))
    return data


def caution_reply(sid):
    reply = good_reply(sid)
    reply["companies"][0]["cautions"] = [
        {"caution": "expensive for beginners", "snippets": [sid("BrightPath - hands-on bootcamps, but")],
         "quote": "expensive for beginners"}]
    reply["companies"][1]["cautions"] = [
        {"caution": "needs programming experience", "snippets": [sid("One option I'd treat cautiously")],
         "quote": "participants should be comfortable with programming"}]
    return reply


def test_a_caution_goes_to_cautions_not_reasons(fake_ai):
    data = caution_check()
    sid, _ = ids(data)
    reply_with(fake_ai, caution_reply(sid))
    w = analyze_why(data)
    code = company(w, "CodeNest")
    assert [r["reason"] for r in code["reasons"]] == ["evening classes", "job guarantee"]
    assert code["cautions"] == [{"caution": "needs programming experience", "answers": 1,
                                 "snippets": [sid("One option I'd treat cautiously")],
                                 "quote": "participants should be comfortable with programming",
                                 "quote_snippet": sid("One option I'd treat cautiously")}]
    # Ours are shown on their own: what AI warns people about us.
    assert [x["caution"] for x in w["our_cautions"]] == ["expensive for beginners"]
    assert w["our_cautions"] == company(w, "BrightPath")["cautions"]


def test_a_caution_never_appears_in_they_have_you_dont(fake_ai):
    data = caution_check()
    sid, _ = ids(data)
    reply = caution_reply(sid)
    reply["they_have_you_dont"].append(
        {"reason": "needs programming experience",
         "from": [{"company": "CodeNest", "reason": "needs programming experience"}]})
    reply_with(fake_ai, reply)
    w = analyze_why(data)
    assert "needs programming experience" not in [g["reason"] for g in w["they_have_you_dont"]]
    assert {"kind": "they have, you don't", "reason": "needs programming experience",
            "comes_from": ["CodeNest: needs programming experience"],
            "why": "it comes from a caution, not a reason"} in w["dropped"]["items"]


def test_a_caution_given_as_a_reason_too_is_not_a_reason(fake_ai):
    data = caution_check()
    sid, _ = ids(data)
    reply = caution_reply(sid)
    reply["companies"][1]["reasons"].append(   # the model lists the same thing twice
        {"reason": "programming background", "snippets": [sid("One option I'd treat cautiously")],
         "quote": "participants should be comfortable with programming"})
    reply["they_have_you_dont"].append(
        {"reason": "programming background", "from": [{"company": "CodeNest", "reason": "programming background"}]})
    reply_with(fake_ai, reply)
    w = analyze_why(data)
    assert "programming background" not in [r["reason"] for r in company(w, "CodeNest")["reasons"]]
    assert "programming background" not in [g["reason"] for g in w["they_have_you_dont"]]
    assert {"kind": "reason", "company": "CodeNest", "reason": "programming background",
            "why": "it is also given as a caution"} in w["dropped"]["items"]


def test_a_caution_needs_the_same_proof(fake_ai):
    data = caution_check()
    sid, _ = ids(data)
    reply = caution_reply(sid)
    reply["companies"][1]["cautions"][0]["quote"] = "a scam"   # not in the snippet
    reply_with(fake_ai, reply)
    w = analyze_why(data)
    assert company(w, "CodeNest")["cautions"] == []
    assert w["dropped"]["cautions"] == 1
    assert any(i["kind"] == "caution" and i["why"] == "the quote isn't in the snippets it cites"
               for i in w["dropped"]["items"])


def test_the_prompt_asks_for_cautions_apart_from_reasons(fake_ai):
    data = caution_check()
    sid, _ = ids(data)
    reply_with(fake_ai, caution_reply(sid))
    analyze_why(data)
    instructions = fake_ai.openai.responses.calls[0]["instructions"]
    assert '"cautions"' in instructions and "never reasons" in instructions
    assert "never to a caution" in instructions


def test_a_gap_keeps_only_reasons_that_were_kept(fake_ai):
    data = check()
    sid, _ = ids(data)
    reply = good_reply(sid)
    reply["they_have_you_dont"] = [{"reason": "classes at night", "from": [
        {"company": "CodeNest", "reason": "evening classes"},
        {"company": "CodeNest", "reason": "made-up reason"}]}]
    reply_with(fake_ai, reply)
    w = analyze_why(data)
    assert w["they_have_you_dont"] == [
        {"reason": "classes at night", "from": [{"company": "CodeNest", "reason": "evening classes"}]}]


# ---------- skipped and failed ----------
@pytest.mark.parametrize("analysis, reason", [
    (None, "there is no competitor analysis"),
    ({"error": "didn't run: the check hit its overall time limit (30 minutes)"},
     "the competitor analysis didn't run (didn't run: the check hit its overall time limit (30 minutes))"),
    ({"companies": [], "excluded": []}, "the answers named no other companies"),
])
def test_no_competitor_analysis_is_skipped_with_a_reason(analysis, reason):
    w = analyze_why(check(analysis))      # no AI call (none is queued)
    assert w["status"] == "skipped" and w["reason"] == reason


def test_the_call_failing_is_saved_with_the_reason(fake_ai, tmp_path):
    path = tmp_path / "check.json"
    save_results(check(), str(path))
    fake_ai.openai.responses.reply(RuntimeError("Service unavailable"))
    w = rewhy_file(str(path))
    assert w == {"error": "RuntimeError: Service unavailable"}
    assert load_results(str(path))["why"] == {"error": "RuntimeError: Service unavailable"}


def test_the_call_timing_out_is_saved_with_the_reason(monkeypatch):
    def slow(**kwargs):
        time.sleep(2)
    monkeypatch.setattr(openai_provider, "openai_client",
                        types.SimpleNamespace(responses=types.SimpleNamespace(create=slow)))
    monkeypatch.setattr(config, "WHY_TIME_LIMIT", 0.2)
    w = run_why(check())
    assert w == {"error": "TimedOut: why AI picks them timed out after 0.2s"}


def test_a_reply_that_isnt_json_is_saved_as_failed(fake_ai):
    fake_ai.openai.responses.reply(openai_text("Sorry, I can't help with that."))
    assert run_why(check())["error"].startswith("ValueError")


# ---------- --rewhy and the pipeline ----------
def test_rewhy_rebuilds_a_saved_check_and_keeps_the_old_one(fake_ai, tmp_path, monkeypatch, capsys):
    from aivis import cli
    data = check()
    data["why"] = {"error": "RuntimeError: old"}
    path = tmp_path / "check.json"
    save_results(data, str(path))
    sid, _ = ids(data)
    reply_with(fake_ai, good_reply(sid))
    monkeypatch.setattr(sys, "argv", ["check.py", "--rewhy", str(path)])
    cli.main()
    saved = load_results(str(path))
    assert saved["why"]["status"] == "ok" and saved["why_previous"] == {"error": "RuntimeError: old"}
    out = capsys.readouterr().out
    assert "=== WHY AI PICKS THEM" in out and "hands-on bootcamps" in out
    assert "THEY HAVE, YOU DON'T" in out and "YOUR TONE: positive" in out


def test_pipeline_runs_it_after_the_competitor_analysis_and_saves_it(offline_check, monkeypatch):
    seen = {}
    monkeypatch.setattr(pipeline, "analyze_competitors",
                        lambda data, exclude: {"companies": [{"name": "CodeNest", "variants": ["CodeNest"]}]})

    def fake_run_why(data):
        seen["analysis"] = data.get("analysis")
        return {"status": "ok", "companies": []}
    monkeypatch.setattr(pipeline, "run_why", fake_run_why)
    results = offline_check()
    assert seen["analysis"]["companies"][0]["name"] == "CodeNest"   # ran after it
    assert load_results(results["file"])["why"] == {"status": "ok", "companies": []}


def test_pipeline_without_the_analysis_saves_why_as_skipped(offline_check):
    results = offline_check()   # the competitor analysis is stubbed as failed: no AI call
    w = load_results(results["file"])["why"]
    assert w["status"] == "skipped" and w["reason"] == "the competitor analysis didn't run (stub)"
