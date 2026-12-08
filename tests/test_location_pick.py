"""Which location is pre-selected after detection: the confirmed operating
location the website mentions most (city or country), but only with a clear
lead (2 mentions or more); otherwise the order on the cited page that lists
them (e.g. the contact page), and only then the order found. Mentions are counted in
the full text of the pages read plus the company's own cited pages. Shown on
"Is this right?", in the CLI's DETECTED block, and saved with the check."""
import re
import threading
import time

from aivis import config, pipeline, profile
from aivis.site import fetch
from aivis.site.fetch import SiteText
from aivis.profile import choose_location, count_mentions, pick_reason, prepare_check
from web import app as webapp


def loc(location, kind="operating", source="https://zaka.test/contact"):
    return {"location": location, "kind": kind, "source": source}


def page(text, url="https://zaka.test/"):
    return f"[{url}]\n{text}"


def pick(found, site):
    chosen, checked = choose_location(found, "zaka.test", site)
    return chosen, checked, pick_reason(chosen, checked)


# ---------- counting ----------
def test_city_or_country_count_whole_words_any_capitals():
    site = page("Beirut office. LEBANON. lebanese food. Beiruti. Our team in beirut, Lebanon.")
    assert count_mentions("Beirut, Lebanon", site)[0] == 4  # not "lebanese" or "Beiruti"


def test_country_short_forms_count():
    site = page("Offices in the UAE and the U.A.E. and United Arab Emirates. "
                "Clients in the USA, the U.S.A., the US, the U.S. and the United States. "
                "UK and U.K. and United Kingdom.")
    assert count_mentions("Dubai, United Arab Emirates", site)[0] == 3
    assert count_mentions("Dubai, UAE", site)[0] == 3            # either way round
    assert count_mentions("Austin, Texas, United States", site)[0] == 5
    assert count_mentions("London, UK", site)[0] == 3


def test_the_word_us_is_not_the_united_states():
    site = page("Contact us. Join us. Tell US more? No: Uk, uae and usa in lower case don't count.")
    assert count_mentions("Austin, United States", site)[0] == 1   # only "US" in capitals
    assert count_mentions("London, United Kingdom", site)[0] == 0


def test_headings_in_capitals_are_not_the_united_states():
    site = page("ABOUT US\nCONTACT US\nFOLLOW US on social media. Offices in the US.")
    assert count_mentions("Middletown, United States", site)[0] == 1


def test_dotted_short_forms_count_without_the_last_dot():
    # As zaka.ai's contact page writes them.
    site = page("U.A.E: Meydan Grandstand, Dubai, U.A.E\nU.S.A: 651 N Broad St, Middletown")
    assert count_mentions("Dubai, United Arab Emirates", site)[0] == 3
    assert count_mentions("Middletown, United States", site)[0] == 2


def test_page_urls_are_not_counted():
    site = page("Hello.", url="https://zaka.test/beirut-lebanon")
    assert count_mentions("Beirut, Lebanon", site) == (0, None)


# ---------- the rule ----------
def test_a_clear_lead_wins():
    site = page("Dubai. Beirut, Lebanon. Beirut again. Lebanon.")
    chosen, _, why = pick([loc("Dubai, United Arab Emirates"), loc("Beirut, Lebanon")], site)
    assert chosen["location"] == "Beirut, Lebanon"
    assert why["reason"] == ("Picked because the website mentions it most: "
                             "Beirut/Lebanon 4 times, Dubai/United Arab Emirates once.")
    assert why["mentions"] == [{"location": "Beirut, Lebanon", "count": 4},
                               {"location": "Dubai, United Arab Emirates", "count": 1}]


def test_a_lead_of_exactly_two_is_enough():
    site = page("Beirut. Beirut. Dubai Dubai Dubai Dubai.")
    chosen, _, _ = pick([loc("Beirut, Lebanon"), loc("Dubai, UAE")], site)
    assert chosen["location"] == "Dubai, UAE"


def test_one_stray_mention_doesnt_win():
    # The real zaka.ai case: "UAE" once in a headline, Beirut not in the text.
    # Both are confirmed by the contact page on the company's own domain.
    site = page("ZAKA and Inception join forces across the UAE.")
    chosen, _, why = pick([loc("Beirut, Lebanon"), loc("Dubai, United Arab Emirates")], site)
    assert chosen["location"] == "Beirut, Lebanon"
    # Their source page (/contact) wasn't read here, so no page decides: the order found.
    assert why["reason"] == ("No location is mentioned clearly more on the website, and no page "
                             "of the company lists them in a clear order, so the first one found "
                             "was picked: Beirut/Lebanon 0 times, Dubai/United Arab Emirates once.")
    assert why["decided_by"] == "found_order"


