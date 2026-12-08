"""Your story: how the website and the AI answers describe the company
(one model call, no web search; page text is used but never saved)."""
import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

from aivis import config
from aivis.config import SITE_SKIP_SEGMENTS
from aivis.matching import _contains, _match_names_of, _name_pattern, _word_pattern
from aivis.profile import _json_from_text
from aivis.providers import openai as openai_provider
from aivis.providers import with_rate_limit_retry
from aivis.site.fetch import _fetch_page
from aivis.storage import load_results, save_results
from aivis.util import log, normalize_website, scrub_secrets, with_time_limit

STORY_MODEL = "gpt-6-luna"     # one call per check, no web search
STORY_MAX_SNIPPETS = 15
STORY_MIN_NAMED = 3            # fewer answers naming us than this: not enough to compare
STORY_SNIPPET_CHARS = 500
STORY_MAX_PAGES = 8            # internal pages read for the story, besides the homepage
STORY_MAX_CHARS = 60000        # website text sent to the model, shared between the pages
# gpt-6-luna standard price per 1M tokens (OpenAI pricing page), for the cost note.
STORY_PRICE_INPUT = 0.10
STORY_PRICE_OUTPUT = 0.50
# Pages worth reading for the story, in order of preference.
STORY_PAGE_HINTS = ("about", "program", "course", "bootcamp", "corporate", "partner",
                    "training", "academy", "service", "solution", "career", "track")
# Path parts never read for the story (besides SITE_SKIP_SEGMENTS: blog, news, ...).
STORY_SKIP_WORDS = r"^(privacy|terms|cookie|legal|login|signin|sign-in|register|signup|cart|checkout|account|wp-|feed|tag|author)"

STORY_PROMPT = """You compare how a company describes itself on its website with how AI
assistants describe it. You get the website text (pages labelled [P1], [P2], ...) and
numbered snippets from AI answers that mention the company ([S1], [S2], ...).

Reply with JSON only, in this shape:
{
  "website_says": "one sentence summarising how the website describes the company",
  "ai_says": "one sentence summarising how the AI snippets describe it",
  "gets_right":  [{"text": "...", "snippets": [1, 4]}],
  "leaves_out":  [{"text": "...", "page": 1}],
  "differs_from_site": [{"text": "...", "snippets": [2], "topic": "price",
                         "ai_says": "the AI's words", "site_quote": "exact words copied from the page",
                         "page": 1}],
  "not_found_on_pages": [{"text": "...", "snippets": [3], "keywords": ["...", "..."]}],
  "rating": "full" | "part" | "little"
}
Rules:
- gets_right: facts stated by BOTH the website and at least one snippet. A broad match counts:
  if the AIs mention an offering without its details and the site describes it in more
  detail, that offering is a gets_right item.
- leaves_out: important things the website says that NO snippet mentions; give the page number.
- An item may never appear in both gets_right and leaves_out. If the AIs mention a topic at
  all, it is not "left out"; at most, list a specific detail they miss as its own leaves_out item.
- differs_from_site: ONLY when a snippet and the website speak about the SAME specific thing
  (a price, a date, a number, a duration, a location, a name) and give different values.
  "topic" names that thing in one or two words. "ai_says" quotes the snippet's words about it.
  "site_quote" must be copied word for word from the website text (at most 30 words), and
  "page" is its page number. If the site doesn't mention the same thing, it is not a
  difference: put it in not_found_on_pages instead.
- not_found_on_pages: things snippets say that the website pages you were given don't state
  either way. These are NOT wrong. You only see some of the site's pages. For each one, give
  2 to 4 "keywords": SHORT words of one to three words each that a web page would contain if
  it talked about this. Choose names, numbers and places (a partner's name, a price, a
  duration, a city, a product name), not common words such as "online", "course",
  "certificate", "training" or "programming". Never a whole phrase or sentence.
- Every item must cite the snippet numbers (or the page number for leaves_out) that show it.
- rating: how much of the website's story the AIs tell: "full", "part" or "little".
- Short plain items, at most 8 per list. Don't invent facts that are in neither source."""

