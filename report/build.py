"""Read results.json and write a self-contained report.html (no external files,
except the brand's own favicon, loaded from Google's favicon service)."""
import json
from pathlib import Path
from urllib.parse import urlencode
import os
from html import escape as html_escape

from aivis import again as again_data

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the project folder
RESULTS_FILE = os.path.join(HERE, "results.json")
REPORT_FILE = os.path.join(HERE, "report.html")
PARTS = os.path.dirname(os.path.abspath(__file__))  # template.html, style.css, script.js


def _read(name):
    # Text mode, so a copy with Windows line endings reads the same as before.
    with open(os.path.join(PARTS, name), encoding="utf-8") as f:
        return f.read()


# The page: template.html with style.css and script.js put inline, so the report
# stays one self-contained HTML file (saved, opened offline, printed to PDF).
TEMPLATE = (_read("template.html").replace("__STYLE__", _read("style.css"))
            .replace("__SCRIPT__", _read("script.js")))


def build_report(data, home_link=None, again_url=None, report_url=None, today=None,
                 results_dir=None):
    """The report page for one check's results, as an HTML string.
    home_link: a URL for a "Check another website" button in the header
    (the web app passes "/"); None leaves it out, as in the saved report.html.
    The button is hidden when printing.
    again_url: where the "Check again now" button posts (the web app); None shows the
    command instead. report_url: the report's address, for the calendar reminder.
    today, results_dir: for tests (the reminder's date; where the previous check is read)."""
    data = dict(data)
    data.setdefault("website", "")  # results files from before the website prompt
    # Only what the page uses; the saved file path stays on the server.
    data.pop("file", None)
    # "Check again": what changed since the previous check (read from its saved file),
    # the reminder for a finished check, and how to check again.
    data["check_again"] = {
        "comparison": again_data.comparison_for(data, results_dir),
        "reminder": again_data.reminder(data, report_url, today),
        "command": again_data.again_command(data),
        "again_url": again_url,
    }

    # Embed the data safely inside <script>: escape "<" so text like "</script>"
    # in an answer can't end the block early.
    embedded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    link = again = ""
    if home_link:
        link = f'<a class="btn home-link" href="{html_escape(home_link, quote=True)}">Check another website</a>'
        # "Wrong details? Check again": the home page with the website, name and
        # location filled in through the address. Nothing else goes in it.
        prof = data.get("profile") or {}
        params = {k: v for k, v in (("website", data.get("website")), ("name", data.get("brand")),
                                    ("location", prof.get("location"))) if v}
        params["options"] = "1"
        url = home_link + ("&" if "?" in home_link else "?") + urlencode(params)
        again = (f'<a class="check-again home-link" href="{html_escape(url, quote=True)}">'
                 "Wrong details? Check again</a>")
    return (TEMPLATE.replace("__HOME_LINK__", link).replace("__CHECK_AGAIN__", again)
            .replace("__DATA__", embedded))


def main():
    with open(RESULTS_FILE, encoding="utf-8") as f:
        data = json.load(f)
    html = build_report(data, report_url=Path(REPORT_FILE).as_uri())

    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Wrote {REPORT_FILE}")


if __name__ == "__main__":
    main()