def test_a_lead_of_one_keeps_the_order_found():
    site = page("Dubai Dubai Dubai. Beirut Beirut.")
    chosen, _, why = pick([loc("Beirut, Lebanon"), loc("Dubai, UAE")], site)
    assert chosen["location"] == "Beirut, Lebanon"
    assert why["reason"].startswith("No location is mentioned clearly more on the website")


def test_none_mentioned_keeps_the_order_found():
    # Both confirmed by a page on the company's own domain, neither named in the text.
    site = page("We teach AI.")
    found = [loc("Dubai, UAE"), loc("Beirut, Lebanon")]
    assert pick(found, site)[0]["location"] == "Dubai, UAE"
    assert pick(list(reversed(found)), site)[0]["location"] == "Beirut, Lebanon"


def test_the_lead_size_is_a_setting(monkeypatch):
    monkeypatch.setattr(config, "LOCATION_CLEAR_LEAD", 1)
    site = page("Dubai Dubai Dubai. Beirut Beirut.")
    assert pick([loc("Beirut, Lebanon"), loc("Dubai, UAE")], site)[0]["location"] == "Dubai, UAE"


# ---------- no clear lead: the order on the page that lists them ----------
CONTACT = "https://zaka.test/contact-us/"
# As zaka.ai's contact page lists them: Lebanon first, then the U.A.E., then the U.S.A.
CONTACT_TEXT = ("ABOUT US\nContact Us\nPhone Number: +961\nLocation:\n"
                "Lebanon: Nassif Al Yaziji, Bachoura Beirut, Lebanon\n"
                "U.A.E: Meydan Grandstand, Nad Al Sheba, Dubai, U.A.E\n"
                "U.S.A: 651 N Broad St, Middletown, Delaware")


def two_pages(home, contact=CONTACT_TEXT):
    return page(home) + "\n\n" + page(contact, CONTACT)


def pick_on(found, count_text):
    chosen, checked = choose_location(found, "zaka.test", count_text.split("\n\n[")[0], count_text)
    return chosen, pick_reason(chosen, checked)


def test_no_clear_lead_uses_the_order_on_the_contact_page():
    # Detection found Dubai first; the website names both equally; the contact page lists Beirut first.
    chosen, why = pick_on([loc("Dubai, United Arab Emirates", source=CONTACT),
                           loc("Beirut, Lebanon", source=CONTACT)],
                          two_pages("Dubai Dubai. Beirut Lebanon."))
    assert chosen["location"] == "Beirut, Lebanon"
    assert why["decided_by"] == "page_order" and why["listed_on"] == CONTACT
    assert why["reason"] == (
        "Beirut and Dubai are mentioned equally on the website, so the first one listed on "
        f"the contact page ({CONTACT}) was picked: "
        "Beirut/Lebanon 5 times, Dubai/United Arab Emirates 5 times.")


def test_page_order_also_settles_a_lead_of_one():
    chosen, why = pick_on([loc("Dubai, UAE", source=CONTACT), loc("Beirut, Lebanon", source=CONTACT)],
                          two_pages("Dubai."))   # Dubai 4 (1 + 3 on the contact page), Beirut 3
    assert [m["count"] for m in why["mentions"]] == [3, 4] and chosen["location"] == "Beirut, Lebanon"
    assert why["reason"].startswith("Beirut and Dubai are mentioned about equally on the website")


def test_a_clear_lead_still_beats_the_page_order():
    chosen, why = pick_on([loc("Beirut, Lebanon", source=CONTACT), loc("Dubai, UAE", source=CONTACT)],
                          two_pages("Dubai Dubai Dubai Dubai."))
    assert chosen["location"] == "Dubai, UAE" and why["decided_by"] == "mentions"


def test_a_place_clearly_behind_isnt_picked_for_being_listed_first():
    # Middletown is listed first on the page but named far less than Beirut and Dubai.
    listing = "Middletown, Delaware\nBeirut, Lebanon\nDubai, UAE"
    chosen, why = pick_on([loc("Dubai, UAE", source=CONTACT), loc("Beirut, Lebanon", source=CONTACT),
                           loc("Middletown, Delaware, United States", source=CONTACT)],
                          two_pages("Beirut Beirut Beirut. Dubai Dubai Dubai.", listing))
    assert chosen["location"] == "Beirut, Lebanon"
    assert "Middletown" not in why["reason"].split(" are mentioned")[0]


