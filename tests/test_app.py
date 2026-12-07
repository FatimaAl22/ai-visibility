"""7. Web app (Flask test client): home page, "Is this right?", confirming, empty location.
The background work is replaced: detect_company returns the fake company and
run_check only records that it was called."""
import re
import threading
import time

import pytest

from web import app as webapp
from aivis import config, pipeline, profile
from conftest import load_fixture

SITE = load_fixture("site_brightpath.txt")


def fake_company(website, on_progress=None):
    locations = [
        {"location": "Springfield, Freedonia", "kind": "operating",
         "source": "https://brightpath.test/contact",
         "check": {"confirmed": True, "how": "site_text",
                   "page": "https://brightpath.test/contact", "city": "Springfield"}},
        {"location": "Middletown, United States", "kind": "registered",
         "source": "https://registry.test/brightpath",
         "check": {"confirmed": False, "how": None,
                   "page": "https://registry.test/brightpath", "city": "Middletown"}},
    ]
    return {"site": (SITE, ["https://brightpath.test/"]),
            "detected": {"name": "BrightPath Learning", "locations": locations,
                         "location": "Springfield, Freedonia",
                         "location_source": "https://brightpath.test/contact",
                         "location_check": locations[0]["check"],
                         "countries_served": ["Freedonia"], "sources": []},
            "warnings": []}


@pytest.fixture
def client(monkeypatch):
    calls, lock = [], threading.Lock()

    def fake_run_check(website, **kwargs):
        with lock:
            calls.append({"website": website, **kwargs})
        return {"summary": {"answers_succeeded": 1, "answers_timed_out": 0}}

    monkeypatch.setattr(profile, "detect_company", fake_company)
    monkeypatch.setattr(pipeline, "run_check", fake_run_check)
    monkeypatch.setattr(webapp, "_progress", {})
    monkeypatch.setattr(webapp, "_slots", threading.BoundedSemaphore(webapp.MAX_RUNNING))
    webapp.app.config["TESTING"] = True
    c = webapp.app.test_client()
    c.run_calls = calls
    return c


def wait_for_state(client, check_id, wanted, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = client.get(f"/status/{check_id}").get_json()
        if s.get("state") == wanted:
            return s
        time.sleep(0.02)
    raise AssertionError(f"state never became {wanted!r}: {s}")


def start(client, **form):
    r = client.post("/start", data={"website": "brightpath.test", **form})
    assert r.status_code == 303
    return re.search(r"/progress/([^/?]+)$", r.headers["Location"]).group(1)


def test_home_page_loads(client):
    r = client.get("/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "AI visibility check" in html and 'name="website"' in html
    assert "Companies to leave out of the comparison" in html


def test_home_page_prefill(client):
    html = client.get("/?website=brightpath.test&location=Springfield&options=1").get_data(as_text=True)
    assert 'value="brightpath.test"' in html and 'value="Springfield"' in html
    assert "<details open>" in html


def test_bad_website_is_refused(client):
    r = client.post("/start", data={"website": "not a website"})
    assert r.status_code == 400 and "doesn&#39;t look like a website" in r.get_data(as_text=True)


def test_is_this_right_flow(client):
    check_id = start(client)
    status = wait_for_state(client, check_id, "confirm")
    assert status["confirm_url"] == f"/confirm/{check_id}"
    assert client.run_calls == []                      # nothing started yet

    html = client.get(f"/confirm/{check_id}").get_data(as_text=True)
    assert "Is this right?" in html
    assert "We found: <strong>BrightPath Learning</strong>" in html
    assert "based in <strong>Springfield, Freedonia</strong>" in html
    assert "registered address" in html and "not confirmed on its website" in html
    assert "Looks right, start the check" in html


def test_confirming_starts_exactly_one_check(client):
    check_id = start(client, exclude="CodeNest, codenest , Data Forge")
    wait_for_state(client, check_id, "confirm")

    form = {"name": "BrightPath", "location": "Springfield, Freedonia"}
    first = client.post(f"/confirm/{check_id}", data=form)
    second = client.post(f"/confirm/{check_id}", data=form)
    assert first.status_code == 303 and second.status_code == 302
    wait_for_state(client, check_id, "done")

    assert len(client.run_calls) == 1
    call = client.run_calls[0]
    assert call["website"] == "brightpath.test"
    assert call["name"] == "BrightPath" and call["location"] == "Springfield, Freedonia"
    assert call["exclude"] == config.EXCLUDED_COMPETITORS + ["CodeNest", "Data Forge"]
    assert call["allow_fallback"] is False and call["require_confirmed_location"] is True
    assert call["company"]["detected"]["name"] == "BrightPath Learning"  # reused, not detected again


def test_empty_location_is_refused(client):
    check_id = start(client)
    wait_for_state(client, check_id, "confirm")
    r = client.post(f"/confirm/{check_id}", data={"name": "BrightPath", "location": "   "})
    assert r.status_code == 400
    assert "Please type the city and country." in r.get_data(as_text=True)
    assert client.run_calls == []
    assert client.get(f"/status/{check_id}").get_json()["state"] == "confirm"


def test_typed_location_skips_the_confirmation(client):
    check_id = start(client, location="Springfield, Freedonia")
    wait_for_state(client, check_id, "done")
    assert len(client.run_calls) == 1 and client.run_calls[0]["company"] is None


def test_unreadable_site_stops_before_confirmation(client, monkeypatch):
    monkeypatch.setattr(profile, "detect_company",
                        lambda website, on_progress=None: {"site": None, "detected": None,
                                                           "warnings": ["Couldn't read"]})
    check_id = start(client)
    s = wait_for_state(client, check_id, "failed")
    assert s["message"] == webapp.NO_QUESTIONS
    assert client.run_calls == []


def test_unknown_check_is_not_found(client):
    assert client.get("/confirm/20260101-120000-nope-abcdef").status_code == 404
    assert client.get("/status/20260101-120000-nope-abcdef").status_code == 404
