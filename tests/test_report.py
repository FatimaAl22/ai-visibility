"""6. Report: the HTML for a fake check builds and contains every section."""
import json
import re

from report import build_report

SECTION_TITLES = [
    "Your score", "What a customer saw", "Vs top competitor", "Your story", "Who AI recommends",
    "Your fixes", "Why AI picks them", "Can AI read your site?", "Where competitors get picked",
    "Sites AI relied on", "Did AI link to your website?", "Every answer", "Check again",
    "Ask AI yourself",
]


def embedded_data(html):
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
    assert m, "no embedded data block"
    return json.loads(m.group(1))


def test_report_builds_with_every_section(full_check):
    html = build_report(full_check)
    assert html.startswith("<!DOCTYPE html>")
    for title in SECTION_TITLES:
        assert f'"{title}"' in html, f"section missing: {title}"
    # The sections appear in this order in the page's section list.
    positions = [html.index(f'"{t}"]') for t in SECTION_TITLES]
    assert positions == sorted(positions)
    assert "__DATA__" not in html and "__HOME_LINK__" not in html and "__CHECK_AGAIN__" not in html


def test_report_embeds_the_check_data(full_check):
    data = embedded_data(build_report(full_check))
    assert data["brand"] == "BrightPath"
    assert data["summary"]["answers_named"] == 1
    assert [f["type"] for f in data["fixes"]] == ["wrong", "question", "gap", "site", "missing"]


def test_text_that_looks_like_html_cannot_end_the_data_block(full_check):
    full_check["records"][0]["answer"] = "</script><script>alert(1)</script>"
    html = build_report(full_check)
    assert "</script><script>alert(1)" not in html
    assert embedded_data(html)["records"][0]["answer"] == "</script><script>alert(1)</script>"


def test_saved_report_has_no_home_links(full_check):
    html = build_report(full_check)
    assert "Check another website" not in html and "Wrong details? Check again" not in html


def test_web_report_has_check_again_link(full_check):
    html = build_report(full_check, home_link="/")
    assert "Check another website" in html
    assert ('href="/?website=brightpath.test&amp;name=BrightPath&amp;'
            'location=Springfield%2C+Freedonia&amp;options=1"') in html


def test_file_path_is_not_embedded(full_check):
    full_check["file"] = "C:/secret/place/check.json"
    assert "secret/place" not in build_report(full_check)