def test_a_page_naming_only_one_of_them_doesnt_decide():
    chosen, why = pick_on([loc("Dubai, UAE", source=CONTACT), loc("Beirut, Lebanon", source=CONTACT)],
                          two_pages("Dubai. Beirut.", "Our office: Beirut."))
    assert chosen["location"] == "Dubai, UAE" and why["decided_by"] == "found_order"


def test_two_places_in_one_country_listed_together_dont_decide():
    # Only "Lebanon" is on the page, first for both: it doesn't say which comes first.
    chosen, why = pick_on([loc("Tripoli, Lebanon", source=CONTACT), loc("Beirut, Lebanon", source=CONTACT)],
                          two_pages("Hello.", "Offices across Lebanon."))
    assert chosen["location"] == "Tripoli, Lebanon" and why["decided_by"] == "found_order"


def test_a_page_that_only_happens_to_name_the_city_isnt_used():
    # The home page names Dubai first, but it's not the page detection cited for them.
    chosen, why = pick_on([loc("Beirut, Lebanon", source=CONTACT), loc("Dubai, UAE", source=CONTACT)],
                          page("Dubai and Beirut."))
    assert chosen["location"] == "Beirut, Lebanon" and why["decided_by"] == "found_order"


def test_middletown_wrongly_marked_operating_loses_to_beirut():
    # Middletown is on the site once (so confirmed), Beirut/Lebanon more often.
    site = page("Registered office: Middletown, Delaware. Our team is in Beirut, Lebanon. "
                "Beirut bootcamps.")
    found = [loc("Middletown, Delaware, United States"), loc("Beirut, Lebanon")]
    chosen, checked, why = pick(found, site)
    assert all(l["check"]["confirmed"] for l in checked)
    assert chosen["location"] == "Beirut, Lebanon"
    assert why["reason"] == ("Picked because the website mentions it most: "
                             "Beirut/Lebanon 3 times, Middletown/United States once.")


def test_a_registered_address_is_never_picked_over_an_operating_one():
    # The registered address is mentioned far more, but an operating place is confirmed.
    site = page("Delaware Middletown Middletown Middletown United States USA. Beirut.")
    found = [loc("Middletown, United States", "registered"), loc("Beirut, Lebanon")]
    chosen, _, why = pick(found, site)
    assert chosen["location"] == "Beirut, Lebanon"
    assert why["mentions"] == [{"location": "Beirut, Lebanon", "count": 1}]
    assert why["reason"].startswith("Picked because it's the only confirmed place where "
                                    "the company operates. The website mentions it once.")


def test_unconfirmed_operating_place_is_never_picked():
    # Qatar is named most, but Doha isn't on the site and its page is on another site.
    found = [loc("Doha, Qatar", source="https://other.test/x"), loc("Beirut, Lebanon")]
    chosen, checked, _ = pick(found, page("Qatar Qatar Qatar. Beirut."))
    assert not checked[0]["check"]["confirmed"]   # Doha itself isn't on the site
    assert chosen["location"] == "Beirut, Lebanon"


def test_only_a_registered_address_keeps_todays_rule():
    chosen, _, why = pick([loc("Middletown, United States", "registered")], page("Middletown."))
    assert chosen["location"] == "Middletown, United States"
    assert "registered address" in why["reason"] and why["mentions"] == []


def test_nothing_picked_means_no_reason():
    chosen, _, why = pick([loc("Doha, Qatar", source="https://other.test")], page("Hello."))
    assert chosen is None and why is None


# ---------- the text that is counted ----------
LONG = "We run AI courses for students and companies across the region. " * 200  # > 8,000 chars


def test_fetch_site_text_keeps_the_full_pages(monkeypatch):
    pages = {"https://zaka.test": ("https://zaka.test", LONG + " Beirut, Lebanon.",
                                   ['<a href="/about-us">', "/about-us"]),
             "https://zaka.test/about-us": ("https://zaka.test/about-us", "Our Beirut team.", [])}
    monkeypatch.setattr(fetch, "_fetch_page", lambda url: pages[url])
    site = fetch.fetch_site_text("zaka.test")
    text, read = site
    assert len(text) == config.SITE_MAX_CHARS and "Beirut" not in text   # what the AI gets
    assert [u for u, _ in site.full_pages] == ["https://zaka.test", "https://zaka.test/about-us"]
    assert site.full_pages[0][1].endswith("Beirut, Lebanon.")


