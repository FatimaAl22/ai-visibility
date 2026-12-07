import os, re, sys, json, time, threading, logging, uuid
from functools import partial
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import urllib.request, urllib.error, urllib.robotparser
from urllib.parse import urljoin, urlparse, urlunparse, parse_qsl, urlencode
from html.parser import HTMLParser
from datetime import datetime
from dotenv import load_dotenv
from openai import OpenAI
from google import genai
from google.genai import types, errors as genai_errors
import anthropic

load_dotenv()
openai_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
gemini_client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(timeout=60000),  # 60 s, in milliseconds
)

OPENAI_MODEL = "gpt-4o-mini"          # brand extraction, profile detection, question generation (cheap)
OPENAI_ANSWER_MODEL = "gpt-6-luna"    # the OpenAI answers being checked; --openai-model overrides
GEMINI_MODEL = "gemini-3.8-flash"
ANTHROPIC_MODEL = "claude-haiku-5-5"
USE_GEMINI = True      # set to False to leave Gemini out
USE_ANTHROPIC = True   # set to False to leave Anthropic out
RUNS_PER_QUESTION = 3  # AI answers vary, so ask each question this many times per platform
GENERATE_QUESTIONS = True  # build questions from the brand's website; False = use questions.txt
# Companies to leave out of the competitor analysis (e.g. a partner), matched
# without regard to case against each company's name and its merged variants.
# --exclude "Name" adds to this for one run (or one --reanalyze).
EXCLUDED_COMPETITORS = []

SITE_TIMEOUT = 15          # seconds per page
SITE_MAX_PAGES = 3         # internal pages to read besides the homepage
SITE_MAX_CHARS = 8000      # visible text sent to the model
SITE_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
# Internal links worth reading, in order of preference.
SITE_PAGE_HINTS = ("about", "service", "course", "training", "corporate",
                   "program", "solution", "bootcamp", "academy", "offer", "product")
# Addresses never read: articles and listing pages say little about the company.
SITE_SKIP_SEGMENTS = {"blog", "blogs", "news", "tag", "tags", "category", "categories",
                      "author", "authors", "press", "article", "articles", "post", "posts",
                      "event", "events", "feed", "page"}

GEMINI_SEARCH_TOOL = types.Tool(google_search=types.GoogleSearch())
# Gemini 3 thinking depth: "low", "medium" (the model's default) or "high"
# ("minimal" isn't supported by 3.8 Flash). The docs say "low" reduces
# time-to-answer; these answers are short recommendation lists, so "low" is used.
GEMINI_THINKING_LEVEL = "low"
GEMINI_RETRIES = 3        # extra tries after a 503 or a timeout
GEMINI_RETRY_WAIT = 10    # seconds between tries

WORKERS = 6               # answer calls running at once; --workers overrides
DEADLINE = 45             # seconds to wait for one answer (retries included); --deadline overrides.
                          # A late answer is recorded as "Didn't answer" (timed out).
RATE_LIMIT_RETRIES = 3    # extra tries after a 429 (rate limit), on any platform
RATE_LIMIT_WAIT = 20      # seconds before the 1st retry; 2x, 3x for the next ones
                          # (or the server's Retry-After, if it asks for longer)

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.path.join(HERE, "results")   # one <id>.json per check

# Per-thread counters for the answer call being made in that thread.
_call_stats = threading.local()

# Notes such as retries go to this logger, never to print(). The command line
# shows them on screen; code that imports run_check sees nothing unless it
# sets up logging itself.
log = logging.getLogger("ai_visibility")
log.addHandler(logging.NullHandler())

_KEY_LIKE = re.compile(r"\b(sk-[A-Za-z0-9_\-*]{8,}|AIza[0-9A-Za-z_\-]{20,})")

def scrub_secrets(text):
    """Remove API keys (and anything shaped like one) from an error message
    before it is saved, logged or shown."""
    if not text:
        return text
    for var in ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        key = os.getenv(var)
        if key and len(key) >= 8:
            text = text.replace(key, "[hidden]")
    return _KEY_LIKE.sub("[hidden]", text)

def _count(name):
    setattr(_call_stats, name, getattr(_call_stats, name, 0) + 1)

# The Anthropic client is created on first use, so a missing key doesn't stop
# runs without Anthropic. 60 s timeout, no automatic SDK retries.
_anthropic_client = None

def anthropic_client():
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.Anthropic(
            api_key=os.getenv("ANTHROPIC_API_KEY"), timeout=60.0, max_retries=0)
    return _anthropic_client

# ---------- Cited sources (url, title and domain only; never page text) ----------

# Query parameters that only track the click, dropped from saved addresses.
TRACKING_PARAMS = {"gclid", "fbclid", "msclkid", "yclid", "dclid", "mc_cid", "mc_eid",
                   "_hsenc", "_hsmkt", "srsltid", "igshid", "ref_src", "ref_url"}

def clean_url(url):
    """Drop tracking parameters (utm_*, gclid, ...) and the #fragment
    (including #:~:text= highlights). The rest of the address is kept."""
    try:
        p = urlparse((url or "").strip())
    except ValueError:
        return url
    if p.scheme not in ("http", "https"):
        return url
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS]
    return urlunparse(p._replace(query=urlencode(query, doseq=True), fragment=""))

def url_domain(url):
    """"https://www.Example.com:443/a" -> "example.com" ("" if there is none)."""
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""
    return host.removeprefix("www.")

_DOMAIN_LIKE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$", re.I)
# Gemini's grounding chunks point to a Google redirect, not to the page itself.
_REDIRECT_HOSTS = ("vertexaisearch.cloud.google.com",)

def make_source(url, title):
    """One cited source: {"url", "title", "domain", "url_known"}.
    url_known is False when the platform gave only a redirect address: the
    domain then comes from the title when the title looks like a domain."""
    title = " ".join(str(title or "").split())[:300] or None
    host = url_domain(url)
    if host.endswith(_REDIRECT_HOSTS):
        t = (title or "").lower().removeprefix("www.")
        return {"url": url, "title": title,
                "domain": t if _DOMAIN_LIKE.match(t) else None, "url_known": False}
    return {"url": clean_url(url), "title": title, "domain": host or None, "url_known": True}

def dedupe_sources(sources):
    """One entry per page in one answer: the same cleaned address, or (when only
    a redirect is known) the same domain and title."""
    out, seen = [], set()
    for s in sources:
        if not s.get("url") and not s.get("domain"):
            continue
        key = (("url", s["url"].rstrip("/").lower()) if s.get("url_known")
               else ("redirect", s.get("domain"), (s.get("title") or "").lower()))
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out

def openai_sources(response):
    """OpenAI Responses API: the url_citation annotations on the message's output_text."""
    found = []
    for item in getattr(response, "output", None) or []:
        if getattr(item, "type", None) != "message":
            continue
        for part in getattr(item, "content", None) or []:
            for ann in getattr(part, "annotations", None) or []:
                if getattr(ann, "type", None) == "url_citation" and getattr(ann, "url", None):
                    found.append(make_source(ann.url, getattr(ann, "title", None)))
    return dedupe_sources(found)

def gemini_sources(response):
    """Gemini: grounding_metadata.grounding_chunks[].web (uri, title). The uri is
    a vertexaisearch redirect; the title is usually the site's domain."""
    found = []
    meta = getattr(response.candidates[0], "grounding_metadata", None) if response.candidates else None
    for chunk in getattr(meta, "grounding_chunks", None) or []:
        web = getattr(chunk, "web", None)
        if web is not None and (getattr(web, "uri", None) or getattr(web, "title", None)):
            found.append(make_source(getattr(web, "uri", None), getattr(web, "title", None)))
    return dedupe_sources(found)

def anthropic_sources(blocks):
    """Anthropic: the web_search_result_location citations on the answer's text
    blocks (url, title). cited_text and encrypted fields are not kept."""
    found = []
    for b in blocks:
        if getattr(b, "type", None) != "text":
            continue
        for c in getattr(b, "citations", None) or []:
            if getattr(c, "type", None) == "web_search_result_location" and getattr(c, "url", None):
                found.append(make_source(c.url, getattr(c, "title", None)))
    return dedupe_sources(found)

def ask_openai(question, model=None):
    """Returns (answer text, {"sources": [...]})."""
    r = openai_client.responses.create(
        model=model or OPENAI_ANSWER_MODEL,
        tools=[{"type": "web_search"}],  # current tool type ("web_search_preview" is legacy)
        input=question,
    )
    return r.output_text, {"sources": openai_sources(r)}

def _gemini_should_retry(e):
    """True for a 503 (overloaded), a 504 deadline, or a client-side timeout."""
    if isinstance(e, genai_errors.APIError) and e.code in (503, 504):
        return True
    while e is not None:  # timeouts can be wrapped in other exceptions
        if "timeout" in type(e).__name__.lower():
            return True
        e = e.__cause__ or e.__context__
    return False

def gemini_search_info(response):
    """Whether Google Search was used, from the response's grounding metadata.
    Note: web_search_queries lists the queries Gemini reports (tied to cited
    sources), so it isn't the billed search count."""
    meta = None
    if response.candidates:
        meta = getattr(response.candidates[0], "grounding_metadata", None)
    queries = list(getattr(meta, "web_search_queries", None) or [])
    sources = len(getattr(meta, "grounding_chunks", None) or [])
    return {"used": bool(queries or sources), "count": len(queries),
            "queries": queries, "sources": sources}

def ask_gemini(question):
    """Returns (answer text, extra record fields)."""
    for attempt in range(1 + GEMINI_RETRIES):
        try:
            r = gemini_client.models.generate_content(
                model=GEMINI_MODEL,
                contents=question,
                # Google Search grounding, as in the current Gemini docs.
                config=types.GenerateContentConfig(
                    tools=[GEMINI_SEARCH_TOOL],
                    thinking_config=types.ThinkingConfig(thinking_level=GEMINI_THINKING_LEVEL)),
            )
            return r.text, {"searches": gemini_search_info(r), "sources": gemini_sources(r)}
        except Exception as e:
            if attempt == GEMINI_RETRIES or not _gemini_should_retry(e):
                raise  # reported by the question loop, which moves on
            _count("gemini_retries")
            log.info(f"    Gemini: {type(e).__name__}, retrying in {GEMINI_RETRY_WAIT}s "
                     f"(try {attempt + 2} of {1 + GEMINI_RETRIES})")
            time.sleep(GEMINI_RETRY_WAIT)

def is_rate_limit(e):
    """True for a 429 from any of the three SDKs."""
    code = (getattr(e, "status_code", None) or getattr(e, "code", None)
            or getattr(getattr(e, "response", None), "status_code", None))
    return code == 429 or type(e).__name__ == "RateLimitError"

def _retry_after(e):
    """Seconds the server asked us to wait (Retry-After header), if any."""
    headers = getattr(getattr(e, "response", None), "headers", None)
    try:
        return float(headers.get("retry-after")) if headers else None
    except (TypeError, ValueError):
        return None

