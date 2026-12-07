"""The report page: build.py puts template.html, style.css and script.js together
into one self-contained HTML file. "from report import build_report" works as before;
"python -m report" writes report.html from results.json (was: python report.py)."""
from report.build import build_report, main  # noqa: F401