def _story_name_patterns(data):
    names = list(_match_names_of(data))
    matched = {r.get("matched_as") for r in data.get("records", []) if r.get("matched_as")}
    # The matched strings themselves (e.g. "ACME AI") are searched for too.
    return [_name_pattern(n) for n in dict.fromkeys(names + sorted(matched, key=len, reverse=True)) if n]

_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:[^()]|\([^)]*\))*\)")

def _plain(text):
    """Markdown answer text -> plain text for a snippet."""
    text = _MD_LINK.sub(r"\1", text)
    text = re.sub(r"[*_`#>]+", "", text)
    text = re.sub(r"^\s*(?:[-•]|\d+[.)])\s*", "", text)
    return " ".join(text.split())

_ITEM = re.compile(r"^(?:[-*•+]|\d+[.)])\s+")

def _indent(line):
    return len(line) - len(line.lstrip())

def _answer_units(answer):
    """The answer cut into units: list items (with their indented sub-items when
    the item is just a label like "**Acme AI:**"), headings with the paragraph
    under them, and sentences of plain paragraphs."""
    lines = [l.rstrip() for l in answer.splitlines() if l.strip() and l.strip() != "---"]
    units = []
    for i, line in enumerate(lines):
        s = line.strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if _ITEM.match(s):
            unit = _plain(s)
            if unit.endswith(":") or len(unit) < 60:
                # A label item: its description is in the more-indented lines below.
                children = []
                for later in lines[i + 1:]:
                    if _indent(later) <= _indent(line):
                        break
                    children.append(_plain(later))
                if children:
                    unit = unit.rstrip(":") + ": " + " ".join(children)
            units.append(unit)
        elif s.startswith("#") or (len(_plain(s)) < 60 and not s.endswith(".")):
            # A short heading ("### Acme") is described by the paragraph under it,
            # but never by the next list item or heading (that's a different entry).
            if nxt and not _ITEM.match(nxt) and not nxt.startswith("#"):
                units.append(_plain(s) + ": " + _plain(nxt))
            else:
                units.append(_plain(s))
        else:
            units.extend(_plain(x) for x in re.split(r"(?<=[.!?])\s+(?=[A-Z\"(])", s))
    return [u for u in units if u]

def collect_story_snippets(data, limit=STORY_MAX_SNIPPETS):
    """Sentences or list items describing our brand, from every answer that
    named it, spread across platforms. Returns (snippets, answers_named)."""
    patterns = _story_name_patterns(data)
    named = [r for r in data.get("records", [])
             if r.get("error") is None and r.get("position") and r.get("answer")]
    per_platform = {}
    for r in named:
        found, seen = [], set()
        for u in _answer_units(r["answer"]):
            if any(p.search(u) for p in patterns) and u.lower() not in seen:
                seen.add(u.lower())
                if len(u) > STORY_SNIPPET_CHARS:
                    u = u[:STORY_SNIPPET_CHARS].rsplit(" ", 1)[0] + "…"
                found.append({"platform": r["platform"], "question": r["question"],
                              "run": r.get("run", 1), "matched_as": r.get("matched_as"), "text": u})
        if found:
            per_platform.setdefault(r["platform"], []).append(found)

    # Each platform's snippets in order: first snippet of every answer, then the
    # second of every answer, ... so one long answer can't fill the list.
    queues = {p: [a[i] for i in range(max(map(len, answers))) for a in answers if i < len(a)]
              for p, answers in per_platform.items()}
    # Platforms take turns, one snippet each, skipping repeats.
    picked, texts = [], set()
    while len(picked) < limit and any(queues.values()):
        for q in queues.values():
            while q and len(picked) < limit:
                s = q.pop(0)
                if s["text"].lower() not in texts:
                    texts.add(s["text"].lower())
                    picked.append(s)
                    break
    for i, s in enumerate(picked, start=1):
        s["n"] = i
    return picked, len(named)