def detect_with(monkeypatch, site, locations, sources=(), cited_pages=None):
    """detect_company with the site and the detection reply given, and the cited
    pages served from cited_pages (url -> text). Returns (company, fetched urls,
    the text detection was given)."""
    fetched, given = [], []
    cited_pages = cited_pages or {}

    def fake_fetch(url):
        fetched.append(url)
        if url not in cited_pages:
            raise OSError("not found")
        return url, cited_pages[url], []

    def fake_identity(website, text):
        given.append(text)
        return {"name": "ZAKA", "locations": [dict(l) for l in locations], "location": None,
                "location_source": None, "countries_served": [], "sources": list(sources)}

    monkeypatch.setattr(profile, "fetch_site_text", lambda website: site)
    monkeypatch.setattr(profile, "_fetch_page", fake_fetch)
    monkeypatch.setattr(profile, "detect_identity", fake_identity)
    return profile.detect_company("zaka.ai"), fetched, given


def site_text(full_pages):
    s = SiteText(("\n\n".join(f"[{u}]\n{t}" for u, t in full_pages)[:config.SITE_MAX_CHARS],
                  [u for u, _ in full_pages]))
    s.full_pages = full_pages
    return s


def test_counts_include_a_cited_contact_page(monkeypatch):
    site = site_text([("https://zaka.ai/", "ZAKA teaches AI. Across the UAE.")])
    contact = "https://zaka.ai/contact-us/"
    company, fetched, _ = detect_with(
        monkeypatch, site,
        [loc("Dubai, United Arab Emirates", source=contact), loc("Beirut, Lebanon", source=contact)],
        sources=[contact, "https://www.zaka.ai/contact-us", "https://other.test/zaka"],
        cited_pages={contact: "Visit us in Beirut, Lebanon. Call our Beirut office. Lebanon."})
    det = company["detected"]
    assert fetched == [contact]   # once (the same page twice), never the other site
    assert det["location"] == "Beirut, Lebanon"
    assert det["location_pick"]["mentions"] == [{"location": "Beirut, Lebanon", "count": 4},
                                                {"location": "Dubai, United Arab Emirates", "count": 1}]
    assert det["location_pick"]["pages_counted"] == ["https://zaka.ai/", contact]


def test_counts_use_the_full_page_not_the_cut_text(monkeypatch):
    site = site_text([("https://zaka.ai/", LONG + " Beirut Beirut Beirut, Lebanon.")])
    company, _, given = detect_with(monkeypatch, site,
                                    [loc("Dubai, UAE", source="https://zaka.ai/x"),
                                     loc("Beirut, Lebanon", source="https://zaka.ai/x")])
    assert "Beirut" not in given[0] and len(given[0]) == config.SITE_MAX_CHARS  # AI text unchanged
    assert company["detected"]["location"] == "Beirut, Lebanon"
    assert company["detected"]["location_pick"]["mentions"][0]["count"] == 4


def test_a_cited_page_that_cant_be_read_is_skipped(monkeypatch):
    site = site_text([("https://zaka.ai/", "Beirut Beirut Beirut. Dubai.")])
    company, fetched, _ = detect_with(
        monkeypatch, site,
        [loc("Dubai, UAE", source="https://zaka.ai/gone"), loc("Beirut, Lebanon", source="https://zaka.ai/gone")])
    assert fetched == ["https://zaka.ai/gone"]
    assert company["detected"]["location"] == "Beirut, Lebanon"
    assert company["detected"]["location_pick"]["pages_counted"] == ["https://zaka.ai/"]


def test_cited_legal_pages_are_not_counted(monkeypatch):
    # Terms of use name the United States for the law, not for where the company works.
    site = site_text([("https://zaka.ai/", "ZAKA teaches AI.")])
    contact, terms = "https://zaka.ai/contact-us/", "https://zaka.ai/terms-of-use/"
    company, fetched, _ = detect_with(
        monkeypatch, site,
        [loc("Beirut, Lebanon", source=contact), loc("Middletown, United States", source=contact),
         loc("Dover, United States", "registered", source=terms)],
        sources=[contact, terms, "https://zaka.ai/privacy-policy"],
        cited_pages={contact: "Beirut, Lebanon. Middletown, Delaware.",
                     terms: "United States law. US export rules. United States copyright."})
    assert fetched == [contact]
    det = company["detected"]
    assert det["location"] == "Beirut, Lebanon"
    assert det["location_pick"]["pages_counted"] == ["https://zaka.ai/", contact]
    assert det["location_pick"]["mentions"] == [{"location": "Beirut, Lebanon", "count": 2},
                                                {"location": "Middletown, United States", "count": 1}]