def with_rate_limit_retry(fn, label):
    """Call fn(); on a 429 wait and try again, up to RATE_LIMIT_RETRIES times.
    After that the error is raised, recorded by the caller, and the run moves on."""
    for attempt in range(1 + RATE_LIMIT_RETRIES):
        try:
            return fn()
        except Exception as e:
            if attempt == RATE_LIMIT_RETRIES or not is_rate_limit(e):
                raise
            wait = max(RATE_LIMIT_WAIT * (attempt + 1), _retry_after(e) or 0)
            _count("rate_limit_retries")
            log.info(f"    {label}: rate limited (429), retrying in {wait:.0f}s "
                     f"(try {attempt + 2} of {1 + RATE_LIMIT_RETRIES})")
            time.sleep(wait)

# Anthropic's server-side web search tool (runs on Anthropic's servers; billed
# per search). web_search_20250305 is the version the docs list as compatible
# with every model that supports web search.
# max_uses caps searches per answer (the docs: 1-3 is typical for single-fact questions).
ANTHROPIC_WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search", "max_uses": 3}

def ask_anthropic(question):
    """Returns (answer text, {"sources": [...]})."""
    messages = [{"role": "user", "content": question}]
    for _ in range(3):  # a long search turn may pause; continue it at most twice
        r = anthropic_client().messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=4096,
            tools=[ANTHROPIC_WEB_SEARCH],
            messages=messages,
        )
        if r.stop_reason != "pause_turn":
            break
        # Send the paused turn back unchanged so Claude can carry on.
        so_far = messages[1]["content"] if len(messages) > 1 else []
        messages = [messages[0], {"role": "assistant", "content": list(so_far) + list(r.content)}]
    if r.stop_reason == "refusal":
        raise RuntimeError("Claude declined to answer this question")

    # The answer is built only from the model's text blocks. Search queries
    # (server_tool_use) and search results (web_search_tool_result) are skipped,
    # and so is narration written before the last search ("I'll search for...").
    blocks = list(r.content)
    last_search = max((i for i, b in enumerate(blocks)
                       if b.type in ("server_tool_use", "web_search_tool_result")), default=-1)
    answer = blocks[last_search + 1:]
    return ("".join(b.text for b in answer if b.type == "text"),
            {"sources": anthropic_sources(answer)})

def extract_brands(answer):
    r = openai_client.chat.completions.create(
        model=OPENAI_MODEL,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content":
                "List every company or brand recommended in the text, in the order "
                "they first appear. Reply as JSON: {\"brands\": [\"...\", \"...\"]}"},
            {"role": "user", "content": answer},
        ],
    )
    return json.loads(r.choices[0].message.content)["brands"]

def _name_pattern(name):
    """Whole-word, case-insensitive: "acme" matches "Acme", "ACME AI" and
    "Acme AI Inc." but not "Acmes". Spaces in the name match any spacing."""
    words = r"\s+".join(re.escape(w) for w in name.split())
    return re.compile(rf"(?<!\w){words}(?!\w)", re.I)

def find_brand(names, brands):
    """(position, exact listed brand string) of the first listed brand that
    contains any of the names as a whole word, or (None, None).
    names: one name or a list of names."""
    if isinstance(names, str):
        names = [names]
    patterns = [_name_pattern(n) for n in names if n and n.strip()]
    for i, b in enumerate(brands, start=1):
        if any(p.search(b) for p in patterns):
            return i, b
    return None, None

def position_of(names, brands):
    """Position only; see find_brand."""
    return find_brand(names, brands)[0]

# Words and signs that join two companies in one brand string:
# "Other Co / ACME", "Acme & Other Co", "Other Co + ACME", "ACME x Other Co",
# "Other Co and ACME", "Other Co (in partnership with ACME)".
_JOINT_SPLIT = re.compile(
    r"\s*(?:[/&+|,;×]|\s(?:and|x|with|in\s+partnership\s+with|partnered\s+with|"
    r"together\s+with|in\s+collaboration\s+with|powered\s+by|by)\s)\s*", re.I)

def joint_partners(names, brand):
    """The other companies named in a brand string that names ours together
    with another one, e.g. "Other Co + ACME" -> ["Other Co"]. [] when the
    string is only ours ("ACME AI", "Acme-AI", "ACME (Paris)") or not ours."""
    if isinstance(names, str):
        names = [names]
    patterns = [_name_pattern(n) for n in names if n and n.strip()]
    if not any(p.search(brand) for p in patterns):
        return []
    unbracketed = " ".join(re.sub(r"[()\[\]{}]", " ", brand).split())  # "(with X)" -> "with X"
    parts = [p.strip(" \"'.-–—:") for p in _JOINT_SPLIT.split(unbracketed)]
    parts = [p for p in parts if re.search(r"[^\W\d_]", p)]  # keep parts with letters
    if len(parts) < 2 or not any(any(pt.search(p) for pt in patterns) for p in parts):
        return []
    return [p for p in parts if not any(pt.search(p) for pt in patterns)]

# ---------- Question generation from the brand's website ----------