def read_story_pages(data):
    """The website text for the story: the homepage plus up to STORY_MAX_PAGES
    internal pages of the same site, preferring about / programs / courses /
    bootcamp / corporate / partners pages and skipping blog and news pages.
    Visible text only, about STORY_MAX_CHARS in total, shared fairly between the
    pages. Returns (text_for_model, page_urls, full_texts) where full_texts maps
    each page to its whole text before cutting; no text is ever saved."""
    website = normalize_website(data["website"])
    home_url, home_text, links = None, "", []
    for scheme in ("https://", "http://"):
        try:
            home_url, home_text, links = _fetch_page(scheme + website + "/")
            break
        except Exception as e:
            last = e
    if home_url is None:
        raise RuntimeError(f"couldn't read {website}: {type(last).__name__}")

    # Candidate pages: links on the homepage plus the pages the profile read.
    host = urlparse(home_url).netloc.lower().removeprefix("www.")
    hrefs = list(links) + list((data.get("profile") or {}).get("pages_read") or [])
    ranked, seen = [], {home_url.rstrip("/")}
    for href in hrefs:
        url = urljoin(home_url, href).split("#")[0].split("?")[0].rstrip("/")
        p = urlparse(url)
        if (p.scheme not in ("http", "https") or p.netloc.lower().removeprefix("www.") != host
                or url in seen or re.search(r"\.(pdf|jpe?g|png|gif|svg|zip|docx?|xml)$", p.path, re.I)):
            continue
        seen.add(url)
        segments = [s for s in p.path.lower().split("/") if s]
        if any(s in SITE_SKIP_SEGMENTS for s in segments) or \
                any(re.search(STORY_SKIP_WORDS, s) for s in segments):
            continue  # blog, news, legal, account pages...
        rank = next((i for i, h in enumerate(STORY_PAGE_HINTS) if h in p.path.lower()), None)
        if rank is not None:
            ranked.append(((rank, len(segments)), url))
    pages = [u for _, u in sorted(ranked, key=lambda c: c[0])][:STORY_MAX_PAGES]

    texts = [(home_url, home_text)]
    for u in pages:
        try:
            final_url, page_text, _ = _fetch_page(u)  # SITE_TIMEOUT (15 s) each
            if final_url.rstrip("/") not in {t[0].rstrip("/") for t in texts}:
                texts.append((final_url, page_text))
        except Exception as e:
            log.info(f"  (skipped {u}: {type(e).__name__})")

    # Share the character budget: short pages give their unused share to the others.
    budget, left, shares = STORY_MAX_CHARS, len(texts), {}
    for url, t in sorted(texts, key=lambda x: len(x[1])):
        shares[url] = min(len(t), budget // left)
        budget -= shares[url]
        left -= 1
    chunks = [f"[P{i}] {url}\n{t[:shares[url]]}" for i, (url, t) in enumerate(texts, start=1)]
    text = "\n\n".join(chunks)
    if len(text.strip()) < 200:
        raise RuntimeError("the website pages couldn't be read")
    return text, [u for u, _ in texts], dict(texts)

def analyze_story(data):
    """Compare how the website and the AIs describe the company. One call to
    STORY_MODEL (no web search). The page text is used but never saved."""
    snippets, n_named = collect_story_snippets(data)
    base = {"model": STORY_MODEL, "answers_named": n_named, "snippets": snippets,
            "created": datetime.now().isoformat(timespec="seconds")}
    if n_named < STORY_MIN_NAMED or not snippets:
        return {**base, "status": "not_enough"}

    site_text, pages, full_texts = read_story_pages(data)
    numbered = "\n".join(f"[S{s['n']}] ({s['platform']}) {s['text']}" for s in snippets)
    prompt_input = (f"Company: {data.get('brand')}\n\nWEBSITE TEXT\n{site_text}\n\nAI SNIPPETS\n{numbered}"
                    "\n\nReply with the json object described above.")
    r = with_rate_limit_retry(lambda: with_time_limit(
        lambda: openai_provider.openai_client.responses.create(
            model=STORY_MODEL,
            instructions=STORY_PROMPT,
            input=prompt_input,
            text={"format": {"type": "json_object"}},
        ), config.STORY_TIME_LIMIT, "story"), "Story")
    out = _json_from_text(r.output_text)
    usage = getattr(r, "usage", None)
    in_tok = getattr(usage, "input_tokens", None)
    out_tok = getattr(usage, "output_tokens", None)
    base["model_input"] = {
        "website_chars": len(site_text),
        "total_chars": len(STORY_PROMPT) + len(prompt_input),
        "input_tokens": in_tok, "output_tokens": out_tok,
        "estimated_cost_usd": (round((in_tok * STORY_PRICE_INPUT + out_tok * STORY_PRICE_OUTPUT) / 1e6, 5)
                               if in_tok is not None and out_tok is not None else None),
    }

    by_n = {s["n"]: s for s in snippets}
    dropped = 0

    def snippet_items(key, extra=()):
        nonlocal dropped
        items = []
        for it in out.get(key) or []:
            if not isinstance(it, dict) or not isinstance(it.get("text"), str) or not it["text"].strip():
                dropped += 1
                continue
            raw = it.get("snippets", it.get("snippet"))
            nums = [n for n in (_ref_number(x, "S") for x in (raw if isinstance(raw, list) else [raw]))
                    if n in by_n]
            if not nums:
                dropped += 1  # no valid snippet number: dropped
                continue
            item = {"text": " ".join(it["text"].split()),
                    "evidence": [{"n": n, "platform": by_n[n]["platform"],
                                  "question": by_n[n]["question"], "quote": by_n[n]["text"]}
                                 for n in dict.fromkeys(nums)]}
            for k in extra:
                if k == "page" and _page_ok(it.get("page"), pages):
                    item["page"] = pages[_ref_number(it["page"], "P") - 1]
                elif k == "keywords":
                    # Short key words only: one to three words each, at most four.
                    raw_k = it.get("keywords") if isinstance(it.get("keywords"), list) else []
                    item["keywords"] = list(dict.fromkeys(
                        " ".join(w.split()) for w in raw_k
                        if isinstance(w, str) and 1 <= len(w.split()) <= 3))[:4]
                elif k not in ("page", "keywords") and isinstance(it.get(k), str) and it[k].strip():
                    item[k] = " ".join(it[k].split())
            items.append(item)
        return items

    leaves_out = []
    for it in out.get("leaves_out") or []:
        if isinstance(it, dict) and isinstance(it.get("text"), str) and it["text"].strip() \
                and _page_ok(it.get("page"), pages):
            leaves_out.append({"text": " ".join(it["text"].split()),
                               "page": pages[_ref_number(it["page"], "P") - 1]})
        else:
            dropped += 1  # no valid page number: dropped

    # Differences: the site's words must really be on the page. Check them
    # against the full page text; record where they were found, if anywhere.
    differs = []
    for item in snippet_items("differs_from_site", extra=("topic", "ai_says", "site_quote", "page")):
        quote = item.get("site_quote") or ""
        order = ([item["page"]] if item.get("page") in full_texts else []) + \
                [u for u in full_texts if u != item.get("page")]
        found_on = next((u for u in order if quote and _contains(full_texts[u], quote)), None)
        item["site_quote_verified"] = found_on is not None
        if found_on:
            item["page"] = found_on
        differs.append(item)

    # Claims not found by the model: search the FULL text of every page read
    # for their short key words (no model call). They stay in this list either
    # way; a match is shown with the page's own words around it, to check.
    not_found = []
    for item in snippet_items("not_found_on_pages", extra=("keywords",)):
        item["keyword_check"] = find_keywords(item.get("keywords") or [], full_texts)
        not_found.append(item)

    rating = out.get("rating") if out.get("rating") in ("full", "part", "little") else None
    return {**base, "status": "ok",
            "website_says": " ".join(str(out.get("website_says") or "").split()) or None,
            "ai_says": " ".join(str(out.get("ai_says") or "").split()) or None,
            "rating": rating,
            "gets_right": snippet_items("gets_right"),
            "leaves_out": leaves_out,
            # same subject (price, date, number, place...) with a different value
            "differs_from_site": differs,
            # AI claims the model didn't find on the pages read (they may be on other pages)
            "not_found_on_pages": not_found,
            "pages": pages,                 # the pages read for this comparison
            "dropped_items": dropped}


STORY_CONTEXT_WORDS = 20   # page words shown around a key-word match
STORY_MAX_MENTIONS = 3     # matches shown per item
STORY_NEAR_WORDS = 40      # two key words must be at most this many words apart

def find_keywords(keywords, full_texts):
    """Search every page's full text for the item's key words. A page counts as a
    match only when at least TWO different key words appear within STORY_NEAR_WORDS
    words of each other there; one common word alone is not a match. For each match,
    keep the page's own words around the pair (about STORY_CONTEXT_WORDS, more if
    the pair is further apart). Returns
    {"keywords", "found": [key words in a match], "mentions": [{"keywords", "page", "context"}]}."""
    mentions, found = [], []
    if len(keywords) >= 2:
        for url, text in full_texts.items():
            tokens = text.split()
            joined = " ".join(tokens)
            # Word positions (start, end) of every occurrence of every key word.
            hits = []
            for kw in keywords:
                for m in _word_pattern(kw).finditer(joined):
                    start = joined[:m.start()].count(" ")
                    hits.append((start, start + len(m.group(0).split()), kw))
            hits.sort()
            best = None  # the closest pair of two different key words
            for i, a in enumerate(hits):
                for b in hits[i + 1:]:
                    if b[0] - a[1] > STORY_NEAR_WORDS:
                        break
                    # Different key words at separate places ("Beirut" inside
                    # "Beirut Digital District" is the same mention, not two).
                    if b[2] != a[2] and b[0] >= a[1] and (best is None or b[0] - a[1] < best[1][0] - best[0][1]):
                        best = (a, b)
            if not best:
                continue
            a, b = best
            for kw in (a[2], b[2]):
                if kw not in found:
                    found.append(kw)
            if len(mentions) < STORY_MAX_MENTIONS:
                lo, hi = a[0], max(a[1], b[1])
                pad = max(0, (STORY_CONTEXT_WORDS - (hi - lo)) // 2)
                lo, hi = max(0, lo - pad), min(len(tokens), hi + pad)
                mentions.append({"keywords": [a[2], b[2]], "keyword": f"{a[2]} + {b[2]}",
                                 "page": url,
                                 "context": ("…" if lo > 0 else "") + " ".join(tokens[lo:hi])
                                            + ("…" if hi < len(tokens) else "")})
    return {"keywords": keywords, "found": found, "mentions": mentions,
            "rule": f"two key words within {STORY_NEAR_WORDS} words"}

def _ref_number(x, prefix):
    """3, "3", "S3" or "[S3]" -> 3; anything else -> None."""
    m = re.fullmatch(rf"\[?{prefix}?(\d+)\]?", str(x).strip(), re.I) if x is not None else None
    return int(m.group(1)) if m else None

def _page_ok(page, pages):
    n = _ref_number(page, "P")
    return n is not None and 1 <= n <= len(pages)

def restory_file(path):
    """Run only the story analysis for a saved check and save it back."""
    data = load_results(path)
    if data.get("story"):
        data["story_previous"] = data["story"]  # keep the story being replaced
    try:
        data["story"] = analyze_story(data)
    except Exception as e:
        data["story"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
    save_results(data, path)
    return data["story"]
