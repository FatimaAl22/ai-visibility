"""Your fixes: up to five, from the saved check only (no AI calls, no web requests)."""
from collections import Counter

from aivis.matching import find_brand
from aivis.storage import load_results, save_results
from aivis.util import log

FIX_ORDER = ("wrong", "question", "gap", "site", "missing")  # the order is the priority
MAX_FIXES = 5

# Fixed advice per fix type, written once.
FIX_HOW = {
    "wrong": "Check which one is correct, then make the right fact easy to find on your site. "
             "Put it in plain words on the page AI is most likely to read, with the date it "
             "applies to. If an old page or another site still shows the wrong fact, update it "
             "or ask them to.",
    "question": "Add a page or a section that answers this question directly, in the words a "
                "customer would use. Say clearly what you offer, for whom, and where. AI quotes "
                "pages that answer the question it was asked.",
    "gap": "Look at the questions where they are named and you are not, and see what their "
           "pages say that yours don't. Cover the same topics on your site, with your own facts "
           "and numbers. Being listed on the same sites they are helps too.",
    "site": "AI read this site when it picked other companies. Find out how companies get "
            "listed or written about there, and ask to be included. A listing or an article "
            "about you on this site gives AI a source to cite.",
    "missing": "Your site says this, but no AI answer does. Repeat it in a short, clear sentence "
               "on your homepage or about page, and on other sites that describe you. The more "
               "places say it plainly, the more likely AI is to pick it up.",
}

def _match_names(data):
    a = data.get("analysis") or {}
    return a.get("match_names") or (data.get("profile") or {}).get("match_names") or []

def _story_ok(data):
    st = data.get("story")
    return st if isinstance(st, dict) and st.get("status") == "ok" else None

def _company_namer(data):
    """Maps a brand string from a record to its grouped company name (the analysis's
    merged names). Excluded companies and our own name map to None."""
    a = data.get("analysis") or {}
    names = {}
    for c in a.get("companies") or []:
        for v in [c["name"]] + list(c.get("variants") or []):
            names[" ".join(str(v).lower().split())] = c["name"]
    skip = {" ".join(str(n).lower().split()) for n in (a.get("excluded") or [])}
    def name_of(brand):
        key = " ".join(str(brand).lower().split())
        if key in skip:
            return None
        return names.get(key, " ".join(str(brand).split()) or None)
    return name_of

def _other_brands(record, match_names):
    """The other companies an answer named. Older records have no "other_brands":
    then it is every listed brand that isn't us (same whole-word matching)."""
    if "other_brands" in record:
        return record.get("other_brands") or []
    return [b for b in record.get("brands") or [] if find_brand(match_names, [b])[0] is None]

def _top_named(records, name_of, n=3, match_names=()):
    """The companies named most often in these answers (once per answer each)."""
    counts = Counter()
    for r in records:
        counts.update({x for x in (name_of(b) for b in _other_brands(r, match_names)) if x})
    return [{"name": k, "answers": v} for k, v in counts.most_common(n)]

def _didnt_answer(data, question=None, platform=None):
    """How many answers failed or timed out ("Didn't answer"), optionally for one
    question and/or platform. They are never counted as "not named"."""
    return sum(1 for r in data.get("records") or []
               if r.get("error") is not None
               and (question is None or r.get("question") == question)
               and (platform is None or r.get("platform") == platform))

def _answers_word(n):
    return f"{n} answer{'' if n == 1 else 's'}"

def _fix_wrong(data):
    st = _story_ok(data)
    items = (st or {}).get("differs_from_site") or []
    if not items:
        return None
    it = items[0]
    return {"sentence": it["text"],
            "proof": {"ai": [{"platform": e.get("platform"), "question": e.get("question"),
                              "quote": e.get("quote")} for e in it.get("evidence") or []],
                      "ai_says": it.get("ai_says"),
                      "site_quote": it.get("site_quote"), "page": it.get("page"),
                      "site_quote_verified": it.get("site_quote_verified")}}

def _fix_question(data):
    us = (data.get("analysis") or {}).get("us") or {}
    q = next((q for q in us.get("per_question") or [] if q.get("named") == 0 and q.get("answers")), None)
    if not q:
        return None
    recs = [r for r in data.get("records") or []
            if r.get("question") == q["question"] and r.get("error") is None]
    missing = _didnt_answer(data, question=q["question"])
    if missing:  # say so: those answers are not "not named"
        sentence = (f'None of the {_answers_word(q["answers"])} that came back for '
                    f'"{q["question"]}" named you ({_answers_word(missing)} '
                    "didn't come back).")
    else:
        sentence = f'None of the {q["answers"]} answers to "{q["question"]}" named you.'
    return {"question": q["question"],
            "sentence": sentence,
            "proof": {"named_instead": _top_named(recs, _company_namer(data),
                                                  match_names=_match_names(data)),
                      "didnt_answer": missing}}

