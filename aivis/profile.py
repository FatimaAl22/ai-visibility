"""Who the company is: its name, location and countries served (detection with
OpenAI web search, checked against the website), and the questions to ask."""
import json
import os
import re
from datetime import datetime

from aivis import config
from aivis.config import GENERATE_QUESTIONS, HERE, OPENAI_MODEL, SITE_MAX_CHARS
from aivis.matching import _word_pattern
from aivis.providers import openai as openai_provider
from aivis.site.fetch import fetch_site_text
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

def choose_location(locations, website, site_text):
    """Check every found location (confirm_location) and pick one:
    a confirmed operating location first, then a confirmed registered address
    (only when no operating location is left). Duplicates are merged first
    (merge_locations), so a place in both lists counts as registered only.
    Returns (chosen or None, locations with "check" added). An unconfirmed
    location is never chosen."""
    checked = [{**l, "check": confirm_location(l["location"], l.get("source"), website, site_text)}
               for l in merge_locations(locations)]
    operating = [l for l in checked if l["kind"] == "operating"]
    for l in operating:
        if l["check"]["confirmed"]:
            return l, checked
    if not operating:
        for l in checked:
            if l["kind"] == "registered" and l["check"]["confirmed"]:
                return l, checked
    return None, checked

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
        "pages_read": pages,
    }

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
    chosen, detected["locations"] = choose_location(detected.get("locations"), website,
                                                    site[0] if site else "")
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
    profile = {**(generated or {"pages_read": site[1] if site else []}), **profile}

    if generated:
        questions = generated["questions"]
    else:
        # One question per line; blank lines are skipped.
        with open(os.path.join(HERE, "questions.txt"), encoding="utf-8") as f:
            questions = [line.strip() for line in f if line.strip()]

    return {"website": website, "brand": brand, "location": location, "profile": profile,
            "questions": questions, "questions_source": questions_source,
            "warnings": [scrub_secrets(w) for w in warnings]}
