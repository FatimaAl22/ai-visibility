"""Sites AI relied on: which sites the answers cited (from the saved sources only)."""
from collections import Counter
from datetime import datetime

from aivis.storage import load_results, save_results
from aivis.util import normalize_website, url_domain

SOURCES_TOP = 20  # domains kept in the analysis (the report shows 10)

def analyze_sources(data):
    """Which sites the answers cited. Uses only the saved "sources" of each record.
    Returns {"available": False, ...} for older checks saved without sources."""
    records = data.get("records") or []
    if not any("sources" in r for r in records):
        return {"available": False,
                "message": "Run a new check to see the sites AI relied on."}
    answered = [r for r in records if r.get("error") is None]
    platforms = list(dict.fromkeys(r["platform"] for r in records))
    ours = url_domain("https://" + normalize_website(data.get("website") or ""))

    def is_ours(domain):
        return bool(ours) and (domain == ours or domain.endswith("." + ours))

    def tally(recs):
        """domain -> answers citing it (once per answer), with platforms."""
        counts, per = Counter(), {}
        for r in recs:
            for d in {s.get("domain") for s in r.get("sources") or [] if s.get("domain")}:
                counts[d] += 1
                per.setdefault(d, Counter())[r["platform"]] += 1
        return [{"domain": d, "answers": n, "platforms": dict(per[d]), "is_us": is_ours(d)}
                for d, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]

    # Our own site: which answers linked to it, and which of our pages.
    our_answers, our_pages = [], {}
    for r in answered:
        mine = [s for s in r.get("sources") or [] if s.get("domain") and is_ours(s["domain"])]
        if not mine:
            continue
        our_answers.append(r)
        for s in mine:
            key = s["url"] if s.get("url_known") else None  # None = address not given
            p = our_pages.setdefault(key, {"url": key, "title": s.get("title"),
                                           "answers": 0, "platforms": Counter()})
            p["answers"] += 1
            p["platforms"][r["platform"]] += 1
    pages = sorted(our_pages.values(), key=lambda p: (p["url"] is None, -p["answers"], p["url"] or ""))
    for p in pages:
        p["platforms"] = dict(p["platforms"])

    # Answers that named another company but not us.
    competitor_only = [r for r in answered if not r.get("position") and r.get("other_brands")]

    no_sources = {p: {"answers": sum(1 for r in answered if r["platform"] == p),
                      "no_sources": sum(1 for r in answered
                                        if r["platform"] == p and not r.get("sources"))}
                  for p in platforms}
    with_redirects = sum(1 for r in answered
                         if any(not s.get("url_known") for s in r.get("sources") or []))
    return {
        "available": True,
        "date": datetime.now().isoformat(timespec="seconds"),
        "our_domain": ours,
        "answers": len(answered),                 # answers that came back
        "answers_with_sources": sum(1 for r in answered if r.get("sources")),
        "top_domains": tally(answered)[:SOURCES_TOP],
        "us": {"answers": len(our_answers),
               "platforms": dict(Counter(r["platform"] for r in our_answers)),
               "pages": pages},
        "competitor_not_us": {"answers": len(competitor_only),
                              "top_domains": tally(competitor_only)[:SOURCES_TOP]},
        "no_sources": no_sources,                 # per platform
        "answers_with_redirect_sources": with_redirects,  # real page address not known
        "note": "Platforms differ in how they show their sources, so counts are approximate.",
    }

def resources_file(path):
    """Rebuild the sources analysis for a saved check and save it back."""
    data = load_results(path)
    data["sources_analysis"] = analyze_sources(data)
    save_results(data, path)
    return data["sources_analysis"]