def _fix_gap(data):
    t = (data.get("analysis") or {}).get("top_competitor") or {}
    if not t.get("name") or t.get("named", 0) < t.get("us_named", 0):
        return None
    plats = t.get("per_platform") or {}
    # A platform with no answers back proves nothing: it is listed apart, never as "0 of 0".
    no_answers = [p for p, v in plats.items() if not v.get("answers")]
    missing = _didnt_answer(data)
    sentence = (f"AI named {t['name']} in {t['named']} of {t['answers']} answers, "
                f"and you in {t['us_named']}.")
    if missing:
        sentence += (f" {_answers_word(missing)} didn't come back and "
                     f"{'isn' if missing == 1 else 'aren'}'t counted.")
    return {"competitor": t["name"],
            "title": f"Close the gap with {t['name']}",
            "sentence": sentence,
            "proof": {"per_platform": {p: {"them": v.get("them", 0), "us": v.get("us", 0),
                                           "answers": v.get("answers", 0),
                                           "didnt_answer": _didnt_answer(data, platform=p)}
                                       for p, v in plats.items() if v.get("answers")},
                      "no_answers": no_answers}}

def _fix_site(data):
    s = data.get("sources_analysis") or {}
    if not s.get("available"):
        return None
    d = next((d for d in (s.get("competitor_not_us") or {}).get("top_domains") or []
              if d.get("answers", 0) >= 2 and not d.get("is_us")), None)
    if not d:
        return None
    names = _match_names(data)
    recs = [r for r in data.get("records") or []
            if r.get("error") is None and not r.get("position") and _other_brands(r, names)
            and any(x.get("domain") == d["domain"] for x in r.get("sources") or [])]
    return {"domain": d["domain"],
            "title": f"Get mentioned on {d['domain']}",
            "sentence": f"AI cited {d['domain']} in {d['answers']} answers that recommended "
                        "others and not you.",
            "proof": {"platforms": d.get("platforms") or {},
                      "companies_named": _top_named(recs, _company_namer(data), n=5,
                                                    match_names=names)}}

def _fix_missing(data):
    st = _story_ok(data)
    items = (st or {}).get("leaves_out") or []
    if not items:
        return None
    it = items[0]
    missing = _didnt_answer(data)
    if missing:  # only the answers that came back were read
        sentence = (f"No AI answer that came back mentions this: {it['text']} "
                    f"({_answers_word(missing)} didn't come back.)")
    else:
        sentence = f"No AI answer mentions this: {it['text']}"
    return {"sentence": sentence,
            "proof": {"page": it.get("page")}}

_FIX_BUILDERS = {"wrong": (_fix_wrong, "Fix what AI gets wrong"),
                 "question": (_fix_question, "Answer the question on your website"),
                 "gap": (_fix_gap, None),            # title names the competitor
                 "site": (_fix_site, None),          # title names the domain
                 "missing": (_fix_missing, "Tell AI what it's missing")}

def analyze_fixes(data):
    """Up to MAX_FIXES fixes from a saved check, at most one per type, in FIX_ORDER.
    Uses only the saved data. A type whose data is missing (an older check, a story
    that stopped, no sources) is skipped. Each fix: {"type", "title", "sentence",
    "proof", "how"} (plus the question, competitor or domain it is about)."""
    fixes = []
    for kind in FIX_ORDER:
        build, title = _FIX_BUILDERS[kind]
        try:
            f = build(data)
        except (KeyError, TypeError, AttributeError) as e:  # unexpected shape: skip it
            log.info(f"  (fix {kind!r} skipped: {type(e).__name__}: {e})")
            continue
        if not f:
            continue
        fixes.append({"type": kind, "title": f.pop("title", title), "sentence": f.pop("sentence"),
                      "proof": f.pop("proof"), "how": FIX_HOW[kind], **f})
        if len(fixes) == MAX_FIXES:
            break
    return fixes

def refixes_file(path):
    """Rebuild the fixes for a saved check and save them back."""
    data = load_results(path)
    data["fixes"] = analyze_fixes(data)
    save_results(data, path)
    return data["fixes"]