def test_at_most_the_set_number_of_cited_pages_is_read(monkeypatch):
    monkeypatch.setattr(config, "LOCATION_CITED_PAGES", 2)
    site = site_text([("https://zaka.ai/", "Beirut.")])
    urls = [f"https://zaka.ai/p{i}" for i in range(5)]
    _, fetched, _ = detect_with(monkeypatch, site, [loc("Beirut, Lebanon", source=urls[0])],
                                sources=urls)
    assert fetched == urls[:2]


# ---------- shown and saved ----------
SITE = page("Zaka teaches AI in Beirut, Lebanon. Beirut campus. Also a Dubai office. "
            + "Courses in machine learning and data science for students and companies. " * 20)


def zaka_company(website=None, on_progress=None):
    found = [loc("Dubai, United Arab Emirates"), loc("Beirut, Lebanon")]
    chosen, checked = choose_location(found, "zaka.test", SITE)
    return {"site": (SITE, ["https://zaka.test/"]),
            "detected": {"name": "ZAKA", "locations": checked, "location": chosen["location"],
                         "location_source": chosen["source"], "location_check": chosen["check"],
                         "location_pick": pick_reason(chosen, checked, ["https://zaka.test/"]),
                         "countries_served": [], "sources": []},
            "warnings": [], "detection_failed": None}

REASON = ("Picked because the website mentions it most: "
          "Beirut/Lebanon 3 times, Dubai/United Arab Emirates once.")


def test_counts_are_saved_next_to_the_location(monkeypatch):
    monkeypatch.setattr(profile, "GENERATE_QUESTIONS", False)
    prep = prepare_check("zaka.test", company=zaka_company())
    p = prep["profile"]
    assert p["location"] == "Beirut, Lebanon"
    assert p["location_pick"] == {"location": "Beirut, Lebanon", "reason": REASON, "mentions": [
        {"location": "Beirut, Lebanon", "count": 3},
        {"location": "Dubai, United Arab Emirates", "count": 1}],
        "pages_counted": ["https://zaka.test/"], "decided_by": "mentions", "listed_on": None}


def test_counts_kept_when_the_person_types_another_location(monkeypatch):
    monkeypatch.setattr(profile, "GENERATE_QUESTIONS", False)
    prep = prepare_check("zaka.test", location="Dubai, United Arab Emirates", company=zaka_company())
    assert prep["profile"]["location"] == "Dubai, United Arab Emirates"
    assert prep["profile"]["location_pick"]["location"] == "Beirut, Lebanon"


def test_is_this_right_screen_shows_why(monkeypatch):
    monkeypatch.setattr(profile, "detect_company", zaka_company)
    monkeypatch.setattr(pipeline, "run_check", lambda *a, **k: {})
    monkeypatch.setattr(webapp, "_progress", {})
    monkeypatch.setattr(webapp, "_slots", threading.BoundedSemaphore(webapp.MAX_RUNNING))
    webapp.app.config["TESTING"] = True
    c = webapp.app.test_client()
    r = c.post("/start", data={"website": "zaka.test"})
    check_id = re.search(r"/progress/([^/?]+)$", r.headers["Location"]).group(1)
    for _ in range(250):
        if c.get(f"/status/{check_id}").get_json().get("state") == "confirm":
            break
        time.sleep(0.02)
    html = c.get(f"/confirm/{check_id}").get_data(as_text=True)
    assert "based in <strong>Beirut, Lebanon</strong>" in html
    assert REASON in html
    assert 'value="Beirut, Lebanon"' in html  # pre-selected in the box


def test_cli_detected_block_shows_why(monkeypatch, capsys):
    from aivis import cli
    monkeypatch.setattr(cli, "detect_company", zaka_company)
    monkeypatch.setattr("sys.argv", ["check.py"])
    answers = iter(["zaka.test"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    handlers = list(cli.log.handlers)
    try:
        cli.main()
    except StopIteration:
        pass  # stops at the brand-name question; only the DETECTED block matters here
    finally:
        cli.log.handlers[:] = handlers
    out = capsys.readouterr().out
    block = out[out.index("=== DETECTED ==="):]
    assert "Based in:         Beirut, Lebanon\n                  " + REASON in block
