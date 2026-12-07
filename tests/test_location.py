"""3. Location: merge, choose, confirm, and the countries served."""
from aivis.profile import choose_location, clean_countries, confirm_location, merge_locations

from conftest import load_fixture

SITE = load_fixture("site_brightpath.txt")


def loc(location, kind, source="https://brightpath.test/contact"):
    return {"location": location, "kind": kind, "source": source}


# ---------- merge_locations ----------
def test_middletown_in_both_lists_is_kept_once_as_registered():
    found = [loc("Springfield, Freedonia", "operating"),
             loc("Middletown, Delaware, United States", "operating"),
             loc("Middletown, United States", "registered", "https://registry.test/x")]
    merged = merge_locations(found)
    assert [(l["location"], l["kind"]) for l in merged] == [
        ("Springfield, Freedonia", "operating"),
        ("Middletown, United States", "registered")]
    assert merged[1]["source"] == "https://registry.test/x"  # the registered entry's page


def test_duplicates_inside_one_list_keep_the_first():
    merged = merge_locations([loc("Springfield, Freedonia", "operating", "https://a.test"),
                              loc("  springfield ,  FREEDONIA ", "operating", "https://b.test")])
    assert len(merged) == 1 and merged[0]["source"] == "https://a.test"


def test_empty_locations_are_dropped():
    assert merge_locations([loc("", "operating"), loc(None, "registered")]) == []
    assert merge_locations(None) == []


# ---------- confirm_location ----------
def test_confirmed_by_the_site_text():
    c = confirm_location("Springfield, Freedonia", None, "brightpath.test", SITE)
    assert c == {"confirmed": True, "how": "site_text",
                 "page": "https://brightpath.test/contact", "city": "Springfield"}


def test_confirmed_by_a_page_on_the_own_domain():
    c = confirm_location("Shelbyville, Freedonia", "https://www.brightpath.test/about",
                         "brightpath.test", SITE)
    assert c["confirmed"] and c["how"] == "own_domain"


def test_not_confirmed_by_another_site():
    c = confirm_location("Middletown, United States", "https://registry.test/x",
                         "brightpath.test", SITE)
    assert c == {"confirmed": False, "how": None, "page": "https://registry.test/x",
                 "city": "Middletown"}


def test_part_of_a_word_does_not_confirm():
    assert not confirm_location("Spring, Freedonia", None, "brightpath.test", SITE)["confirmed"]


# ---------- choose_location ----------
def test_middletown_case_picks_the_confirmed_operating_place():
    found = [loc("Middletown, United States", "operating"),
             loc("Springfield, Freedonia", "operating"),
             loc("Middletown, United States", "registered", "https://registry.test/x")]
    chosen, checked = choose_location(found, "brightpath.test", SITE)
    assert chosen["location"] == "Springfield, Freedonia"
    # Middletown is kept once, as registered (the operating entry is merged into it).
    assert [(l["location"], l["kind"]) for l in checked] == [
        ("Springfield, Freedonia", "operating"), ("Middletown, United States", "registered")]


def test_registered_address_used_only_when_no_operating_place():
    only_registered = [loc("Springfield, Freedonia", "registered")]
    chosen, _ = choose_location(only_registered, "brightpath.test", SITE)
    assert chosen["location"] == "Springfield, Freedonia"

    with_unconfirmed_operating = [loc("Gotham, Freedonia", "operating", "https://other.test"),
                                  loc("Springfield, Freedonia", "registered")]
    chosen, _ = choose_location(with_unconfirmed_operating, "brightpath.test", SITE)
    assert chosen is None


def test_nothing_confirmed_means_nothing_chosen():
    chosen, checked = choose_location([loc("Gotham, Freedonia", "operating", "https://other.test")],
                                      "brightpath.test", SITE)
    assert chosen is None and checked[0]["check"]["confirmed"] is False


# ---------- clean_countries ----------
def test_runaway_country_list_is_cut_to_eight_clean_countries():
    runaway = (["Lebanon", "MENA", "lebanon", " United  Arab Emirates ", "Global", "GCC countries",
                "Middle East", "Africa", "South Africa", "Jordan", "JORDAN", "Qatar"]
               + ["Somalia", "Djibouti", "Comoros", "Mauritius", "Seychelles"] * 40)
    assert clean_countries(runaway) == ["Lebanon", "United Arab Emirates", "South Africa", "Jordan",
                                        "Qatar", "Somalia", "Djibouti", "Comoros"]


def test_regions_and_junk_are_dropped():
    assert clean_countries(["Other regions", "Worldwide", "Europe", None, "", "null", 5,
                            "Central African Republic", "Czech Republic"]) == [
        "Central African Republic", "Czech Republic"]


def test_duplicates_ignore_capitals_and_spaces():
    assert clean_countries(["United Kingdom", "united kingdom", "UnitedKingdom"]) == ["United Kingdom"]


def test_no_countries():
    assert clean_countries(None) == [] and clean_countries([]) == []