class _PageParser(HTMLParser):
    """Collects visible text (no script/style/etc.) and the page's links."""
    SKIP = {"script", "style", "noscript", "template", "svg", "head", "iframe"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.links, self._skip = [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            text = " ".join(data.split())
            if text:
                self.parts.append(text)

def _fetch_page(url):
    """Returns (final_url, visible_text, links) for an HTML page."""
    req = urllib.request.Request(url, headers={
        "User-Agent": SITE_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en",
    })
    with urllib.request.urlopen(req, timeout=SITE_TIMEOUT) as resp:
        if "html" not in resp.headers.get("Content-Type", ""):
            raise ValueError(f"not an HTML page ({resp.headers.get('Content-Type')})")
        charset = resp.headers.get_content_charset() or "utf-8"
        html = resp.read(2_000_000).decode(charset, errors="replace")
        final_url = resp.geturl()
    parser = _PageParser()
    parser.feed(html)
    return final_url, "\n".join(parser.parts), parser.links

def fetch_site_text(website):
    """Homepage plus up to SITE_MAX_PAGES internal pages, as visible text."""
    home_url, text, links = None, "", []
    for scheme in ("https://", "http://"):
        try:
            home_url, text, links = _fetch_page(scheme + website)
            break
        except Exception as e:
            last_error = e
    if home_url is None:
        raise RuntimeError(f"could not fetch {website}: {type(last_error).__name__}: {last_error}")

    # Pick internal pages whose address looks like About / Services / Courses.
    host = urlparse(home_url).netloc.lower().removeprefix("www.")
    candidates = []
    for href in links:
        url = urljoin(home_url, href).split("#")[0].rstrip("/")
        parsed = urlparse(url)
        if (parsed.scheme in ("http", "https")
                and parsed.netloc.lower().removeprefix("www.") == host
                and url != home_url.rstrip("/") and url not in candidates):
            path = parsed.path.lower()
            segments = [s for s in path.split("/") if s]
            if any(s in SITE_SKIP_SEGMENTS for s in segments):
                continue  # blog, news, tag, category, ...
            rank = next((i for i, h in enumerate(SITE_PAGE_HINTS) if h in path), None)
            if rank is not None and not re.search(r"\.(pdf|jpg|jpeg|png|zip|docx?)$", path):
                # Prefer short, top-level addresses (/about-us over /about-us/team/x).
                candidates.append(((rank, len(segments)), url))
    pages, seen = [], set()
    for _, url in sorted(candidates, key=lambda c: c[0]):
        if url not in seen and len(pages) < SITE_MAX_PAGES:
            seen.add(url)
            pages.append(url)

    chunks, read = [f"[{home_url}]\n{text}"], [home_url]
    for url in pages:
        try:
            final_url, page_text, _ = _fetch_page(url)
            chunks.append(f"[{final_url}]\n{page_text}")
            read.append(final_url)
        except Exception as e:
            log.info(f"  (skipped {url}: {type(e).__name__})")
    combined = "\n\n".join(chunks)[:SITE_MAX_CHARS]
    if len(combined.strip()) < 200:
        raise RuntimeError("the site has almost no readable text (it may need JavaScript to load)")
    return combined, read

def normalize_website(raw):
    """"example.com", "www.example.com" or "https://www.example.com/about" -> "www.example.com" / "example.com"."""
    host = raw.strip().split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    return host.split("@")[-1].split(":", 1)[0].lower().strip(".")

def domain_stem(website):
    """The domain name without www. and the extension: "www.example.com" -> "example"."""
    return website.removeprefix("www.").split(".")[0]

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
        os.makedirs(RESULTS_DIR, exist_ok=True)
        path = os.path.join(RESULTS_DIR,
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
    r = openai_client.responses.create(
        model=OPENAI_MODEL,
        input=[{"role": "system", "content": JSON_REPAIR_PROMPT},
               {"role": "user", "content": text}],
        text={"format": {"type": "json_object"}},
    )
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
    r = openai_client.responses.create(
        model=OPENAI_MODEL,
        tools=[{"type": "web_search"}],
        input=IDENTITY_PROMPT.format(website=website,
                                     site_text=(site_text or "(could not be read)")[:SITE_MAX_CHARS]),
    )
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
        r = openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            response_format={"type": "json_object"},
            messages=messages,
        )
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

ALL_PLATFORMS = {"openai": ("OpenAI", ask_openai),
                 "gemini": ("Gemini", ask_gemini),
                 "anthropic": ("Anthropic", ask_anthropic)}

# ---------- Running a check (no input() or print() from here to the command line) ----------

# Stages passed to on_progress(stage, done, total, platform, question).
STAGE_CRAWL = "checking_site"     # "Can AI read your site?", runs alongside the others
STAGE_READING = "reading_website"
STAGE_DETECTING = "detecting_company"
STAGE_QUESTIONS = "generating_questions"
STAGE_ASKING = "asking_platforms"
STAGE_ANSWER = "answer_done"        # after every finished answer
STAGE_ANALYZING = "analyzing_competitors"
STAGE_STORY = "comparing_story"
STAGE_SAVING = "saving"

_notify_lock = threading.RLock()  # on_progress calls never overlap, from any thread

def _notify(on_progress, stage, done=0, total=0, platform=None, question=None):
    if on_progress:
        with _notify_lock:
            on_progress(stage, done, total, platform, question)

def default_platforms():
    """Platform keys used when none are given: OpenAI plus the USE_ flags."""
    return ["openai"] + (["gemini"] if USE_GEMINI else []) + (["anthropic"] if USE_ANTHROPIC else [])

def detect_company(website, on_progress=None):
    """Read the website and detect the company's name and location.
    Returns {"site": (text, pages) or None, "detected": {...}, "warnings": [...]}.
    Never raises for a site or detection failure: it is listed in "warnings"."""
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
    try:
        detected = detect_identity(website, site[0] if site else "")
    except Exception as e:
        warnings.append(f"Detection failed: {type(e).__name__}: {e}")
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
    return {"site": site, "detected": detected, "warnings": [scrub_secrets(w) for w in warnings]}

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

class AnswerTimedOut(Exception):
    pass

def _call_with_deadline(fn, deadline, stats):
    """Run fn() in its own thread and wait at most `deadline` seconds.
    Returns fn's value; raises AnswerTimedOut if it is late, or fn's own error.
    A late call can't be stopped: it finishes in the background and its
    result is thrown away. stats["live"] becomes that call's retry counters."""
    box = {}
    finished = threading.Event()

    def target():
        _call_stats.__dict__.clear()
        stats["live"] = _call_stats.__dict__  # same dict, so retries show even if late
        try:
            box["value"] = fn()
        except BaseException as e:
            box["error"] = e
        finally:
            finished.set()

    threading.Thread(target=target, daemon=True, name="answer-call").start()
    if not finished.wait(deadline):
        raise AnswerTimedOut(f"timed out after {deadline:g}s")
    if "error" in box:
        raise box["error"]
    return box["value"]

def _answer_one(question, name, ask, run, match_names, deadline=DEADLINE):
    """One answer and its brands. Runs in a worker thread. Never raises:
    errors go in the record. An answer not back within `deadline` seconds
    (retries included) is recorded as timed out: "Didn't answer"."""
    record = {
        "question": question,
        "platform": name,
        "run": run,
        "answer": None,
        "brands": [],
        "position": None,
        "matched_as": None,        # the exact listed brand string that matched
        "joint_entries": [],       # strings naming us with another company: counted for us
        "other_brands": [],        # the other companies listed (joint entries left out)
        "error": None,             # why there is no answer ("timed out", or the error)
        "timed_out": False,        # True = no answer within the deadline ("Didn't answer")
        "seconds": None,           # how long the answer call took, retries and waits included
        "rate_limit_retries": 0,   # 429 retries for this answer
        "sources": [],             # pages the answer cited: {url, title, domain, url_known}
    }
    if name == "Gemini":
        record["retries"] = 0      # Gemini 503/504/timeout retries for this answer
    stats = {}
    t0 = time.perf_counter()
    try:
        try:
            reply = _call_with_deadline(
                lambda: with_rate_limit_retry(lambda: ask(question), name), deadline, stats)
        except AnswerTimedOut:
            record["timed_out"] = True
            record["error"] = "timed out"
            return record
        finally:
            live = dict(stats.get("live", {}))
            record["seconds"] = round(time.perf_counter() - t0, 2)
            record["rate_limit_retries"] = live.get("rate_limit_retries", 0)
            if name == "Gemini":
                record["retries"] = live.get("gemini_retries", 0)
        # A platform may return (text, extra fields): "sources", Gemini's "searches".
        if isinstance(reply, tuple):
            reply, extra = reply
            record.update(extra)
        record["answer"] = reply
        record["brands"] = with_rate_limit_retry(
            lambda: extract_brands(record["answer"]), "Brand extraction")
        record["position"], record["matched_as"] = find_brand(match_names, record["brands"])
        # A string naming us together with another company ("Other Co + ACME")
        # counts for us (above) and never as a mention of the other company.
        record["joint_entries"] = [
            {"brand": b, "position": i, "with": partners}
            for i, b in enumerate(record["brands"], start=1)
            if (partners := joint_partners(match_names, b))]
        record["other_brands"] = [b for b in record["brands"]
                                  if find_brand(match_names, [b])[0] is None]
    except Exception as e:
        record["error"] = scrub_secrets(f"{type(e).__name__}: {e}")
    return record

def answer_label(record):
    """How one answer reads in tables: "Named #N", "Not named" or "Didn't answer"."""
    if record is None:
        return "waiting..."
    if record["error"] is not None:
        return "Didn't answer"
    return f"Named #{record['position']}" if record["position"] else "Not named"

def summarize(records, questions, platform_names, runs, workers, deadline=DEADLINE):
    """The summary block of results.json. Answers that failed or timed out
    ("Didn't answer") don't count towards the score. "failed" counts errors
    only; timeouts are counted separately in "timed_out"."""
    def tally(rs):
        ok = [r for r in rs if r["error"] is None]
        hits = [r for r in ok if r["position"] is not None]
        late = sum(1 for r in rs if r.get("timed_out"))
        return {"named": len(hits), "answers": len(ok), "failed": len(rs) - len(ok) - late,
                "timed_out": late,
                "best_position": min((r["position"] for r in hits), default=None)}

    succeeded = [r for r in records if r["error"] is None]
    timed_out = sum(1 for r in records if r.get("timed_out"))
    named = [r for r in succeeded if r["position"] is not None]
    total = len(succeeded)

    # Timing per platform, over every answer call (failed ones included).
    # Calls run in parallel, so these totals add up to more than the wall time.
    timing = {}
    for name in platform_names:
        rs = [r for r in records if r["platform"] == name and r["seconds"] is not None]
        slowest = max(rs, key=lambda r: r["seconds"], default=None)
        timing[name] = {
            "answers": len(rs),
            "total_seconds": round(sum(r["seconds"] for r in rs), 1),
            "average_seconds": round(sum(r["seconds"] for r in rs) / len(rs), 1) if rs else None,
            "slowest_seconds": slowest["seconds"] if slowest else None,
            "slowest_question": slowest["question"] if slowest else None,
            "slowest_run": slowest["run"] if slowest else None,
            "rate_limit_retries": sum(r["rate_limit_retries"] for r in rs),
            "timed_out": sum(1 for r in rs if r.get("timed_out")),
        }
        if name == "Gemini":
            timing[name]["gemini_retries"] = sum(r.get("retries", 0) for r in rs)

    return {
        "runs_per_question": runs,
        "answers_succeeded": total,
        "answers_failed": len(records) - total - timed_out,
        "answers_timed_out": timed_out,   # "Didn't answer": no reply within the deadline
        "answers_named": len(named),
        "percent_named": round(100 * len(named) / total, 1) if total else 0.0,
        "named_first": sum(1 for r in named if r["position"] == 1),
        "per_platform": {n: tally([r for r in records if r["platform"] == n])
                         for n in platform_names},
        "per_question": [
            {"question": q,
             **tally([r for r in records if r["question"] == q]),
             "per_platform": {n: tally([r for r in records
                                        if r["question"] == q and r["platform"] == n])
                              for n in platform_names}}
            for q in questions
        ],
        # each distinct matched brand string -> how many answers it appeared in
        "matched_as": dict(Counter(r["matched_as"] for r in named if r.get("matched_as")).most_common()),
        # Brand strings that name us together with another company, for review.
        # Each counts for us, and not for the other company.
        "joint_entries": [
            {"brand": j["brand"], "with": j["with"], "position": j["position"],
             "platform": r["platform"], "question": r["question"], "run": r["run"]}
            for r in succeeded for j in r.get("joint_entries", [])],
        # Other companies: in how many answers each was listed (joint entries left out).
        "other_brands": dict(Counter(b for r in succeeded
                                     for b in dict.fromkeys(r.get("other_brands", []))).most_common()),
        "timing": timing,
        "workers": workers,
        "deadline_seconds": deadline,
    }

# ---------- "Can AI read your site?" (no AI calls, standard library only) ----------

CRAWL_TIMEOUT = 15        # seconds per request
CRAWL_MAX_REQUESTS = 8    # requests in total, all to the entered website
CRAWL_MAX_SECONDS = 60    # stop making new requests after this long
CRAWL_MIN_TEXT = 300      # visible characters below which a page is "mostly empty without JavaScript"

# robots.txt tokens, from each company's own crawler documentation.
AI_CRAWLERS = [
    # (token, company, purpose)
    ("OAI-SearchBot", "OpenAI", "search"),
    ("ChatGPT-User", "OpenAI", "user"),
    ("GPTBot", "OpenAI", "training"),
    ("Claude-SearchBot", "Anthropic", "search"),
    ("Claude-User", "Anthropic", "user"),
    ("ClaudeBot", "Anthropic", "training"),
    ("Google-Extended", "Google", "training"),   # robots.txt-only: Gemini training and grounding
    ("PerplexityBot", "Perplexity", "search"),
    ("Perplexity-User", "Perplexity", "user"),
]
# Full User-Agent strings published by OpenAI and Perplexity (Anthropic publishes
# tokens only, and Google-Extended has no User-Agent of its own).
CRAWLER_USER_AGENTS = {
    "OAI-SearchBot": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36; compatible; "
                      "OAI-SearchBot/1.4; +https://openai.com/searchbot"),
    "PerplexityBot": "Mozilla/5.0 (compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
}

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # every hop is a separate, counted request

class _CrawlBudget:
    """Counts requests and refuses any to another website."""
    def __init__(self, website):
        self.site = website.removeprefix("www.")
        self.used, self.started = 0, time.time()
        self.opener = urllib.request.build_opener(_NoRedirect)

    def allowed_host(self, url):
        return urlparse(url).hostname and urlparse(url).hostname.lower().removeprefix("www.") == self.site

    def get(self, url, user_agent, max_bytes=2_000_000):
        """One request. Returns {url, status, location, content_type, body, error}."""
        out = {"url": url, "status": None, "location": None, "content_type": None,
               "body": None, "error": None}
        if not self.allowed_host(url):
            out["error"] = "not the entered website"
            return out
        if self.used >= CRAWL_MAX_REQUESTS or time.time() - self.started > CRAWL_MAX_SECONDS:
            out["error"] = "skipped (request limit)"
            return out
        self.used += 1
        req = urllib.request.Request(url, headers={
            "User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "en"})
        try:
            resp = self.opener.open(req, timeout=CRAWL_TIMEOUT)
        except urllib.error.HTTPError as e:
            resp = e  # 3xx (redirects aren't followed), 4xx and 5xx land here
        except Exception as e:
            out["error"] = scrub_secrets(f"{type(e).__name__}: {getattr(e, 'reason', e)}")
            return out
        with resp:
            out["status"] = resp.getcode() if hasattr(resp, "getcode") else resp.code
            out["location"] = resp.headers.get("Location")
            out["content_type"] = resp.headers.get("Content-Type", "")
            try:
                raw = resp.read(max_bytes)
                out["body"] = raw.decode(resp.headers.get_content_charset() or "utf-8", errors="replace")
            except Exception:
                out["body"] = ""
        return out

    def get_following(self, url, user_agent, max_hops=3):
        """GET, following redirects within the website. Returns (last response, hops)."""
        hops = []
        for _ in range(max_hops + 1):
            r = self.get(url, user_agent)
            hops.append({"url": url, "status": r["status"], "error": r["error"]})
            if r["status"] in (301, 302, 303, 307, 308) and r["location"]:
                url = urljoin(url, r["location"])
                continue
            return r, hops
        return r, hops

class _HeadParser(HTMLParser):
    """Title, meta description, first <h1>, JSON-LD blocks, and visible text."""
    SKIP = {"script", "style", "noscript", "template", "svg", "head", "iframe"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.description, self.h1 = "", None, None
        self.jsonld, self.text = [], []
        self._skip, self._in = 0, None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in = "title"
        elif tag == "meta" and a.get("name", "").lower() == "description":
            self.description = " ".join(a.get("content", "").split())
        elif tag == "h1" and self.h1 is None:
            self._in, self.h1 = "h1", ""
        elif tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in = "jsonld"
            self.jsonld.append("")
        if tag in self.SKIP:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("title", "h1", "script"):
            self._in = None
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in == "title":
            self.title += data
        elif self._in == "h1":
            self.h1 += data
        elif self._in == "jsonld":
            self.jsonld[-1] += data
        if not self._skip:
            t = " ".join(data.split())
            if t:
                self.text.append(t)

def _jsonld_types(blocks):
    types, bad = [], 0
    def walk(x):
        if isinstance(x, dict):
            t = x.get("@type")
            for v in (t if isinstance(t, list) else [t]):
                if isinstance(v, str) and v not in types:
                    types.append(v)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    for b in blocks:
        try:
            walk(json.loads(b))
        except Exception:
            bad += 1
    return types, bad

def crawl_check(website):
    """How AI crawlers would see the website, without any AI calls.
    At most CRAWL_MAX_REQUESTS requests, all to the entered website.
    Returns {"verdict", "level", "checks": [...], "crawlers": {...}, "requests": n}."""
    website = normalize_website(website)
    budget = _CrawlBudget(website)
    checks = []

    def add(key, title, status, meaning, evidence, core=False):
        # core = decides whether crawlers can read the site (used for the verdict)
        checks.append({"key": key, "title": title, "status": status, "meaning": meaning,
                       "evidence": evidence, "core": core})

    # 1. Homepage as a normal browser, over HTTPS first, then plain HTTP.
    home, hops = budget.get_following(f"https://{website}/", SITE_USER_AGENT)
    https_ok = home["status"] is not None
    if not https_ok:
        http_home, http_hops = budget.get_following(f"http://{website}/", SITE_USER_AGENT)
        if http_home["status"] is not None:
            home = http_home
        hops = hops + http_hops
    final_url = home["url"]
    reachable = home["status"] == 200
    origin = f"{urlparse(final_url).scheme}://{urlparse(final_url).netloc}"
    hop_text = " → ".join(f"{h['url']} ({h['status'] or h['error']})" for h in hops)
    if not reachable:
        add("homepage", "Homepage loads", "problem",
            "The homepage didn't load for a normal browser request, so crawlers likely can't read it either.",
            hop_text, core=True)

    # 2. HTTPS, and whether http:// redirects to it.
    if https_ok and final_url.startswith("https://"):
        r = budget.get(f"http://{website}/", SITE_USER_AGENT)
        loc = urljoin(f"http://{website}/", r["location"]) if r["location"] else ""
        to_https = r["status"] in (301, 302, 303, 307, 308) and loc.startswith("https://")
        ev = f"{hop_text}; http:// answered {r['status'] or r['error']}" + (f" → {loc}" if loc else "")
        if len(hops) > 3:
            ev += f" ({len(hops) - 1} redirects before the page)"
        if to_https:
            add("https", "HTTPS and redirects", "ok",
                "The site uses HTTPS and sends plain http:// visitors there.", ev, core=True)
        else:
            add("https", "HTTPS and redirects", "warning",
                "The site has HTTPS, but http:// doesn't redirect to it, so crawlers may find two copies.",
                ev, core=True)
    else:
        add("https", "HTTPS and redirects", "problem",
            "The site doesn't answer over HTTPS; some crawlers and AI tools skip insecure pages.",
            hop_text, core=True)

    crawlers, sitemaps, blocked_training = {}, [], []
    if reachable:
        # 3. robots.txt: which AI crawlers may read the homepage, and the Sitemap line.
        robots = budget.get(origin + "/robots.txt", SITE_USER_AGENT)
        rp = urllib.robotparser.RobotFileParser()
        body = robots["body"] or ""
        if robots["status"] == 200 and "<html" not in body[:500].lower():
            lines = body.splitlines()
            rp.parse(lines)
            sitemaps = [l.split(":", 1)[1].strip() for l in lines
                        if l.strip().lower().startswith("sitemap:")]
            state = "found"
        elif robots["status"] in (401, 403):
            rp.disallow_all, state = True, f"refused ({robots['status']})"
        elif robots["status"] is not None and robots["status"] >= 500:
            # Crawlers usually treat a server error on robots.txt as "don't crawl for now".
            rp.disallow_all, state = True, f"server error ({robots['status']})"
        elif robots["status"] is not None:
            rp.allow_all, state = True, "not found"
        else:
            rp.allow_all, state = True, f"couldn't be fetched ({robots['error']})"
        for token, company, purpose in AI_CRAWLERS:
            crawlers[token] = {"company": company, "purpose": purpose,
                               "allowed": bool(rp.can_fetch(token, final_url))}

        def listed(purposes):
            return ", ".join(f"{t} {'allowed' if v['allowed'] else 'BLOCKED'}"
                             for t, v in crawlers.items() if v["purpose"] in purposes)

        add("robots", "robots.txt", "ok" if state in ("found", "not found") else "warning",
            ("robots.txt was found." if state == "found" else
             "There's no robots.txt, so nothing is blocked." if state == "not found" else
             "robots.txt couldn't be read normally, so careful crawlers may stay away."),
            f"{origin}/robots.txt: {robots['status'] or robots['error']} ({state})", core=True)
        blocked_search = [t for t, v in crawlers.items()
                          if v["purpose"] in ("search", "user") and not v["allowed"]]
        add("robots_search", "AI search crawlers allowed", "problem" if blocked_search else "ok",
            ("robots.txt blocks some AI search or user-requested crawlers, so those assistants "
             "can't read your homepage to recommend you." if blocked_search else
             "robots.txt lets the AI search crawlers and user-requested fetchers read your homepage."),
            listed(("search", "user")), core=True)
        blocked_training = [t for t, v in crawlers.items()
                            if v["purpose"] == "training" and not v["allowed"]]
        add("robots_training", "AI training crawlers allowed", "warning" if blocked_training else "ok",
            ("robots.txt blocks some training crawlers. Answers that use web search still work, "
             "but these models may learn less about you." if blocked_training else
             "robots.txt lets the AI training crawlers read your homepage."),
            listed(("training",)))
        add("robots_sitemap", "Sitemap listed in robots.txt", "ok" if sitemaps else "warning",
            "robots.txt points crawlers to your sitemap." if sitemaps else
            "robots.txt has no Sitemap line, so crawlers have to find your pages on their own.",
            ", ".join(sitemaps) if sitemaps else "no Sitemap line")

        # 4. The same homepage with two AI crawler User-Agents.
        statuses, refused, differs = [], False, False
        for token, ua in CRAWLER_USER_AGENTS.items():
            r = budget.get(final_url, ua)
            statuses.append(f"{token}: {r['status'] or r['error']}")
            crawlers[token]["http_status"] = r["status"]
            refused |= r["status"] in (403, 429)
            differs |= r["status"] != 200
        ev = f"browser: {home['status']}; " + "; ".join(statuses)
        if refused:
            add("blocking", "Crawlers aren't turned away", "problem",
                "The site answers a normal browser but refuses an AI crawler (403 or 429), so it blocks it.",
                ev, core=True)
        elif differs:
            add("blocking", "Crawlers aren't turned away", "warning",
                "An AI crawler got a different answer than a normal browser.", ev, core=True)
        else:
            add("blocking", "Crawlers aren't turned away", "ok",
                "AI crawlers get the same page as a normal browser.", ev, core=True)

        # 5. What's in the HTML without running JavaScript.
        if "html" in (home["content_type"] or "").lower():
            p = _HeadParser()
            try:
                p.feed(home["body"] or "")
            except Exception:
                pass
            n = len(" ".join(p.text))
            add("no_js", "Readable without JavaScript", "ok" if n >= CRAWL_MIN_TEXT else "problem",
                ("Your homepage's text is in the HTML, so crawlers that don't run JavaScript can read it."
                 if n >= CRAWL_MIN_TEXT else
                 "Your homepage is mostly empty without JavaScript; many AI crawlers don't run it "
                 "and see almost nothing."),
                f"{n:,} visible characters in the raw HTML", core=True)
            title = " ".join(p.title.split())
            add("title", "Page title", "ok" if title else "warning",
                "The page has a title AI tools can use to name it." if title else
                "The page has no title, so AI tools have less to go on.",
                f"\"{title[:120]}\"" if title else "no <title>")
            add("description", "Meta description", "ok" if p.description else "warning",
                "There's a short summary that AI tools and search results can show." if p.description
                else "There's no meta description summarizing the page.",
                f"\"{p.description[:160]}\"" if p.description else "no meta description")
            h1 = " ".join((p.h1 or "").split())
            add("h1", "Main heading", "ok" if h1 else "warning",
                "The page has a main heading (h1) that says what it's about." if h1 else
                "There's no main heading (h1) in the raw HTML.",
                f"\"{h1[:120]}\"" if h1 else "no <h1>")
            types, bad = _jsonld_types(p.jsonld)
            add("jsonld", "Structured data (JSON-LD)", "ok" if types else "warning",
                "Structured data tells AI tools exactly what your organization is and offers." if types
                else "There's no structured data (JSON-LD), which helps AI tools understand who you are.",
                (f"{len(p.jsonld)} block(s): {', '.join(types[:8])}" if types else
                 f"{len(p.jsonld)} block(s), none readable" if p.jsonld else "none found")
                + (f" ({bad} couldn't be parsed)" if bad and types else ""))
        else:
            add("no_js", "Readable without JavaScript", "warning",
                "The homepage isn't an HTML page, so it couldn't be checked.",
                f"Content-Type: {home['content_type']}", core=True)

        # 6. sitemap.xml (the one robots.txt lists, if it's on this website).
        sm_url = next((s for s in sitemaps if budget.allowed_host(s)), origin + "/sitemap.xml")
        r = budget.get(sm_url, SITE_USER_AGENT, max_bytes=200_000)
        head = (r["body"] or "")[:2000]
        is_sitemap = r["status"] == 200 and ("<urlset" in head or "<sitemapindex" in head
                                             or "xml" in (r["content_type"] or ""))
        add("sitemap", "Sitemap answers", "ok" if is_sitemap else "warning",
            "The sitemap answers, listing your pages for crawlers." if is_sitemap else
            "The sitemap address doesn't answer with a sitemap.",
            f"{sm_url}: {r['status'] or r['error']}"
            + (" (not a sitemap)" if r["status"] == 200 and not is_sitemap else ""))

    # Verdict, from the checks that decide whether crawlers can read the site.
    core = [c for c in checks if c["core"]]
    if any(c["status"] == "problem" for c in core):
        verdict, level = "AI crawlers may not be able to read your site", "problem"
    elif any(c["status"] == "warning" for c in core) or blocked_training:
        verdict, level = "AI crawlers can read part of your site", "warning"
    else:
        verdict, level = "AI crawlers can read your site", "ok"
    return {"website": website, "url": final_url, "verdict": verdict, "level": level,
            "checks": checks, "crawlers": crawlers, "requests": budget.used,
            "created": datetime.now().isoformat(timespec="seconds")}

# ---------- "Your story": how the website and the AIs describe the company ----------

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
    r = with_rate_limit_retry(lambda: openai_client.responses.create(
        model=STORY_MODEL,
        instructions=STORY_PROMPT,
        input=prompt_input,
        text={"format": {"type": "json_object"}},
    ), "Story")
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

def _word_pattern(words):
    """Whole words, case-insensitive, any spacing between them."""
    return re.compile(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in words.split()) + r"(?!\w)", re.I)

def _contains(text, quote):
    """True when the quote's words appear in the text in order (case and spacing ignored)."""
    words = re.findall(r"\w+", quote)
    if not words:
        return False
    return re.search(r"(?<!\w)" + r"\W+".join(re.escape(w) for w in words) + r"(?!\w)", text, re.I) is not None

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
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("story"):
        data["story_previous"] = data["story"]  # keep the story being replaced
    try:
        data["story"] = analyze_story(data)
    except Exception as e:
        data["story"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
    save_results(data, path)
    return data["story"]

def recrawl_file(path):
    """Run only the site check for a saved check and save it back."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    try:
        data["crawl"] = crawl_check(data["website"])
    except Exception as e:
        data["crawl"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
    save_results(data, path)
    return data["crawl"]

# ---------- Sites AI relied on (from saved sources; no platform calls) ----------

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
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    data["sources_analysis"] = analyze_sources(data)
    save_results(data, path)
    return data["sources_analysis"]

# ---------- Your fixes (from the saved check only; no AI calls, no web requests) ----------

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
    return {"question": q["question"],
            "sentence": f'None of the {q["answers"]} answers to "{q["question"]}" named you.',
            "proof": {"named_instead": _top_named(recs, _company_namer(data),
                                                  match_names=_match_names(data))}}

def _fix_gap(data):
    t = (data.get("analysis") or {}).get("top_competitor") or {}
    if not t.get("name") or t.get("named", 0) < t.get("us_named", 0):
        return None
    return {"competitor": t["name"],
            "title": f"Close the gap with {t['name']}",
            "sentence": f"AI named {t['name']} in {t['named']} of {t['answers']} answers, "
                        f"and you in {t['us_named']}.",
            "proof": {"per_platform": {p: {"them": v.get("them", 0), "us": v.get("us", 0),
                                           "answers": v.get("answers", 0)}
                                       for p, v in (t.get("per_platform") or {}).items()}}}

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
    return {"sentence": f"No AI answer mentions this: {it['text']}",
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
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    data["fixes"] = analyze_fixes(data)
    save_results(data, path)
    return data["fixes"]

# ---------- Competitor analysis (from saved answers; no platform calls) ----------

GROUPING_PROMPT = """Below is a JSON list of company or organization names taken from AI answers.
Group the strings that refer to the SAME organization: abbreviations, full names,
spelling or capitalization variants, and names with a suffix such as "Inc." or
a city (e.g. "MIT" and "Massachusetts Institute of Technology"; "Acme" and "Acme.com").
Rules:
- Never put two different organizations in one group, even if they are related,
  partners, or have similar names. When unsure, keep them apart.
- A string that names two different organizations stays in a group of its own.
- Every input string must appear in exactly one group, spelled exactly as given.
- The group name is the organization's clearest common name.
Reply with JSON only: {"groups": {"Group name": ["variant", "..."], "...": ["..."]}}"""

def _match_names_of(data):
    names = (data.get("profile") or {}).get("match_names")
    if names:
        return names
    stem = domain_stem(normalize_website(data.get("website") or "")) if data.get("website") else ""
    return [n for n in (data.get("brand", "").lower(), stem if len(stem) >= 3 else "") if n]

def other_brands_of(record, match_names):
    """The record's other companies: saved, or worked out from its brands list
    with the same rules (our names and joint entries are ours, not theirs)."""
    if record.get("other_brands") is not None:
        return record["other_brands"]
    return [b for b in record.get("brands") or [] if find_brand(match_names, [b])[0] is None]

def _group_by_lowercase(strings):
    groups = {}
    for s in strings:
        groups.setdefault(" ".join(s.lower().split()), []).append(s)
    # Name each group after its first-seen spelling.
    return {v[0]: v for v in groups.values()}

def group_company_names(strings, counts=None):
    """One call to the cheaper model: {group name: [variants]}, covering every
    string exactly once. Falls back to grouping by lowercase text.
    Returns (groups, info) where info says how it was grouped."""
    strings = list(dict.fromkeys(strings))
    if len(strings) < 2:
        return {s: [s] for s in strings}, {"method": "none needed"}
    try:
        r = with_rate_limit_retry(lambda: openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": GROUPING_PROMPT},
                      {"role": "user", "content": json.dumps(strings, ensure_ascii=False)}],
        ), "Name grouping")
        raw = json.loads(r.choices[0].message.content)["groups"]
        if not isinstance(raw, dict):
            raise ValueError("groups is not an object")
        known, seen, groups = set(strings), set(), {}
        for name, variants in raw.items():
            if not isinstance(name, str) or not isinstance(variants, list):
                continue
            # Keep only real input strings, each once (the model may invent or repeat).
            vs = [v for v in variants if isinstance(v, str) and v in known and v not in seen]
            if vs:
                seen.update(vs)
                name = " ".join(name.split()) or vs[0]
                groups.setdefault(name, []).extend(vs)
        for s in strings:  # anything the model left out stays on its own
            if s not in seen:
                groups.setdefault(s, []).append(s)
        return groups, {"method": "model", "model": OPENAI_MODEL}
    except Exception as e:
        return _group_by_lowercase(strings), {
            "method": "lowercase", "error": scrub_secrets(f"{type(e).__name__}: {e}")}

def reuse_grouping(saved, strings):
    """The grouping saved in an earlier analysis, applied to these strings, with
    no model call. Strings it doesn't cover are grouped by one small call
    (joining an existing group when the model gives it the same name), or kept
    as their own groups if that call fails. Returns (groups, info)."""
    old = {}
    for name, variants in saved["groups"].items():
        for v in variants:
            old.setdefault(v, name)
    present = set(strings)
    groups = {}
    for s in strings:
        if s in old:
            groups.setdefault(old[s], []).append(s)
    new = [s for s in strings if s not in old]
    info = {"method": "reused",
            "original_method": saved.get("original_method") or saved.get("method"),
            "model": saved.get("model"),
            "created_at": saved.get("created_at"),  # when the reused grouping was made
            "added": new}
    if new:
        new_groups, new_info = group_company_names(new)
        info["added_by"] = new_info["method"]
        by_lower = {n.lower(): n for n in groups}
        for name, vs in new_groups.items():
            groups.setdefault(by_lower.get(name.lower(), name), []).extend(vs)
    # Keep the saved names only for strings still present.
    groups = {n: [v for v in vs if v in present] for n, vs in groups.items()}
    return {n: vs for n, vs in groups.items() if vs}, info

def analyze_competitors(data, exclude=None, regroup=False):
    """Who else the AI platforms recommend, from the saved records only.
    exclude: company names to leave out (default EXCLUDED_COMPETITORS).
    regroup: ask the model for a fresh name grouping even if the data already
    has one (otherwise a saved grouping is reused without any model call).
    Returns the "analysis" block for the check's JSON."""
    if exclude is None:
        exclude = EXCLUDED_COMPETITORS
    match_names = _match_names_of(data)
    ok = [r for r in data.get("records", []) if r.get("error") is None]
    platforms = list(dict.fromkeys(
        list((data.get("models") or {}).keys()) + [r["platform"] for r in data.get("records", [])]))
    questions = list(dict.fromkeys(
        (data.get("questions") or []) + [r["question"] for r in data.get("records", [])]))
    total = len(ok)

    # 1. Other-company strings per answer, and how often each string appears.
    others_by_record = [other_brands_of(r, match_names) for r in ok]
    string_counts = Counter(s for others in others_by_record for s in dict.fromkeys(others))
    strings = sorted(string_counts, key=lambda s: -string_counts[s])
    saved = ((data.get("analysis") or {}).get("grouping") or {})
    if saved.get("groups") and not regroup:
        groups, grouping_info = reuse_grouping(saved, strings)
    else:
        groups, grouping_info = group_company_names(strings)
        grouping_info["created_at"] = datetime.now().isoformat(timespec="seconds")
    canonical = {v: name for name, vs in groups.items() for v in vs}

    def blank():
        return {"named": 0, "answers": total, "best_position": None,
                "per_platform": {p: {"named": 0, "answers": sum(1 for r in ok if r["platform"] == p)}
                                 for p in platforms},
                "per_question": {q: {"named": 0, "answers": sum(1 for r in ok if r["question"] == q)}
                                 for q in questions},
                "_cells": Counter()}  # (question, platform) -> answers named in

    def count(stats, r, pos):
        stats["named"] += 1
        stats["per_platform"][r["platform"]]["named"] += 1
        stats["per_question"][r["question"]]["named"] += 1
        stats["_cells"][(r["question"], r["platform"])] += 1
        if pos and (stats["best_position"] is None or pos < stats["best_position"]):
            stats["best_position"] = pos

    # 2. Count each company once per answer, with its best position in that answer.
    companies = {}
    for r, others in zip(ok, others_by_record):
        others = set(others)
        best = {}
        for i, b in enumerate(r.get("brands") or [], start=1):
            if b in others:
                c = canonical.get(b, b)
                best.setdefault(c, i)
        for b in others:  # in case a string isn't in the brands list
            best.setdefault(canonical.get(b, b), None)
        for c, pos in best.items():
            count(companies.setdefault(c, blank()), r, pos)

    us = blank()
    for r in ok:
        if r.get("position"):
            count(us, r, r["position"])

    def finish(name, st, is_us=False):
        best_q = max(questions, key=lambda q: st["per_question"][q]["named"], default=None)
        out = {"name": name, "is_us": is_us,
               "variants": [] if is_us else groups.get(name, [name]),
               "named": st["named"], "answers": total, "best_position": st["best_position"],
               "per_platform": st["per_platform"],
               "per_question": [{"question": q, **st["per_question"][q]} for q in questions],
               "strongest_question": ({"question": best_q, **st["per_question"][best_q]}
                                      if best_q and st["per_question"][best_q]["named"] else None)}
        return out

    # Companies left out on request: matched against each group's name and
    # every variant merged into it, ignoring case and spacing.
    wanted = {" ".join(str(n).lower().split()) for n in (exclude or []) if str(n).strip()}
    excluded = sorted(c for c in companies
                      if {" ".join(v.lower().split()) for v in [c] + groups.get(c, [])} & wanted)
    for c in excluded:
        del companies[c]
    matched_wanted = {" ".join(v.lower().split()) for c in excluded for v in [c] + groups.get(c, [])}
    not_found = sorted(n for n in (exclude or []) if " ".join(str(n).lower().split()) not in matched_wanted)

    ranked = sorted(companies.items(),
                    key=lambda kv: (-kv[1]["named"], kv[1]["best_position"] or 999, kv[0].lower()))
    company_list = [finish(n, st) for n, st in ranked]
    us_out = finish(data.get("brand", "Us"), us, is_us=True)

    # 3. Top competitor: named in the most answers.
    top = None
    if ranked:
        top_name, top_st = ranked[0]
        grid, gaps = [], []
        for q in questions:
            cells = {p: {"us": us["_cells"][(q, p)], "them": top_st["_cells"][(q, p)],
                         "answers": sum(1 for r in ok if r["question"] == q and r["platform"] == p)}
                     for p in platforms}
            us_q, them_q = us["per_question"][q]["named"], top_st["per_question"][q]["named"]
            grid.append({"question": q, "us": us_q, "them": them_q, "platforms": cells})
            gaps.append((them_q - us_q, q, us_q, them_q))
        margin, q, us_q, them_q = max(gaps, key=lambda g: g[0]) if gaps else (0, None, 0, 0)
        top = {
            "name": top_name,
            "variants": groups.get(top_name, [top_name]),
            "named": top_st["named"], "us_named": us["named"], "answers": total,
            "per_platform": {p: {"us": us["per_platform"][p]["named"],
                                 "them": top_st["per_platform"][p]["named"],
                                 "answers": us["per_platform"][p]["answers"]} for p in platforms},
            "grid": grid,
            "biggest_gap": ({"question": q, "us": us_q, "them": them_q, "margin": margin}
                            if margin > 0 else None),
        }

    return {
        "answers": total,
        "platforms": platforms,
        "questions": questions,
        "match_names": match_names,
        "us": us_out,
        "companies": company_list,          # every other company, most named first
        "top_competitor": top,
        "we_beat_everyone": bool(us["named"] and all(us["named"] > c["named"] for c in company_list)),
        "runs_per_question": (data.get("summary") or {}).get("runs_per_question")
                             or max((r.get("run", 1) for r in data.get("records", [])), default=1),
        "excluded": excluded,               # companies left out of the comparison
        "exclude_not_found": not_found,     # requested names that matched no company
        "grouping": {**grouping_info,
                     "groups": groups,      # group name -> the strings merged into it
                     "merged": {n: vs for n, vs in groups.items() if len(vs) > 1}},
        "created": datetime.now().isoformat(timespec="seconds"),
    }

def combine_exclusions(*sources):
    """sources: (label, names) pairs, e.g. ("saved in the check", [...]).
    Returns (names, where): the names without duplicates (case and spacing ignored,
    first spelling kept) and, per name, the labels it came from."""
    names, where, key_of = [], {}, {}
    for label, items in sources:
        for n in items or []:
            n = " ".join(str(n).split())
            if not n:
                continue
            k = n.lower()
            if k not in key_of:
                key_of[k] = n
                names.append(n)
                where[n] = []
            if label not in where[key_of[k]]:
                where[key_of[k]].append(label)
    return names, where

def reanalyze_file(path, exclude=None, regroup=False):
    """Rebuild the analysis of a saved check without asking any platform,
    and save it back into the same file. Reuses the saved name grouping
    unless regroup is True.
    Companies left out: the names saved in the check ("exclude", e.g. from the web
    app's box), plus EXCLUDED_COMPETITORS, plus `exclude` (e.g. --exclude). The saved
    "exclude" list itself is not changed. Returns the analysis, whose
    "exclude_sources" says where each name came from."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    saved = data.get("exclude") if isinstance(data.get("exclude"), list) else []
    names, where = combine_exclusions(("saved in the check", saved),
                                      ("EXCLUDED_COMPETITORS", EXCLUDED_COMPETITORS),
                                      ("--exclude", exclude))
    data["analysis"] = analyze_competitors(data, names, regroup)
    data["analysis"]["exclude_sources"] = where
    save_results(data, path)
    return data["analysis"]

def new_check_id(website):
    """Unique and sortable, e.g. 20261202-153012-example-3f9a1c."""
    stem = re.sub(r"[^a-z0-9-]", "", domain_stem(normalize_website(website))) or "site"
    return f"{datetime.now():%Y%m%d-%H%M%S}-{stem}-{uuid.uuid4().hex[:6]}"

def save_results(results, path=None):
    """Write results to path, by default results/<id>.json. Returns the path."""
    if path is None:
        os.makedirs(RESULTS_DIR, exist_ok=True)
        path = os.path.join(RESULTS_DIR, f"{results['id']}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    return path

def run_check(website, name=None, location=None, runs=RUNS_PER_QUESTION, platforms=None,
              workers=WORKERS, on_progress=None, *, openai_model=None,
              profile_only=False, prepared=None, check_id=None, deadline=DEADLINE,
              on_questions=None, on_answer=None, exclude=None, allow_fallback=True,
              require_confirmed_location=False, company=None):
    """Run a whole check and return the results dictionary (also saved to
    results/<id>.json, whose path is in results["file"]).

    website:      "example.com", "www.example.com" or a full https:// address.
    name, location: None = detect (one OpenAI web-search call, only if either is None).
                  location "" = leave it empty without detecting.
    runs:         runs per question.
    platforms:    keys from ALL_PLATFORMS, e.g. ["openai", "gemini"]; None = default_platforms().
    workers:      answer calls running at once.
    on_progress:  called as on_progress(stage, done, total, platform, question) at the start
                  of each stage and after every finished answer. Calls never overlap, even
                  though answers run in parallel.
    openai_model: model for the OpenAI answers (default OPENAI_ANSWER_MODEL).
    profile_only: stop after the questions: nothing is asked or saved.
    prepared:     a prepare_check() result to reuse.
    check_id:     the id to save under (default: a new one from new_check_id()).
    deadline:     seconds to wait for one answer; later ones are recorded as timed out.
    on_questions: called once before asking, as on_questions(questions, platform_labels, runs).
    on_answer:    called with each finished record (same lock as on_progress, called first).
    exclude:      companies to leave out of the competitor analysis (default EXCLUDED_COMPETITORS).
    allow_fallback: False = raise QuestionsUnavailable instead of using questions.txt.
    require_confirmed_location: True = raise LocationUnconfirmed for an unconfirmed detected location.
    company:      a detect_company() result to reuse (the site isn't read or detected again).
    """
    started = time.time()
    check_id = check_id or new_check_id(website or "")
    if runs < 1 or workers < 1 or deadline <= 0:
        raise ValueError("runs, workers and deadline must be 1 or more")
    keys = list(dict.fromkeys(p.strip().lower() for p in (platforms or default_platforms())))
    unknown = [k for k in keys if k not in ALL_PLATFORMS]
    if unknown or not keys:
        raise ValueError(f"unknown platform(s) {unknown}; choose from {', '.join(ALL_PLATFORMS)}")

    # "Can AI read your site?" runs in its own thread while the site is read
    # and the platforms are asked; it is collected before saving.
    crawl_box = {}
    def crawl():
        try:
            crawl_box["result"] = crawl_check(normalize_website(
                (prepared or {}).get("website") or website or ""))
        except Exception as e:
            crawl_box["result"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
        _notify(on_progress, STAGE_CRAWL, 1, 1)  # finished
    crawl_thread = threading.Thread(target=crawl, daemon=True, name="crawl-check")
    if not profile_only:
        # STAGE_CRAWL runs alongside the other stages: (0, 1) = started, (1, 1) = finished.
        _notify(on_progress, STAGE_CRAWL, 0, 1)
        crawl_thread.start()

    prep = prepared or prepare_check(website, name, location, company=company,
                                     on_progress=on_progress,
                                     allow_fallback=allow_fallback,
                                     require_confirmed_location=require_confirmed_location)
    questions = prep["questions"]

    answer_model = openai_model or OPENAI_ANSWER_MODEL
    platform_models = {"OpenAI": answer_model, "Gemini": GEMINI_MODEL, "Anthropic": ANTHROPIC_MODEL}
    chosen = []
    for k in keys:
        label, ask = ALL_PLATFORMS[k]
        chosen.append((label, partial(ask_openai, model=answer_model) if k == "openai" else ask))

    results = {
        "id": check_id,
        "brand": prep["brand"],
        "website": prep["website"],
        "questions_source": prep["questions_source"],
        # detected name/location/countries/sources, the confirmed brand and location,
        # match_names, and (if generated) summary, category, questions, pages_read
        "profile": prep["profile"],
        "questions": questions,
        "warnings": prep["warnings"],
        "date": datetime.now().isoformat(timespec="seconds"),
        "models": {label: platform_models.get(label) for label, _ in chosen},  # answer model per platform
        "helper_model": OPENAI_MODEL,  # brand extraction, profile detection, question generation
        # Company names asked to be left out of the comparison (what matched is in analysis.excluded).
        "exclude": list(EXCLUDED_COMPETITORS if exclude is None else exclude),
        "records": [],
        "summary": None,
    }
    if profile_only:
        return results

    # One record per question, platform and run, in that order.
    tasks = [(q, label, ask, run)
             for q in questions
             for label, ask in chosen
             for run in range(1, runs + 1)]
    if on_questions:
        on_questions(list(questions), [label for label, _ in chosen], runs)
    _notify(on_progress, STAGE_ASKING, 0, len(tasks))
    if any(label == "Anthropic" for label, _ in chosen):
        anthropic_client()  # create it once here, not from several threads at the same time

    lock, done = threading.Lock(), [0]
    match_names = prep["profile"]["match_names"]

    def work(task):
        q, label, ask, run = task
        record = _answer_one(q, label, ask, run, match_names, deadline)
        with lock:  # one on_progress / on_answer call at a time
            done[0] += 1
            if on_answer:
                on_answer(record)
            _notify(on_progress, STAGE_ANSWER, done[0], len(tasks), label, q)
        return record

    with ThreadPoolExecutor(max_workers=workers) as pool:
        # map() returns results in the order of tasks, whatever order they finish in.
        records = list(pool.map(work, tasks))

    results["records"] = records
    results["summary"] = summarize(records, questions, [label for label, _ in chosen], runs,
                                   workers, deadline)
    crawl_thread.join(timeout=CRAWL_MAX_SECONDS + CRAWL_TIMEOUT + 15)
    results["crawl"] = crawl_box.get("result") or {"error": "the site check didn't finish in time"}

    _notify(on_progress, STAGE_ANALYZING, len(tasks), len(tasks))
    try:
        results["analysis"] = analyze_competitors(results, exclude)
    except Exception as e:  # the check itself is still good without it
        results["analysis"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
        log.warning(f"*** Competitor analysis failed: {results['analysis']['error']}")
    try:
        results["sources_analysis"] = analyze_sources(results)
    except Exception as e:  # the check itself is still good without it
        results["sources_analysis"] = {"available": False,
                                       "error": scrub_secrets(f"{type(e).__name__}: {e}")}
        log.warning(f"*** Sources analysis failed: {results['sources_analysis']['error']}")

    _notify(on_progress, STAGE_STORY, len(tasks), len(tasks))
    try:
        results["story"] = analyze_story(results)
    except Exception as e:  # the check itself is still good without it
        results["story"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
        log.warning(f"*** Story comparison failed: {results['story']['error']}")
    try:  # last: it reads the analysis, the sources and the story
        results["fixes"] = analyze_fixes(results)
    except Exception as e:  # the check itself is still good without it
        results["fixes"] = []
        log.warning(f"*** Fixes failed: {scrub_secrets(f'{type(e).__name__}: {e}')}")
    results["seconds"] = round(time.time() - started, 1)
    _notify(on_progress, STAGE_SAVING, len(tasks), len(tasks))
    results["file"] = save_results(results)
    return results

# ---------- Command line ----------

def parse_args():
    import argparse
    ap = argparse.ArgumentParser(description="Check whether AI assistants name a brand.")
    ap.add_argument("--profile-only", action="store_true",
                    help="build and print the profile and questions, then stop "
                         "before asking any AI platform")
    ap.add_argument("--openai-model", metavar="NAME",
                    help=f"model for the OpenAI answers this run (default {OPENAI_ANSWER_MODEL})")
    ap.add_argument("--runs", type=int, metavar="N",
                    help=f"runs per question this run (default {RUNS_PER_QUESTION})")
    ap.add_argument("--workers", type=int, metavar="N",
                    help=f"answer calls running at once (default {WORKERS})")
    ap.add_argument("--reanalyze", metavar="FILE",
                    help="rebuild the competitor analysis of a saved check, e.g. "
                         "results/<id>.json, without asking any platform, and save it into that file")
    ap.add_argument("--regroup", action="store_true",
                    help="with --reanalyze: ask the model for a fresh competitor name grouping "
                         "instead of reusing the one saved in the check")
    ap.add_argument("--exclude", metavar="NAME", action="append", default=[],
                    help="leave a company out of the competitor analysis; repeat for several "
                         "(adds to EXCLUDED_COMPETITORS; works with --reanalyze too)")
    ap.add_argument("--restory", metavar="FILE",
                    help="run only the \"Your story\" comparison for a saved check, "
                         f"e.g. results/<id>.json, and save it into that file (one {STORY_MODEL} call)")
    ap.add_argument("--recrawl", metavar="FILE",
                    help="run only the \"Can AI read your site?\" check for a saved check, "
                         "e.g. results/<id>.json, and save it into that file (no AI calls)")
    ap.add_argument("--resources", metavar="FILE",
                    help="rebuild \"Sites AI relied on\" for a saved check, e.g. results/<id>.json, "
                         "from its saved sources, and save it into that file (no AI calls)")
    ap.add_argument("--refixes", metavar="FILE",
                    help="rebuild \"Your fixes\" for a saved check, e.g. results/<id>.json, "
                         "from its saved data, and save them into that file (no AI calls)")
    ap.add_argument("--deadline", type=int, metavar="N",
                    help=f"seconds to wait for one answer before recording it as "
                         f"\"Didn't answer\" (default {DEADLINE})")
    ap.add_argument("--platforms", metavar="LIST",
                    help="comma-separated platforms to run, e.g. openai or openai,anthropic "
                         "(default: OpenAI plus whatever USE_GEMINI / USE_ANTHROPIC turn on)")
    args = ap.parse_args()
    if args.runs is not None and args.runs < 1:
        ap.error("--runs must be 1 or more")
    if args.workers is not None and args.workers < 1:
        ap.error("--workers must be 1 or more")
    if args.deadline is not None and args.deadline < 1:
        ap.error("--deadline must be 1 or more")
    if args.platforms:
        names = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
        unknown = [p for p in names if p not in ALL_PLATFORMS]
        if unknown or not names:
            ap.error(f"unknown platform(s) {unknown}; choose from {', '.join(ALL_PLATFORMS)}")
        args.platforms = list(dict.fromkeys(names))  # keep order, drop repeats
    return args

def print_analysis(a, top_n=10):
    """The competitor analysis as plain text."""
    if a.get("error"):
        print(f"Competitor analysis failed: {a['error']}")
        return
    g = a["grouping"]
    print(f"\n=== WHO AI RECOMMENDS (top {top_n}, out of {a['answers']} answers) ===")
    if g["method"] == "reused":
        print(f"Names grouped by: the saved grouping from {g.get('created_at') or 'an earlier analysis'}"
              f" (no model call)" + (f"; {len(g['added'])} new name(s) added by {g.get('added_by')}"
                                     if g.get("added") else ""))
    else:
        print(f"Names grouped by: {g['method']}" + (f" ({g['model']})" if g.get("model") else "")
              + (f" - fell back because: {g['error']}" if g.get("error") else ""))
    ranking = sorted(a["companies"] + [a["us"]],
                     key=lambda c: (-c["named"], c["best_position"] or 999, not c["is_us"]))
    shown = ranking[:top_n]
    if a["us"] not in shown:
        shown.append(a["us"])
    for c in shown:
        rank = ranking.index(c) + 1
        print(f"{rank:>3}. {c['name']}{'  <- you' if c['is_us'] else ''}: named in {c['named']} of "
              f"{c['answers']} answers" + (f", best #{c['best_position']}" if c["best_position"] else ""))
        if len(c["variants"]) > 1:
            print(f"       merged: {' | '.join(c['variants'])}")
    if a.get("excluded"):
        print(f"Excluded from the comparison: {', '.join(a['excluded'])}")
    if a.get("exclude_not_found"):
        print(f"(No company matched: {', '.join(a['exclude_not_found'])})")
    t = a["top_competitor"]
    print("\n=== VS TOP COMPETITOR ===")
    if not t:
        print("No other company was named.")
        return
    print(f"Top competitor: {t['name']} - named in {t['named']} of {t['answers']} answers "
          f"(you: {t['us_named']})")
    print("Per platform: " + ", ".join(f"{p} you {v['us']} / them {v['them']}"
                                       for p, v in t["per_platform"].items()))
    if a["we_beat_everyone"]:
        print("You were named in more answers than any other company.")
    if t["biggest_gap"]:
        b = t["biggest_gap"]
        print(f"They beat you most on: {b['question']} (them {b['them']}, you {b['us']})")
    else:
        print(f"{t['name']} doesn't beat you on any question.")

def print_fixes(fixes):
    print("\n=== YOUR FIXES ===")
    if not fixes:
        print("(No fixes: this check doesn't have the data they need.)")
        return
    for i, f in enumerate(fixes, 1):
        print(f"{i}. [{f['type']}] {f['title']}")
        print(f"   {f['sentence']}")
        p = f["proof"]
        if f["type"] == "wrong":
            for a in p.get("ai") or []:
                print(f"   AI ({a['platform']}, \"{a['question']}\"): \"{(a.get('quote') or '')[:160]}\"")
            print(f"   Your site: \"{p.get('site_quote')}\" on {p.get('page')}"
                  + ("" if p.get("site_quote_verified", True) else " (exact words not found on the page)"))
        elif f["type"] in ("question", "site"):
            named = p.get("named_instead") or p.get("companies_named") or []
            print(("   Named instead: " if f["type"] == "question" else "   Those answers named: ") +(", ".join(f"{c['name']} ({c['answers']})" for c in named) or "(none)"))
        elif f["type"] == "gap":
            print("   " + ", ".join(f"{k}: them {v['them']} / you {v['us']} of {v['answers']}"
                                    for k, v in p["per_platform"].items()))
        elif f["type"] == "missing":
            print(f"   On your site: {p.get('page')}")
        print(f"   How: {f['how']}")

def print_sources(s, top_n=10):
    print("\n=== SITES AI RELIED ON ===")
    if s.get("error"):
        print(f"(Couldn't build it: {s['error']})")
        return
    if not s.get("available"):
        print(s.get("message") or "Run a new check to see the sites AI relied on.")
        return
    n = s["answers"]
    print(f"{s['answers_with_sources']} of {n} answers cited at least one source.")
    for i, d in enumerate(s["top_domains"][:top_n], 1):
        plats = ", ".join(f"{p} {c}" for p, c in d["platforms"].items())
        print(f"{i:>3}. {d['domain']}{'  <- you' if d['is_us'] else ''}: "
              f"cited in {d['answers']} of {n} answers ({plats})")
    c = s["competitor_not_us"]
    print(f"\nCited when a competitor was named but you weren't ({c['answers']} answers):")
    for d in c["top_domains"][:5]:
        print(f"     {d['domain']}: {d['answers']} answers")
    if not c["top_domains"]:
        print("     (none)")
    u = s["us"]
    print(f"\n=== DID AI LINK TO YOUR WEBSITE ({s['our_domain']})? ===")
    if u["answers"]:
        print(f"{u['answers']} of {n} answers linked to you "
              f"({', '.join(f'{p} {c}' for p, c in u['platforms'].items())})")
        for p in u["pages"]:
            print(f"     {p['url'] or '(a page; the platform gave only a redirect)'}: "
                  f"{p['answers']} answers")
    else:
        print("No answer linked to your website.")
    print("\nAnswers with no sources:")
    for p, v in s["no_sources"].items():
        print(f"     {p}: {v['no_sources']} of {v['answers']}")
    if s.get("answers_with_redirect_sources"):
        print(f"({s['answers_with_redirect_sources']} answers gave only redirect addresses; "
              "their domains come from the titles.)")
    print(s["note"])

def print_crawl(c):
    if c.get("error"):
        print(f"Site check failed: {c['error']}")
        return
    marks = {"ok": "OK     ", "warning": "WARNING", "problem": "PROBLEM"}
    print(f"\n=== CAN AI READ YOUR SITE? ({c['url']}, {c['requests']} requests) ===")
    print(f"Verdict: {c['verdict']}")
    for x in c["checks"]:
        print(f"  [{marks[x['status']]}] {x['title']}: {x['meaning']}")
        print(f"            evidence: {x['evidence']}")

def print_story(st):
    if st.get("error"):
        print(f"Story comparison failed: {st['error']}")
        return
    print(f"\n=== YOUR STORY ({st['answers_named']} answers named you, "
          f"{len(st['snippets'])} snippets, {st['model']}) ===")
    if st["status"] == "not_enough":
        print("AI named you in too few answers to compare your story.")
        return
    print(f"Your website says: {st['website_says']}")
    print(f"AI says:           {st['ai_says']}")
    print(f"Rating:            {st['rating']} of the story told")
    print(f"Compared on:       {st.get('created')} with {st.get('model')}")
    mi = st.get("model_input") or {}
    if mi:
        print(f"Sent to the model: {mi.get('website_chars', 0):,} characters of website text, "
              f"{mi.get('total_chars', 0):,} in total; {mi.get('input_tokens')} input + "
              f"{mi.get('output_tokens')} output tokens, about ${mi.get('estimated_cost_usd')}")
    pages = st.get("pages") or []
    print(f"We read {len(pages)} page{'' if len(pages) == 1 else 's'}:")
    for u in pages:
        print(f"  {u}")
    print("Claims may be on pages we did not read.")
    for key, title in (("gets_right", "GETS RIGHT"), ("leaves_out", "LEAVES OUT"),
                       ("differs_from_site", "DIFFERS FROM YOUR SITE"),
                       ("not_found_on_pages", "AI SAYS, NOT FOUND ON THE PAGES WE READ")):
        items = st.get(key) or []
        print(f"\n{title} ({len(items)})")
        for it in items:
            print(f"  - {it['text']}")
            if key == "differs_from_site":
                platforms = ", ".join(dict.fromkeys(ev["platform"] for ev in it.get("evidence", [])))
                print(f"      {it.get('topic') or 'detail'}: AI ({platforms}) says \"{it.get('ai_says')}\"")
                print(f"      your site says \"{it.get('site_quote')}\" on {it.get('page')}"
                      + ("" if it.get("site_quote_verified") else "  [exact words NOT found on the page]"))
                print("      The site may describe a different offer, so check whether these are the same thing.")
                continue
            if key == "leaves_out":
                print(f"      page: {it['page']}")
            kc = it.get("keyword_check")
            if kc is not None:
                print(f"      key words searched: {', '.join(kc['keywords']) or '(none given)'}")
                if kc["mentions"]:
                    for m in kc["mentions"]:
                        pair = (f" (\"{m['keywords'][0]}\" and \"{m['keywords'][1]}\" close together)"
                                if len(m.get("keywords") or []) > 1 else "")
                        print(f"      Mentioned on {m['page']}{pair}: {m['context']} please check")
                else:
                    print("      Not found on the pages we read")
            for ev in it.get("evidence", []):
                print(f"      [S{ev['n']}] {ev['platform']} | {ev['question'][:60]}")
                print(f"           \"{ev['quote'][:200]}\"")
    if st.get("dropped_items"):
        print(f"\n({st['dropped_items']} item(s) dropped for having no valid snippet or page number)")

def main():
    args = parse_args()
    if args.restory:
        path = args.restory
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Comparing how the website and the AIs describe the company, for {path}...")
        print_story(restory_file(path))
        print(f"\nSaved the story into {path}")
        return
    if args.refixes:
        path = args.refixes
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Rebuilding your fixes for {path} (no AI calls)...")
        print_fixes(refixes_file(path))
        print(f"\nSaved the fixes into {path}")
        return
    if args.resources:
        path = args.resources
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Rebuilding the sites AI relied on for {path} (no AI calls)...")
        print_sources(resources_file(path))
        print(f"\nSaved the analysis into {path}")
        return
    if args.recrawl:
        path = args.recrawl
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Checking the website of {path} the way AI crawlers see it (no AI calls)...")
        print_crawl(recrawl_file(path))
        print(f"\nSaved the site check into {path}")
        return
    if args.reanalyze:
        path = args.reanalyze
        if not os.path.isfile(path):
            raise SystemExit(f"No such file: {path}")
        print(f"Rebuilding the competitor analysis for {path} (no platform is asked)...")
        analysis = reanalyze_file(path, args.exclude, args.regroup)
        where = analysis.get("exclude_sources") or {}
        print("Companies to leave out:" if where else "Companies to leave out: (none)")
        for n, labels in where.items():
            print(f"  {n}  (from: {', '.join(labels)})")
        print_analysis(analysis)
        print(f"\nSaved the analysis into {path}")
        return
    runs = args.runs or RUNS_PER_QUESTION
    workers = args.workers or WORKERS
    deadline = args.deadline or DEADLINE
    platforms = args.platforms or default_platforms()
    answer_model = args.openai_model or OPENAI_ANSWER_MODEL
    started = time.time()
    # Retry notes and skipped pages from the check, shown as plain lines.
    # Only this tool's own logger, so the SDKs' HTTP request logs stay hidden.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False

    def ask(prompt):
        # Drop the invisible byte-order mark (U+FEFF) that PowerShell adds to piped text
        try:
            text = input(prompt)
        except EOFError:
            text = ""
        return " ".join(text.lstrip(chr(0xFEFF)).split())

    def show_progress(stage, done, total, platform, question):
        if stage == STAGE_READING:
            print(f"\nReading {website}...")
        elif stage == STAGE_DETECTING:
            print("Detecting the company's name and location (OpenAI web search)...")
        elif stage == STAGE_QUESTIONS:
            print("\nGenerating questions...")
        elif stage == STAGE_ASKING:
            print(f"\nAsking {total} answers...")
        elif stage == STAGE_ANSWER:
            print(f"  [{done}/{total}] {platform}: {question[:70]}", flush=True)
        elif stage == STAGE_CRAWL:
            print("  (Checking your site the way AI crawlers see it: "
                  + ("done)" if done else "started)"))
        elif stage == STAGE_ANALYZING:
            print("\nComparing competitors...")
        elif stage == STAGE_STORY:
            print("Comparing your story...")
        elif stage == STAGE_SAVING:
            print("Saving...")

    # The website is the only required input; keep just the host name.
    website = normalize_website(ask("Brand website (e.g. example.com): "))
    if not website or "." not in website:
        raise SystemExit("No valid website given.")
    stem = domain_stem(website)

    # Read the site and detect the name and location, then let the user confirm them.
    company = detect_company(website, show_progress)
    for w in company["warnings"]:
        print(f"*** {w}")
    detected = company["detected"]
    print("\n=== DETECTED ===")
    print(f"Name:             {detected['name'] or '(not found)'}")
    chk = detected.get("location_check") or {}
    print(f"Based in:         {detected['location'] or '(not found)'}")
    for l in detected.get("locations") or []:
        print(f"  found: {l['location']} ({l['kind']}, "
              f"{'confirmed' if l['check']['confirmed'] else 'not confirmed'}) "
              f"from {l.get('source') or '(no page given)'}")
    if detected["location"]:
        print(f"Location source:  {detected.get('location_source') or '(none given)'}")
        print("Confirmed:        " + (
            f"yes, \"{chk.get('city')}\" is on {chk.get('page')}" if chk.get("how") == "site_text"
            else f"yes, the source is on the company's own site" if chk.get("how") == "own_domain"
            else "NO"))
    print(f"Countries served: {', '.join(detected['countries_served']) or '(not found)'}")
    print("Sources:")
    for s in detected["sources"] or ["(none)"]:
        print(f"  {s}")

    # Enter accepts what was detected; anything typed replaces it.
    default_name = detected["name"] or stem.capitalize()
    brand = ask(f"\nBrand name [{default_name}] (Enter to accept, or type another): ") or default_name
    if detected["location"] and chk.get("confirmed"):
        location = ask(f"Location [{detected['location']}] (Enter to accept, or type another): ") \
                   or detected["location"]
    elif detected["location"]:
        # Never accepted with just Enter: it has to be typed.
        print("\n" + "!" * 70)
        print(f"WARNING: the detected location \"{detected['location']}\" couldn't be confirmed.")
        print("Its city isn't in the website text we read, and the cited page isn't on the")
        print("company's own site. Please type the location yourself.")
        print("!" * 70)
        location = ""
        for _ in range(3):
            location = ask("Location (city, country), or type none to leave it empty: ")
            if location:
                break
            print("Please type the location; Enter alone doesn't accept the detected one.")
        if not location:
            raise SystemExit("No location typed. Run again and type the city and country.")
        if location.lower() == "none":
            location = ""
    else:
        print("The location couldn't be found.")
        location = ask("Location (city, country), or Enter to leave it empty: ")  # "" = empty

    prep = prepare_check(website, brand, location, company=company, on_progress=show_progress)
    print(f"Counting the brand as named when an answer lists: "
          f"{' or '.join(prep['profile']['match_names'])}")
    for w in prep["warnings"][len(company["warnings"]):]:
        print(f"\n*** {w}")

    profile = prep["profile"]
    if prep["questions_source"] == "generated":
        print("\n=== PROFILE ===")
        print(f"Name:     {profile['brand']}")
        print(f"Summary:  {profile['summary']}")
        print(f"Location: {profile['location'] or '(empty)'}"
              + (f"  ({profile['location_source']})" if profile["location_source"] else ""))
        print(f"Serves:   {', '.join(profile['countries_served']) or '(unknown)'}")
        print(f"Category: {profile['category']}")
        print("Pages read:")
        for u in profile["pages_read"]:
            print(f"  {u}")

    if prep["questions_source"] != "generated":
        print("\n" + "!" * 70)
        print("WARNING: questions couldn't be generated from this website, so the general")
        print("questions in questions.txt are used instead. They are not about this")
        print("company's own services, so the results say less about it.")
        print("!" * 70)
    print(f"\n=== QUESTIONS ({prep['questions_source']}) ===")
    for i, q in enumerate(prep["questions"], 1):
        print(f"{i}. {q}")

    if args.profile_only:
        print("\n--profile-only: stopping before the check. No AI platform was asked.")
        return

    labels = [ALL_PLATFORMS[k][0] for k in platforms]
    models = {"OpenAI": answer_model, "Gemini": GEMINI_MODEL, "Anthropic": ANTHROPIC_MODEL}
    print(f"\nPlatforms: {', '.join(f'{n} ({models[n]})' for n in labels)}"
          f" | {runs} run{'' if runs == 1 else 's'} per question"
          f" | {workers} call{'' if workers == 1 else 's'} at once | {deadline}s per answer")

    results = run_check(website, brand, location, runs=runs, platforms=platforms,
                        workers=workers, on_progress=show_progress,
                        openai_model=args.openai_model, prepared=prep, deadline=deadline,
                        exclude=EXCLUDED_COMPETITORS + args.exclude)
    records, summary = results["records"], results["summary"]

    # Results grouped by question and platform (records are in that order).
    for q in results["questions"]:
        print(f"\nQUESTION: {q}")
        for n in labels:
            marks = [("timed out" if r.get("timed_out") else "error" if r["error"]
                      else f"#{r['position']}" if r["position"] else "-")
                     for r in records if r["question"] == q and r["platform"] == n]
            print(f"  {n}: runs [{', '.join(marks)}]")

    def runs_text(t):
        s = f"{t['named']} of {t['answers']}"
        if t.get("timed_out"):
            s += f" ({t['timed_out']} didn't answer in time)"
        return s + (f" ({t['failed']} failed)" if t["failed"] else "")

    total = summary["answers_succeeded"]
    print(f"\n=== SUMMARY for {results['brand']} ({runs} run{'' if runs == 1 else 's'} per question) ===")
    print(f"Answers that succeeded: {total}"
          + (f" ({summary['answers_failed']} failed)" if summary["answers_failed"] else ""))
    if summary["answers_timed_out"]:
        print(f"Didn't answer within {deadline}s: {summary['answers_timed_out']}")
    print(f"Named in {summary['answers_named']} of {total} answers ({summary['percent_named']}%)")
    print(f"Named first: {summary['named_first']} time(s)")
    print("Matched as: " + (", ".join(f"{s} x{n}" for s, n in summary["matched_as"].items())
                            or "(no matches)"))
    if summary["joint_entries"]:
        print("Joint entries (counted for us, not for the other company) - please review:")
        for j in summary["joint_entries"]:
            print(f"  \"{j['brand']}\" with {', '.join(j['with'])} | {j['platform']} run {j['run']}"
                  f" #{j['position']} | {j['question'][:60]}")
    print("Per platform: " + ", ".join(
        f"{n} {p['named']}/{p['answers']} runs" for n, p in summary["per_platform"].items()))
    print("Per question:")
    for pq in summary["per_question"]:
        print(f"  {runs_text(pq)} - {pq['question']}")
        print("      " + ", ".join(f"{n} {runs_text(t)}" for n, t in pq["per_platform"].items()))

    print(f"\n=== TIMING per platform ({workers} calls at once, so totals overlap) ===")
    for n, t in summary["timing"].items():
        if not t["answers"]:
            continue
        line = (f"{n:<10} total {t['total_seconds']:6.1f}s | average {t['average_seconds']:5.1f}s"
                f" | slowest {t['slowest_seconds']:5.1f}s (run {t['slowest_run']}: "
                f"{t['slowest_question'][:50]})")
        if n == "Gemini":
            line += f" | Gemini retries {t['gemini_retries']}"
        if t["rate_limit_retries"]:
            line += f" | 429 retries {t['rate_limit_retries']}"
        if t["timed_out"]:
            line += f" | timed out {t['timed_out']}"
        print(line)

    print_analysis(results.get("analysis") or {"error": "missing"}, top_n=5)
    print_sources(results.get("sources_analysis") or {"error": "missing"})
    print_crawl(results.get("crawl") or {"error": "missing"})
    print_story(results.get("story") or {"error": "missing"})
    print_fixes(results.get("fixes") or [])

    # The latest check is also written to results.json, as before.
    latest = save_results(results, os.path.join(HERE, "results.json"))
    print(f"\nSaved {len(records)} records to {results['file']}")
    print(f"Latest check also written to {latest}")
    mins, secs = divmod(round(time.time() - started), 60)
    print(f"Took {mins}m {secs}s")

if __name__ == "__main__":
    main()
