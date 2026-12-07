"""4. Detection JSON: valid, repaired, repair failed."""
import json

from aivis import profile
from conftest import load_fixture, openai_text

REPLY = load_fixture("detection_reply.json")
SITE = load_fixture("site_brightpath.txt")


def fenced(obj):
    return "```json\n" + json.dumps(obj) + "\n```"


def test_valid_reply_is_used_without_repair(fake_ai, results_dir):
    fake_ai.openai.responses.reply(openai_text(fenced(REPLY)))
    d = profile.detect_identity("brightpath.test", SITE)

    assert len(fake_ai.openai.responses.calls) == 1
    assert fake_ai.openai.responses.calls[0]["tools"] == [{"type": "web_search"}]
    assert d["name"] == "BrightPath Learning"
    assert [(l["location"], l["kind"]) for l in d["locations"]] == [
        ("Springfield, Freedonia", "operating"), ("Middletown, United States", "registered")]
    assert d["countries_served"] == ["Freedonia", "Sylvania"]
    assert d["sources"] == ["https://brightpath.test/contact"]
    assert not results_dir.exists()  # nothing saved


def test_broken_reply_is_repaired_and_saved(fake_ai, results_dir):
    broken = '{"name": "BrightPath Learning", "countries_served": ["Freedonia", "Sylv'
    fake_ai.openai.responses.reply(openai_text(broken), openai_text(json.dumps(REPLY)))
    d = profile.detect_identity("brightpath.test", SITE)

    detect_call, repair_call = fake_ai.openai.responses.calls
    assert "tools" not in repair_call
    assert repair_call["text"] == {"format": {"type": "json_object"}}
    assert repair_call["input"][1]["content"] == broken
    assert d["name"] == "BrightPath Learning"

    saved = list(results_dir.glob("detect-broken-*.txt"))
    assert len(saved) == 1
    assert saved[0].read_text(encoding="utf-8") == broken


def test_failed_repair_means_detection_failed(fake_ai, monkeypatch):
    monkeypatch.setattr(profile, "fetch_site_text", lambda website: (SITE, ["https://brightpath.test/"]))
    fake_ai.openai.responses.reply(openai_text('{"name": "Bright'), openai_text('{"name": still broken}'))
    company = profile.detect_company("brightpath.test")

    assert len(fake_ai.openai.responses.calls) == 2
    assert company["detected"]["name"] is None
    assert any(w.startswith("Detection failed: JSONDecodeError") for w in company["warnings"])


def test_detect_company_picks_the_confirmed_location(fake_ai, monkeypatch):
    monkeypatch.setattr(profile, "fetch_site_text", lambda website: (SITE, ["https://brightpath.test/"]))
    fake_ai.openai.responses.reply(openai_text(json.dumps(REPLY)))
    company = profile.detect_company("https://www.brightpath.test/")

    det = company["detected"]
    assert det["location"] == "Springfield, Freedonia"
    assert det["location_check"]["how"] == "site_text"
    assert company["warnings"] == []
