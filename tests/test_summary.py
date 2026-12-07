"""8. Summary counts: how a failed or timed-out answer is counted TODAY.

Finding: neither is counted as "not mentioned". Both are left out of the score
(answers_succeeded and percent_named), shown as "Didn't answer", and counted
separately: errors in "failed", timeouts in "timed_out"."""
from aivis.analysis.competitors import analyze_competitors
from aivis.pipeline import answer_label, summarize

Q = "Which coding bootcamp in Springfield should I join?"


def record(platform, run, position=None, error=None, timed_out=False):
    return {"question": Q, "platform": platform, "run": run, "answer": None if error else "text",
            "brands": [], "position": position, "matched_as": "BrightPath" if position else None,
            "joint_entries": [], "other_brands": [], "error": error, "timed_out": timed_out,
            "seconds": 1.0, "rate_limit_retries": 0, "sources": []}


RECORDS = [
    record("OpenAI", 1, position=2),                               # named
    record("OpenAI", 2),                                           # not named
    record("OpenAI", 3, error="RuntimeError: server error"),       # failed
    record("Gemini", 1, error="timed out", timed_out=True),        # timed out
]


def test_failed_and_timed_out_answers_are_not_counted_as_not_mentioned():
    s = summarize(RECORDS, [Q], ["OpenAI", "Gemini"], runs=3, workers=1)
    assert s["answers_succeeded"] == 2      # only the named and the not-named answer
    assert s["answers_named"] == 1
    assert s["percent_named"] == 50.0       # 1 of 2, not 1 of 4
    assert s["answers_failed"] == 1
    assert s["answers_timed_out"] == 1
    assert s["per_platform"]["OpenAI"] == {"named": 1, "answers": 2, "failed": 1,
                                           "timed_out": 0, "best_position": 2}
    assert s["per_platform"]["Gemini"] == {"named": 0, "answers": 0, "failed": 0,
                                           "timed_out": 1, "best_position": None}


def test_labels_in_the_tables():
    assert [answer_label(r) for r in RECORDS] == [
        "Named #2", "Not named", "Didn't answer", "Didn't answer"]


def test_competitor_analysis_also_leaves_them_out():
    data = {"website": "brightpath.test", "brand": "BrightPath", "questions": [Q],
            "profile": {"match_names": ["brightpath"]}, "records": RECORDS,
            "analysis": {"grouping": {"groups": {}}}}
    a = analyze_competitors(data, exclude=[])
    assert a["answers"] == 2
    assert a["us"]["per_platform"]["Gemini"] == {"named": 0, "answers": 0}


def test_all_answers_failed_gives_zero_percent_not_an_error():
    s = summarize(RECORDS[2:], [Q], ["OpenAI", "Gemini"], runs=1, workers=1)
    assert s["answers_succeeded"] == 0 and s["percent_named"] == 0.0
