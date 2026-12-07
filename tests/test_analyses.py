"""5. Analyses from a saved check: competitors, sources, fixes."""
import json

from aivis.analysis.competitors import analyze_competitors, combine_exclusions
from aivis.analysis.fixes import FIX_HOW, analyze_fixes
from aivis.analysis.sources import analyze_sources


def copy(d):
    return json.loads(json.dumps(d))


# ---------- Competitors ----------
def test_top_competitor_merges_name_variants(saved_check):
    a = analyze_competitors(saved_check, exclude=[])
    assert a["answers"] == 3                       # the timed-out answer is left out
    assert a["grouping"]["method"] == "reused"     # saved grouping, no AI call
    top = a["top_competitor"]
    assert top["name"] == "CodeNest"
    assert top["variants"] == ["CodeNest", "CodeNest Academy"]
    assert (top["named"], top["us_named"], top["answers"]) == (3, 1, 3)
    assert [c["name"] for c in a["companies"]] == ["CodeNest", "Data Forge"]
    assert a["us"]["named"] == 1 and a["us"]["best_position"] == 1
    assert a["we_beat_everyone"] is False


def test_biggest_gap_question(saved_check):
    top = analyze_competitors(saved_check, exclude=[])["top_competitor"]
    assert [(g["question"][:14], g["us"], g["them"]) for g in top["grid"]] == [
        ("Which coding b", 1, 2), ("Where can I le", 0, 1)]
    # Both questions have a gap of 1; TODAY the first one wins the tie.
    assert top["biggest_gap"] == {"question": "Which coding bootcamp in Springfield should I join?",
                                  "us": 1, "them": 2, "margin": 1}


def test_excluded_company_is_left_out(saved_check):
    a = analyze_competitors(saved_check, exclude=["codenest academy", "Nobody Inc"])
    assert a["excluded"] == ["CodeNest"]           # matched through a merged variant
    assert a["exclude_not_found"] == ["Nobody Inc"]
    assert a["top_competitor"]["name"] == "Data Forge"


def test_combine_exclusions_drops_duplicates():
    names, where = combine_exclusions(("saved", ["AUB", "  aub "]), ("--exclude", ["AUB", "LAU"]))
    assert names == ["AUB", "LAU"]
    assert where == {"AUB": ["saved", "--exclude"], "LAU": ["--exclude"]}


# ---------- Sources ----------
def test_sources_analysis(saved_check):
    s = analyze_sources(saved_check)
    assert s["available"] is True
    assert s["our_domain"] == "brightpath.test"
    assert s["answers"] == 3 and s["answers_with_sources"] == 3
    assert s["top_domains"][0] == {"domain": "reviewhub.test", "answers": 3,
                                   "platforms": {"OpenAI": 2, "Gemini": 1}, "is_us": False}
    assert s["us"]["answers"] == 1
    assert s["us"]["pages"][0]["url"] == "https://brightpath.test/courses"
    assert s["competitor_not_us"]["answers"] == 2
    assert s["answers_with_redirect_sources"] == 1


def test_older_check_without_sources(saved_check):
    old = copy(saved_check)
    for r in old["records"]:
        del r["sources"]
    assert analyze_sources(old) == {
        "available": False, "message": "Run a new check to see the sites AI relied on."}


# ---------- Fixes ----------
def test_all_five_fix_types_in_priority_order(full_check):
    fixes = analyze_fixes(full_check)
    assert [f["type"] for f in fixes] == ["wrong", "question", "gap", "site", "missing"]
    for f in fixes:
        assert set(f) >= {"type", "title", "sentence", "proof", "how"}
        assert f["how"] == FIX_HOW[f["type"]]


def test_fix_details(full_check):
    fixes = {f["type"]: f for f in analyze_fixes(full_check)}
    assert fixes["wrong"]["proof"]["ai_says"] == "$9,000 per course"
    assert fixes["question"]["question"] == "Where can I learn data science in Springfield?"
    assert sorted(fixes["question"]["proof"]["named_instead"], key=lambda x: x["name"]) == [
        {"name": "CodeNest", "answers": 1}, {"name": "Data Forge", "answers": 1}]
    assert fixes["gap"]["title"] == "Close the gap with CodeNest"
    assert fixes["site"]["domain"] == "reviewhub.test"
    # The fixture has one timed-out answer: the sentence says only the others were read.
    assert fixes["missing"]["sentence"] == ("No AI answer that came back mentions this: "
                                            "Free career coaching for every graduate "
                                            "(1 answer didn't come back.)")


def test_fixes_skip_when_story_is_missing(full_check):
    d = copy(full_check)
    del d["story"]
    assert [f["type"] for f in analyze_fixes(d)] == ["question", "gap", "site"]


def test_fixes_skip_when_story_stopped(full_check):
    d = copy(full_check)
    d["story"] = {"status": "not_enough", "message": "too few answers"}
    assert "wrong" not in [f["type"] for f in analyze_fixes(d)]


def test_fixes_skip_when_sources_are_missing(full_check):
    d = copy(full_check)
    d["sources_analysis"] = {"available": False}
    assert "site" not in [f["type"] for f in analyze_fixes(d)]


def test_fixes_skip_when_analysis_is_missing(full_check):
    d = copy(full_check)
    del d["analysis"]
    assert [f["type"] for f in analyze_fixes(d)] == ["wrong", "site", "missing"]


def test_no_fixes_for_an_empty_check():
    assert analyze_fixes({}) == []


def test_no_gap_fix_when_we_are_ahead(full_check):
    d = copy(full_check)
    d["analysis"]["top_competitor"].update(named=1, us_named=2)
    assert "gap" not in [f["type"] for f in analyze_fixes(d)]


def test_unexpected_shape_is_skipped_not_raised(full_check):
    d = copy(full_check)
    d["story"]["differs_from_site"] = [{"no_text_key": True}]
    assert "wrong" not in [f["type"] for f in analyze_fixes(d)]
