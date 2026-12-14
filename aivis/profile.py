"""Who the company is: its name, location and countries served (detection with
OpenAI web search, checked against the website), and the questions to ask."""
import json
import os
import re
import time
from datetime import datetime
from urllib.parse import urlparse

from aivis import config
from aivis.config import GENERATE_QUESTIONS, HERE, OPENAI_MODEL, SITE_MAX_CHARS
from aivis.matching import _word_pattern
from aivis.providers import openai as openai_provider
from aivis.site.fetch import _fetch_page, fetch_site_text
from aivis.util import (STAGE_DETECTING, STAGE_QUESTIONS, STAGE_READING, _notify, clean_url,
                        domain_stem, log, normalize_website, scrub_secrets, url_domain,
                        with_time_limit)

IDENTITY_PROMPT = """Search the web for the company whose website is {website}.
Text from its website is included below, use it too.
Reply with JSON only, no other text, in this shape:
{{
  "name": "the company's official name",
  "operating_locations": [
    {{"city": "...", "country": "...", "source": "URL of the page that states it"}}
  ],
  "registered_addresses": [
    {{"city": "...", "country": "...", "source": "URL of the page that states it"}}
  ],
  "countries_served": ["country", "..."],
  "sources": ["URLs of the pages you used", "..."]
}}
- operating_locations: where the company actually works and serves its customers
  (its main office, campus or team), main one first.
- registered_addresses: any registered, legal, incorporation or mailing address
  (for example a company registered in another country), if one is stated.
- A place can be in only one of the two lists. Use [] when nothing is found.
- If you are not sure whether an address is a real office or only a registered or mailing
  address, put it in registered_addresses.
- countries_served: at most 8 countries, the main ones first; countries only (no regions
  like 'MENA' or 'Global'); each country once.
Only state what the sources support; use null or [] when unsure.

Website text:
{site_text}"""

JSON_REPAIR_PROMPT = (
    "The text below should be one json object, but it isn't valid JSON. Fix it into valid "
    "JSON with exactly the same content and keys. Don't add, remove or change any values. "
    "Reply with the json object only.")

