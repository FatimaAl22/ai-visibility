"""1. Website clean-up."""
import pytest

from aivis.util import domain_stem, normalize_website


@pytest.mark.parametrize("raw, expected", [
    ("example.com", "example.com"),
    ("www.example.com", "www.example.com"),
    ("https://www.Example.com/about?x=1", "www.example.com"),
    ("  http://EXAMPLE.com:8080/path  ", "example.com"),
    ("https://user@example.com/", "example.com"),
    ("example.com.", "example.com"),
    ("example.com?ref=ad", "example.com"),
])
def test_normalize_website(raw, expected):
    assert normalize_website(raw) == expected


def test_normalize_website_keeps_www():
    # TODAY: "www." is kept by normalize_website (domain_stem removes it).
    assert normalize_website("https://www.brightpath.test") == "www.brightpath.test"


@pytest.mark.parametrize("website, expected", [
    ("www.example.com", "example"),
    ("example.com", "example"),
    ("example.co.uk", "example"),
    ("shop.example.com", "shop"),   # TODAY: a subdomain becomes the stem
])
def test_domain_stem(website, expected):
    assert domain_stem(website) == expected