def _save_broken_reply(text):
    """Keep a broken detection reply (secrets scrubbed) in results/ for inspection.
    Returns the path, or None if it couldn't be written."""
    try:
        os.makedirs(config.RESULTS_DIR, exist_ok=True)
        path = os.path.join(config.RESULTS_DIR,
                            f"detect-broken-{datetime.now().strftime('%Y%m%d-%H%M%S')}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(scrub_secrets(text or ""))
        return path
    except OSError as e:
        log.info(f"  (couldn't save the broken reply: {type(e).__name__})")
        return None

def _repair_json(text):
    """Ask OPENAI_MODEL (no tools, JSON mode) to turn a broken reply into valid JSON
    with the same content. Raises ValueError if the repaired reply isn't valid either."""
    r = with_time_limit(lambda: openai_provider.openai_client.responses.create(
        model=OPENAI_MODEL,
        input=[{"role": "system", "content": JSON_REPAIR_PROMPT},
               {"role": "user", "content": text}],
        text={"format": {"type": "json_object"}},
    ), config.REPAIR_TIME_LIMIT, "JSON repair")
    return _json_from_text(r.output_text or "")

def _json_from_text(text):
    """The JSON object in a reply, even if wrapped in ```json fences or prose."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("the reply contained no JSON")
    return json.loads(text[start:end + 1])

def detect_identity(website, site_text=""):
    """One OpenAI call with web search: official name, base city and country,
    countries served, and the pages used. Uses the cheaper OPENAI_MODEL.
    A reply that isn't valid JSON is saved to results/detect-broken-<time>.txt and
    repaired by one more call (_repair_json); if the repair isn't valid JSON either,
    the error is raised. Other errors (timeouts, API errors) are raised at once."""
    r = with_time_limit(lambda: openai_provider.openai_client.responses.create(
        model=OPENAI_MODEL,
        tools=[{"type": "web_search"}],
        input=IDENTITY_PROMPT.format(website=website,
                                     site_text=(site_text or "(could not be read)")[:SITE_MAX_CHARS]),
    ), config.DETECTION_TIME_LIMIT, "detection")
    try:
        # ValueError covers json.JSONDecodeError and "the reply contained no JSON".
        d = _json_from_text(r.output_text or "")
    except ValueError:
        log.info("  Detection reply wasn't valid JSON; repairing it")
        _save_broken_reply(r.output_text)
        d = _repair_json(r.output_text or "")  # raises: "Detection failed: ..." in detect_company

    def clean(v):
        return " ".join(v.split()) if isinstance(v, str) and v.strip() and v.strip().lower() != "null" else None

    served = clean_countries(d.get("countries_served"))
    # Every location found, operating ones first, each with the page that states it.
    locations = []
    for kind, key in (("operating", "operating_locations"), ("registered", "registered_addresses")):
        for item in d.get(key) or []:
            if not isinstance(item, dict):
                continue
            loc = ", ".join(p for p in (clean(item.get("city")), clean(item.get("country"))) if p)
            src = item.get("source")
            src = clean_url(src) if isinstance(src, str) and src.startswith("http") else None
            if loc:
                locations.append({"location": loc, "kind": kind, "source": src})
    locations = merge_locations(locations)  # one entry per place (see merge_locations)
    # Sources: those the model listed plus the pages web search actually cited.
    sources = [s for s in d.get("sources") or [] if isinstance(s, str) and s.startswith("http")]
    for item in r.output:
        for part in getattr(item, "content", None) or []:
            for a in getattr(part, "annotations", None) or []:
                if getattr(a, "type", "") == "url_citation" and a.url not in sources:
                    sources.append(a.url)
    sources = list(dict.fromkeys(re.sub(r"[?&]utm_source=openai$", "", s) for s in sources))
    return {"name": clean(d.get("name")), "locations": locations,
            "location": None, "location_source": None,  # chosen by choose_location()
            "countries_served": served, "sources": sources}

MAX_COUNTRIES_SERVED = 8
# Entries containing one of these words are regions or groups, not single countries.
NOT_COUNTRY_WORDS = ("region", "regions", "regional", "country", "countries", "global", "worldwide", "international",
                     "middle east", "mena", "gcc", "emea", "apac", "continent", "world")
# Whole entries that are regions (checked exactly, so "South Africa" is kept).
NOT_COUNTRY_NAMES = {"africa", "asia", "europe", "oceania", "north america", "south america",
                     "latin america", "the americas", "americas", "north africa",
                     "sub-saharan africa", "east africa", "west africa", "southeast asia",
                     "levant", "the levant", "gulf", "the gulf", "arab world", "eu",
                     "european union", "asia pacific", "middle east and north africa"}

def clean_countries(values):
    """countries_served cleaned: single countries only, each once (ignoring capitals and
    spaces), at most MAX_COUNTRIES_SERVED, in the model's order."""
    out, seen = [], set()
    for v in values or []:
        if not isinstance(v, str):
            continue
        name = " ".join(v.split())
        low = name.lower()
        if not name or low == "null" or low in NOT_COUNTRY_NAMES:
            continue
        if any(re.search(rf"\b{re.escape(w)}\b", low) for w in NOT_COUNTRY_WORDS):
            continue
        key = re.sub(r"\s+", "", low)
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
        if len(out) == MAX_COUNTRIES_SERVED:
            break
    return out

def _place_key(location):
    """City and country only: "Middletown, Delaware, United States" and
    "middletown,  United States" -> ("middletown", "united states").
    The state or region in between, capital letters and extra spaces are ignored."""
    parts = [" ".join(p.split()).lower() for p in str(location or "").split(",")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    return (parts[0], parts[-1] if len(parts) > 1 else "")

def merge_locations(locations):
    """One entry per place (compared by _place_key). A place found both as an
    operating location and as a registered address is kept once, as a registered
    address (the registered entry, with its page). Duplicates inside one list keep
    the first. Order otherwise as given."""
    registered = {_place_key(l["location"]) for l in locations or [] if l.get("kind") == "registered"}
    out, seen = [], set()
    for l in locations or []:
        key = _place_key(l.get("location"))
        if key is None:
            continue
        if l.get("kind") == "operating" and key in registered:
            continue  # the same place is a registered address: keep that one only
        if key in seen:
            continue
        seen.add(key)
        out.append(l)
    return out

# Countries that are often written in a short form. Every name in a group counts
# as the same country. Short forms in capitals (UK, US, UAE...) are matched with
# exactly those capitals, so the word "us" isn't counted as the United States.
COUNTRY_NAMES = [
    ("United States", "United States of America", "USA", "U.S.A.", "US", "U.S."),
    ("United Kingdom", "UK", "U.K.", "Great Britain"),
    ("United Arab Emirates", "UAE", "U.A.E."),
    ("Saudi Arabia", "KSA"),
]

def _place_names(location):
    """The names that count as a mention of a location: its city and its country
    (with the country's usual short forms). The state or region in between is
    ignored: "Middletown, Delaware, United States" -> Middletown or United States."""
    parts = [" ".join(p.split()) for p in str(location or "").split(",")]
    parts = [p for p in parts if p]
    if not parts:
        return []
    names = [parts[0]]
    if len(parts) > 1:
        country = parts[-1]
        group = next((g for g in COUNTRY_NAMES if country.lower() in (n.lower() for n in g)), None)
        names += list(group) if group else [country]
    return list(dict.fromkeys(names))

def _site_body(site_text):
    """The site text without the [page url] lines (a URL isn't a mention)."""
    pages = _site_pages(site_text)
    return "\n\n".join(t for _, t in pages) if pages else (site_text or "")

def count_mentions(location, site_text):
    """How often the location's city or country appears in the site text (whole
    words; any capitals, except short forms in capitals like "UAE"). A dotted
    short form also counts without its last dot ("U.S.A" for "U.S.A."). "US"
    right after a word in capitals is a heading ("ABOUT US", "CONTACT US") and
    isn't counted. Returns (count, position of the first mention or None)."""
    names = sorted(_place_names(location), key=len, reverse=True)  # longest first
    if not names:
        return 0, None
    alts = []
    for n in names:
        p = r"\s+".join(re.escape(w) for w in n.split())
        short = n.replace(".", "").isupper() and len(n.replace(".", "")) <= 4
        if short and n.endswith("."):
            p += "?"  # the last dot is optional
        alts.append(p if short else f"(?i:{p})")
    pat = re.compile(r"(?<!\w)(?:" + "|".join(alts) + r")(?!\w)")
    body = _site_body(site_text)
    found = []
    for m in pat.finditer(body):
        if m.group() == "US":
            before = re.search(r"(\w+)\W*$", body[max(0, m.start() - 40):m.start()])
            if before and len(before.group(1)) > 1 and before.group(1).isupper():
                continue  # "ABOUT US", "CONTACT US", "FOLLOW US"
        found.append(m.start())
    return len(found), (found[0] if found else None)

def choose_location(locations, website, site_text, count_text=None):
    """Check every found location (confirm_location) and pick one.
    Among the confirmed operating locations, the one mentioned most in count_text
    (count_mentions; default: site_text) is picked only with a clear lead: at least
    LOCATION_CLEAR_LEAD mentions more than the next one. Otherwise, among the
    locations not clearly behind the top one, the first one listed on the
    company's own page that lists them (their cited source page, see
    _listing_order) wins; if no page decides it, the order found is kept.
    A confirmed registered
    address is picked only when no operating location is left. Duplicates are
    merged first (merge_locations), so a place in both lists counts as registered
    only. An unconfirmed location is never chosen.
    Returns (chosen or None, locations with "check", "mentions" and
    "first_mention" added). The chosen one also has "decided_by" ("mentions",
    "page_order" or "found_order"), "listed_on" (the page, for page_order) and
    "contenders" (the locations that were compared when there was no clear lead)."""
    count_text = site_text if count_text is None else count_text
    checked = []
    for l in merge_locations(locations):
        count, first = count_mentions(l["location"], count_text)
        checked.append({**l, "check": confirm_location(l["location"], l.get("source"), website, site_text),
                        "mentions": count, "first_mention": first})
    operating = [l for l in checked if l["kind"] == "operating"]
    confirmed = [l for l in operating if l["check"]["confirmed"]]
    if confirmed:
        ranked = sorted(confirmed, key=lambda l: -l["mentions"])  # stable: found order for ties
        if len(ranked) == 1:
            return {**ranked[0], "decided_by": "only_one"}, checked
        if ranked[0]["mentions"] - ranked[1]["mentions"] >= config.LOCATION_CLEAR_LEAD:
            return {**ranked[0], "decided_by": "mentions"}, checked
        # No clear lead: compare the ones not clearly behind the top one (found order).
        top = ranked[0]["mentions"]
        contenders = [l for l in confirmed if top - l["mentions"] < config.LOCATION_CLEAR_LEAD]
        names = [l["location"] for l in contenders]
        listed_on, first = _listing_order(contenders, count_text)
        if listed_on:
            return {**first, "decided_by": "page_order", "listed_on": listed_on,
                    "contenders": names}, checked
        return {**contenders[0], "decided_by": "found_order", "contenders": names}, checked
    if not operating:
        for l in checked:
            if l["kind"] == "registered" and l["check"]["confirmed"]:
                return l, checked
    return None, checked

def _listing_order(contenders, count_text):
    """The company's own page that lists the contenders, and the one listed first.
    Pages looked at: each contender's cited source page (the page detection says
    states it), if its text was read (it is in count_text, so it is on the
    company's own site). A page that only happens to name the city isn't used. The page that names the most contenders (at least two)
    is used, the first such page on a tie. On it, the contender whose city or
    country appears first wins, unless two share that first spot (for example
    the same country). Returns (page url, contender) or (None, None)."""
    pages = _site_pages(count_text)
    candidates = []
    for l in contenders:
        url = l.get("source")
        if url and not any(_same_page(url, c) for c in candidates):
            candidates.append(url)
    best = None
    for url in candidates:
        text = next((t for u, t in pages if _same_page(u, url)), None)
        if text is None:
            continue
        spots = [(count_mentions(l["location"], f"[{url}]\n{text}")[1], i)
                 for i, l in enumerate(contenders)]
        spots = sorted((pos, i) for pos, i in spots if pos is not None)
        if len(spots) >= 2 and (best is None or len(spots) > len(best[1])):
            page_url = next(u for u, _ in pages if _same_page(u, url))
            best = (page_url, spots)
    if not best or best[1][0][0] == best[1][1][0]:
        return None, None  # no page lists two of them, or two share the first spot
    return best[0], contenders[best[1][0][1]]

def _page_name(url):
    """ "https://zaka.ai/contact-us/" -> "the contact page (https://zaka.ai/contact-us/)"."""
    words = [w for w in re.split(r"[-_]+", urlparse(url).path.strip("/").split("/")[-1].lower())
             if w and w not in ("us", "page")]
    return f"the {' '.join(words) or 'home'} page ({url})"

def _and(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]

def _times(n):
    return "once" if n == 1 else f"{n} times"

def _place_label(location):
    """ "Beirut, Lebanon" -> "Beirut/Lebanon" (the state or region left out)."""
    parts = [" ".join(p.split()) for p in str(location or "").split(",") if p.strip()]
    return "/".join(parts[:1] + parts[-1:]) if len(parts) > 1 else (parts[0] if parts else "")

def pick_reason(chosen, checked, pages_counted=None):
    """Why choose_location picked this location, saved with the check and shown
    to the person. Returns None when nothing was picked, else
    {"location", "reason", "mentions": [{"location", "count"}, ...],
     "pages_counted": [urls whose text was counted]} with the counts of the
    confirmed operating locations (the picked one first, then most first)."""
    if not chosen:
        return None
    pages_counted = list(pages_counted or [])
    if chosen["kind"] != "operating":
        return {"location": chosen["location"], "mentions": [], "pages_counted": pages_counted,
                "reason": "Picked because it's the only confirmed address we found "
                          "(a registered address); we found no place where the company operates."}
    rivals = [l for l in checked if l["kind"] == "operating" and l["check"]["confirmed"]]
    rivals = ([l for l in rivals if l["location"] == chosen["location"]][:1]
              + [l for l in sorted(rivals, key=lambda l: -l["mentions"])
                 if l["location"] != chosen["location"]])
    counts = ", ".join(f"{_place_label(l['location'])} {_times(l['mentions'])}" for l in rivals)
    mentions = [{"location": l["location"], "count": l["mentions"]} for l in rivals]
    n = chosen["mentions"]
    if len(rivals) == 1:
        reason = ("Picked because it's the only confirmed place where the company operates. "
                  + (f"The website mentions it {_times(n)}." if n else "The website doesn't name it."))
    elif chosen.get("decided_by") == "mentions":
        reason = f"Picked because the website mentions it most: {counts}."
    elif chosen.get("decided_by") == "page_order":
        tied = [l for l in rivals if l["location"] in chosen.get("contenders", [])]
        cities = _and([l["location"].split(",")[0].strip() for l in tied])
        how = "equally" if len({l["mentions"] for l in tied}) == 1 else "about equally"
        reason = (f"{cities} are mentioned {how} on the website, so the first one listed on "
                  f"{_page_name(chosen['listed_on'])} was picked: {counts}.")
    else:
        reason = ("No location is mentioned clearly more on the website, and no page of the "
                  "company lists them in a clear order, so the first one found was picked: "
                  f"{counts}.")
    return {"location": chosen["location"], "reason": reason, "mentions": mentions,
            "pages_counted": pages_counted, "decided_by": chosen.get("decided_by"),
            "listed_on": chosen.get("listed_on")}

def _site_pages(site_text):
    """Split fetch_site_text()'s text back into (page url, page text) pairs."""
    parts = re.split(r"(?:^|\n\n)\[(https?://[^\]\s]+)\]\n", site_text or "")
    return list(zip(parts[1::2], parts[2::2]))

def confirm_location(location, source, website, site_text):
    """Is a detected location backed by something we can point to?
    Confirmed when the city name appears (as a whole word) in the website text we
    read, or when the page the detection cited is on the company's own domain.
    Returns {"confirmed": bool, "how": "site_text" | "own_domain" | None,
             "page": the page that states it (or the cited source), "city": ...}."""
    city = (location or "").split(",")[0].strip()
    result = {"confirmed": False, "how": None, "page": source, "city": city or None}
    if not city:
        return result
    pat = _word_pattern(city)
    for url, page_text in _site_pages(site_text):
        if pat.search(page_text):
            return {**result, "confirmed": True, "how": "site_text", "page": url}
    ours = url_domain("https://" + normalize_website(website or ""))
    src = url_domain(source) if source else ""
    if ours and src and (src == ours or src.endswith("." + ours)):
        return {**result, "confirmed": True, "how": "own_domain"}
    return result

PROFILE_PROMPT = """You are helping test whether AI assistants recommend a company.
Below is text from the company's website. Reply with JSON only, in this shape:
{
  "name": "the company name",
  "summary": "one sentence on what the company offers",
  "location": "City, Country" or null if unclear,
  "category": "the type of business",
  "questions": ["...", "...", "...", "...", "...", "..."]
}

Rules for "questions":
- Exactly 6 questions a real customer would type into an AI assistant
  when looking for this KIND of company (not this specific company).
- Every question asks the AI to recommend companies or providers, using wording
  like "best ...", "top-rated ...", "who offers ...", "which company ...",
  "which provider ...", "recommend ...". Never ask about prices or costs,
  how to do something, or what something means.
- Never include the company's name, its website, or its domain.
- Mix broad questions (like "best <category> in <place>") with more specific
  ones: for a particular audience, a particular service, or a price level
  (e.g. "affordable", "for beginners", "for companies").
- If there is a location, every question names that place. Never use vague
  places such as "near me", "in my area", "nearby" or "local".
- Plain everyday wording, one line each, no numbering.
"""

# A question must ask for recommendations...
_RECOMMEND = re.compile(
    r"\b(best|top|top-rated|highest-rated|leading|recommend\w*|who (offers|provides|runs|teaches)"
    r"|which (company|companies|provider|providers|school|schools|academy|academies|institute"
    r"|institutes|firm|firms|agency|agencies|bootcamp|bootcamps|platform|platforms|organization"
    r"|organizations|course|courses|program|programs|consultanc(y|ies)|training))\b", re.I)
# ...and not for prices, how-to advice or definitions.
_NOT_RECOMMEND = re.compile(
    r"\b(how much|cost|costs|price|prices|pricing|fees?|average|how (do|can|to|should)"
    r"|what is|what are the benefits|what does|define|meaning)\b", re.I)
_VAGUE_PLACE = re.compile(r"\b(near me|nearby|in my (area|city|region)|around me|close to me|local)\b", re.I)

def _question_problems(q, location):
    problems = []
    if not _RECOMMEND.search(q):
        problems.append("doesn't ask for company/provider recommendations")
    if _NOT_RECOMMEND.search(q):
        problems.append("asks about prices, how-to or definitions")
    if _VAGUE_PLACE.search(q):
        problems.append("uses a vague place")
    if location:
        places = [p.strip().lower() for p in location.split(",") if p.strip()]
        if not any(p in q.lower() for p in places):
            problems.append(f"doesn't name the location ({location})")
    return problems

def generate_profile(website, brand, location=None, attempts=2, site=None):
    """Returns the profile dict. Raises with a reason if anything is off.
    location: the confirmed "City, Country", or None when it's unknown (then
    no location is used). site: (text, pages) already read, else it is read here.
    If the questions break a rule, the model is asked once more with the
    problems listed, before giving up."""
    text, pages = site or fetch_site_text(website)
    messages = [{"role": "system", "content": PROFILE_PROMPT}]
    if location:
        messages.append({"role": "system", "content":
            f'The company\'s location is "{location}". Use exactly this as "location" '
            "and name this place in every question."})
    else:
        messages.append({"role": "system", "content":
            'The company\'s location is unknown: set "location" to null.'})
    extra_n = max(0, int(config.EXTRA_QUESTIONS or 0))
    if extra_n:
        messages.append({"role": "system", "content":
            f'Also add "extra_questions": exactly {extra_n} more questions for people to try '
            'themselves, following every rule for "questions" and different from them.'})
    messages.append({"role": "user", "content": text})

    banned = {brand.lower(), website.lower(), website.lower().removeprefix("www.").split(".")[0]}
    for attempt in range(1, attempts + 1):
        r = with_time_limit(lambda: openai_provider.openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            response_format={"type": "json_object"},
            messages=messages,
        ), config.QUESTIONS_TIME_LIMIT, "question writing")
        reply = r.choices[0].message.content
        try:
            p = json.loads(reply)
        except json.JSONDecodeError as e:
            raise ValueError(f"the model's reply wasn't valid JSON ({e})")

        qs = p.get("questions")
        if not (isinstance(qs, list) and len(qs) == 6
                and all(isinstance(q, str) and q.strip() for q in qs)):
            raise ValueError("the reply didn't contain exactly 6 questions")
        qs = [" ".join(q.split()) for q in qs]
        loc = location  # never guessed here: detected/confirmed beforehand, or empty

        # The questions must not give the answer away, and must follow the rules.
        names = banned | ({p["name"].strip().lower()} if isinstance(p.get("name"), str)
                          and p["name"].strip() else set())
        problems = {}
        for q in qs:
            found = _question_problems(q, loc)
            if any(b and b in q.lower() for b in names):
                found.append("mentions the company")
            if found:
                problems[q] = found
        if not problems:
            break
        if attempt == attempts:
            listed = "; ".join(f'"{q}": {", ".join(f)}' for q, f in problems.items())
            raise ValueError(f"some questions break the rules: {listed}")
        log.info(f"  ({len(problems)} question(s) broke the rules; asking the model again)")
        messages += [
            {"role": "assistant", "content": reply},
            {"role": "user", "content": "Rewrite the questions that break the rules:\n" +
                "\n".join(f"- {q}: {', '.join(f)}" for q, f in problems.items()) +
                "\nReply with the full JSON again."},
        ]

    return {
        "name": p.get("name"),
        "summary": p.get("summary"),
        "location": loc,
        "category": p.get("category"),
        "questions": qs,
        "extra_questions": extra_questions(p.get("extra_questions"), qs, loc, names, extra_n),
        "pages_read": pages,
    }

def extra_questions(raw, asked, location, names, limit):
    """The extra questions that pass the same checks as the asked ones (and repeat
    none of them), at most limit. An extra that breaks a rule is left out; never
    a reason to ask the model again. Not a list: none."""
    if not isinstance(raw, list) or limit <= 0:
        return []
    seen = {q.lower() for q in asked}
    kept = []
    for q in raw:
        if not isinstance(q, str) or not q.strip():
            continue
        q = " ".join(q.split())
        found = _question_problems(q, location)
        if any(b and b in q.lower() for b in names):
            found.append("mentions the company")
        if q.lower() in seen:
            found.append("repeats another question")
        if found:
            log.info(f'  (extra question left out: "{q}": {", ".join(found)})')
            continue
        seen.add(q.lower())
        kept.append(q)
    return kept[:limit]

def _same_page(a, b):
    """The same page, ignoring http/https, www. and a trailing slash."""
    def key(u):
        u = re.sub(r"^https?://(www\.)?", "", (u or "").strip().lower())
        return u.split("#")[0].rstrip("/")
    return key(a) == key(b)

def location_count_text(website, site, detected):
    """The text location mentions are counted in (see choose_location): the full
    text of every page read (not cut to SITE_MAX_CHARS), plus the company's own
    pages that detection cited (its sources and the pages of its locations;
    legal pages skipped, see LOCATION_SKIP_PAGE_WORDS), each fetched once with the usual page time limit; at most
    LOCATION_CITED_PAGES of them, none started after SITE_READ_TIME_LIMIT.
    Returns (text as "[url]\npage text" blocks, urls counted)."""
    pages = list(getattr(site, "full_pages", None) or _site_pages(site[0] if site else ""))
    ours = url_domain("https://" + normalize_website(website or ""))
    cited = list(detected.get("sources") or []) + [l.get("source") for l in detected.get("locations") or []]
    own = []
    for url in cited:
        if not (isinstance(url, str) and url.startswith("http")):
            continue
        dom = url_domain(url)
        if not (ours and dom and (dom == ours or dom.endswith("." + ours))):
            continue
        path_words = re.split(r"[^a-z]+", urlparse(url).path.lower())
        if any(w in config.LOCATION_SKIP_PAGE_WORDS for w in path_words):
            continue  # a legal page (see LOCATION_SKIP_PAGE_WORDS)
        if any(_same_page(url, u) for u, _ in pages) or any(_same_page(url, u) for u in own):
            continue
        own.append(url)
    started = time.monotonic()
    for url in own[:config.LOCATION_CITED_PAGES]:
        if time.monotonic() - started > config.SITE_READ_TIME_LIMIT:
            log.info("  (reading the cited pages took too long: the others are skipped)")
            break
        try:
            final_url, text, _ = _fetch_page(url)
        except Exception as e:
            log.info(f"  (couldn't read cited page {url}: {type(e).__name__})")
            continue
        if not any(_same_page(final_url, u) for u, _ in pages):
            pages.append((final_url, text))
    return "\n\n".join(f"[{u}]\n{t}" for u, t in pages), [u for u, _ in pages]

def detect_company(website, on_progress=None):
    """Read the website and detect the company's name and location.
    Returns {"site": (text, pages) or None, "detected": {...}, "warnings": [...],
    "detection_failed": None or the reason}. Never raises for a site or detection
    failure: it is listed in "warnings". "detection_failed" is set only when the
    detection call itself failed (not when it ran and found nothing)."""
    website = normalize_website(website)
    warnings = []
    _notify(on_progress, STAGE_READING)
    site = None
    try:
        site = fetch_site_text(website)
    except Exception as e:
        warnings.append(f"Couldn't read the website: {e}")
    _notify(on_progress, STAGE_DETECTING)
    detected = {"name": None, "locations": [], "location": None, "countries_served": [],
                "sources": []}
    detection_failed = None
    try:
        detected = detect_identity(website, site[0] if site else "")
    except Exception as e:
        detection_failed = scrub_secrets(f"{type(e).__name__}: {e}")
        warnings.append(f"Detection failed: {detection_failed}")
    count_text, counted = location_count_text(website, site, detected)
    chosen, detected["locations"] = choose_location(detected.get("locations"), website,
                                                    site[0] if site else "", count_text)
    detected["location_pick"] = pick_reason(chosen, detected["locations"], counted)
    if chosen:
        detected["location"], detected["location_source"] = chosen["location"], chosen["source"]
        detected["location_check"] = chosen["check"]
    else:
        # Nothing confirmed: report the first one found (it is not used without a person).
        first = (detected["locations"] or [None])[0]
        detected["location"] = first["location"] if first else None
        detected["location_source"] = first["source"] if first else None
        detected["location_check"] = first["check"] if first else confirm_location(
            None, None, website, "")
    return {"site": site, "detected": detected, "warnings": [scrub_secrets(w) for w in warnings],
            "detection_failed": detection_failed}

class LocationUnconfirmed(Exception):
    """The detected location isn't backed by the website or a page on its domain."""

class QuestionsUnavailable(Exception):
    """The website couldn't be read well enough to write questions."""

MIN_SITE_CHARS = 300  # less visible text than this: the site probably needs JavaScript

def prepare_check(website, name=None, location=None, company=None, on_progress=None,
                  allow_fallback=True, require_confirmed_location=False):
    """Everything before the platforms are asked: the website, the company's
    name and location, and the questions.
    allow_fallback: when questions can't be generated, use questions.txt (True, for the
    command line) or raise QuestionsUnavailable (False, for the web app).
    require_confirmed_location: when the location is detected (location None) and
    confirm_location() can't back it, raise LocationUnconfirmed instead of using it.
    name / location: None = detect it; "" (location only) = leave it empty.
    Detection runs only if name or location is None. company: a detect_company()
    result to reuse instead of reading and detecting again."""
    website = normalize_website(website or "")
    if not website or "." not in website:
        raise ValueError(f"not a valid website: {website!r}")
    stem = domain_stem(website)
    warnings = []

    need_detection = name is None or location is None
    if company is None:
        if need_detection:
            company = detect_company(website, on_progress)
        else:
            # Name and location given: read the site for the questions, don't detect.
            _notify(on_progress, STAGE_READING)
            company = {"site": None, "detected": None, "warnings": []}
            try:
                company["site"] = fetch_site_text(website)
            except Exception as e:
                company["warnings"].append(f"Couldn't read the website: {e}")
    warnings += company["warnings"]
    site = company["site"]
    detected = company["detected"] or {"name": None, "location": None,
                                       "countries_served": [], "sources": []}

    brand = " ".join((name or "").split()) or detected["name"] or stem.capitalize()
    check_loc = detected.get("location_check") or {}
    location_page = None
    if location is None:
        if require_confirmed_location and not check_loc.get("confirmed"):
            raise LocationUnconfirmed(
                f"detected {detected['location']!r}, not confirmed" if detected["location"]
                else "no location found")
        location = detected["location"] if check_loc.get("confirmed") else None
        location_source = "detected" if location else None
        location_page = check_loc.get("page") if location else None
    else:
        location = " ".join(location.split()) or None
        # A location matching one that was found (and confirmed) keeps that page:
        # e.g. picked on the web app's confirmation screen.
        match = next((l for l in detected.get("locations") or []
                      if location and l["location"].lower() == location.lower()
                      and l["check"]["confirmed"]), None)
        if not match and location and location == detected["location"] and check_loc.get("confirmed"):
            match = {"check": check_loc}
        location_source = "detected" if match else "user" if location else None
        location_page = match["check"].get("page") if match else None

    # The brand counts as named if an answer lists the name or the domain stem
    # as a whole word. Very short stems would match too much.
    match_names = list(dict.fromkeys(n.lower() for n in (brand, stem if len(stem) >= 3 else "") if n))

    profile = {
        "detected_name": detected["name"],
        "detected_location": detected["location"],
        "countries_served": detected["countries_served"],
        "detection_sources": detected["sources"],
        "detected": company["detected"] is not None,  # False when name and location were given
        "brand": brand,
        "location": location,
        "location_source": location_source,   # "detected", "user" or None
        "location_page": location_page,       # the page that states it (detected only)
        "location_check": check_loc or None,  # how the detected location was checked
        # Which location was pre-selected after detection and why, with the website
        # mention counts (see choose_location). Kept even if the person changed it.
        "location_pick": detected.get("location_pick"),
        "match_names": match_names,
    }

    # Questions: generated from the website, or questions.txt as the fallback.
    generated, questions_source = None, "questions.txt"
    if not GENERATE_QUESTIONS:
        warnings.append("GENERATE_QUESTIONS is False: using questions.txt.")
    elif not site:
        warnings.append("The website couldn't be read: using questions.txt.")
    elif len((site[0] or "").strip()) < MIN_SITE_CHARS:
        warnings.append(f"Only {len((site[0] or '').strip())} characters of text were found on the "
                        "website (it may load its content with JavaScript): using questions.txt.")
    else:
        _notify(on_progress, STAGE_QUESTIONS)
        try:
            generated = generate_profile(website, brand, location, site=site)
            questions_source = "generated"
        except Exception as e:
            warnings.append(f"Couldn't generate questions: {e}. Using questions.txt.")
    if not generated and not allow_fallback:
        raise QuestionsUnavailable(scrub_secrets(warnings[-1] if warnings else "no questions"))
    # Extra questions: only with generated questions (questions.txt has none).
    extras = (generated or {}).pop("extra_questions", None) or []
    profile = {**(generated or {"pages_read": site[1] if site else []}), **profile}

    if generated:
        questions = generated["questions"]
    else:
        # One question per line; blank lines are skipped.
        with open(os.path.join(HERE, "questions.txt"), encoding="utf-8") as f:
            questions = [line.strip() for line in f if line.strip()]

    return {"website": website, "brand": brand, "location": location, "profile": profile,
            "questions": questions, "questions_source": questions_source,
            "extra_questions": extras,
            "warnings": [scrub_secrets(w) for w in warnings]}
