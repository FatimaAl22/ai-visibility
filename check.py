import os, re, sys, json, time
import urllib.request
from urllib.parse import urljoin, urlparse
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

OPENAI_MODEL = "gpt-4o-mini"          # brand extraction and question generation (cheap)
OPENAI_ANSWER_MODEL = "gpt-4o-mini"   # the OpenAI answers being checked; --openai-model overrides
GEMINI_MODEL = "gemini-3.8-flash"
ANTHROPIC_MODEL = "claude-haiku-5-5"
USE_GEMINI = True      # set to False to leave Gemini out
USE_ANTHROPIC = True   # set to False to leave Anthropic out
RUNS_PER_QUESTION = 3  # AI answers vary, so ask each question this many times per platform
GENERATE_QUESTIONS = True  # build questions from the brand's website; False = use questions.txt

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
GEMINI_RETRIES = 3        # extra tries after a 503 or a timeout
GEMINI_RETRY_WAIT = 10    # seconds between tries

# The Anthropic client is created on first use, so a missing key doesn't stop
# runs without Anthropic. 60 s timeout, no automatic SDK retries.
_anthropic_client = None

def anthropic_client():
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.Anthropic(
            api_key=os.getenv("ANTHROPIC_API_KEY"), timeout=60.0, max_retries=0)
    return _anthropic_client

def ask_openai(question):
    r = openai_client.responses.create(
        model=OPENAI_ANSWER_MODEL,
        tools=[{"type": "web_search"}],  # current tool type ("web_search_preview" is legacy)
        input=question,
    )
    return r.output_text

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
                config=types.GenerateContentConfig(tools=[GEMINI_SEARCH_TOOL]),
            )
            return r.text, {"searches": gemini_search_info(r)}
        except Exception as e:
            if attempt == GEMINI_RETRIES or not _gemini_should_retry(e):
                raise  # reported by the question loop, which moves on
            print(f"    Gemini: {type(e).__name__}, retrying in {GEMINI_RETRY_WAIT}s "
                  f"(try {attempt + 2} of {1 + GEMINI_RETRIES})")
            time.sleep(GEMINI_RETRY_WAIT)

# Anthropic's server-side web search tool (runs on Anthropic's servers; billed
# per search). web_search_20250305 is the version the docs list as compatible
# with every model that supports web search.
ANTHROPIC_WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}

def ask_anthropic(question):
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
    return "".join(b.text for b in blocks[last_search + 1:] if b.type == "text")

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

def position_of(brand, brands):
    for i, b in enumerate(brands, start=1):
        if brand.lower() in b.lower():
            return i
    return None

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
            print(f"  (skipped {url}: {type(e).__name__})")
    combined = "\n\n".join(chunks)[:SITE_MAX_CHARS]
    if len(combined.strip()) < 200:
        raise RuntimeError("the site has almost no readable text (it may need JavaScript to load)")
    return combined, read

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

def generate_profile(website, brand, location=None, attempts=2):
    """Returns the profile dict. Raises with a reason if anything is off.
    location: the user's own "City, Country"; None = take it from the site.
    If the questions break a rule, the model is asked once more with the
    problems listed, before giving up."""
    text, pages = fetch_site_text(website)
    messages = [{"role": "system", "content": PROFILE_PROMPT}]
    if location:
        messages.append({"role": "system", "content":
            f'The company\'s location is "{location}". Use exactly this as "location" '
            "and name this place in every question."})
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
        loc = location or (p.get("location") or None)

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
        print(f"  ({len(problems)} question(s) broke the rules; asking the model again)")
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
        "location_source": "user" if location else ("website" if loc else None),
        "category": p.get("category"),
        "questions": qs,
        "pages_read": pages,
    }

ALL_PLATFORMS = {"openai": ("OpenAI", ask_openai),
                 "gemini": ("Gemini", ask_gemini),
                 "anthropic": ("Anthropic", ask_anthropic)}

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
    ap.add_argument("--platforms", metavar="LIST",
                    help="comma-separated platforms to run, e.g. openai or openai,anthropic "
                         "(default: OpenAI plus whatever USE_GEMINI / USE_ANTHROPIC turn on)")
    args = ap.parse_args()
    if args.runs is not None and args.runs < 1:
        ap.error("--runs must be 1 or more")
    if args.platforms:
        names = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
        unknown = [p for p in names if p not in ALL_PLATFORMS]
        if unknown or not names:
            ap.error(f"unknown platform(s) {unknown}; choose from {', '.join(ALL_PLATFORMS)}")
        args.platforms = list(dict.fromkeys(names))  # keep order, drop repeats
    return args

if __name__ == "__main__":
    args = parse_args()
    PROFILE_ONLY = args.profile_only
    if args.openai_model:
        OPENAI_ANSWER_MODEL = args.openai_model
    if args.runs:
        RUNS_PER_QUESTION = args.runs
    started = time.time()

    # Drop the invisible byte-order mark (U+FEFF) that PowerShell adds to piped text
    brand = input("Brand name: ").strip().lstrip(chr(0xFEFF)).strip()
    if not brand:
        raise SystemExit("No brand name given.")

    # Website is optional; keep just the domain (e.g. "https://www.zaka.ai/about" -> "www.zaka.ai").
    website = input("Brand website (e.g. zaka.ai, optional): ").strip().lstrip(chr(0xFEFF)).strip()
    website = website.split("://", 1)[-1].split("/", 1)[0].lower()

    # Location is optional; blank = take it from the website.
    location = input("Location (city, country), or press Enter to detect it: ").strip().lstrip(chr(0xFEFF)).strip()
    location = " ".join(location.split()) or None

    # Questions: generated from the website, or questions.txt as the fallback.
    profile, questions_source = None, "questions.txt"
    if not GENERATE_QUESTIONS:
        print("\nGENERATE_QUESTIONS is False: using questions.txt.")
    elif not website:
        print("\nNo website given: can't generate questions, using questions.txt.")
    else:
        print(f"\nReading {website} to generate questions...")
        try:
            profile = generate_profile(website, brand, location)
            questions_source = "generated"
        except Exception as e:
            print(f"\n*** Couldn't generate questions: {e}")
            print("*** Falling back to questions.txt.")

    if profile:
        questions = profile["questions"]
        print("\n=== PROFILE ===")
        print(f"Name:     {profile['name']}")
        print(f"Summary:  {profile['summary']}")
        print(f"Location: {profile['location'] or '(unclear)'}"
              + (f"  (from {profile['location_source']})" if profile["location_source"] else ""))
        print(f"Category: {profile['category']}")
        print("Pages read:")
        for u in profile["pages_read"]:
            print(f"  {u}")
    else:
        # One question per line; blank lines are skipped.
        questions_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "questions.txt")
        with open(questions_file, encoding="utf-8") as f:
            questions = [line.strip() for line in f if line.strip()]

    print(f"\n=== QUESTIONS ({questions_source}) ===")
    for i, q in enumerate(questions, 1):
        print(f"{i}. {q}")

    if PROFILE_ONLY:
        print("\n--profile-only: stopping before the check. No AI platform was asked.")
        raise SystemExit(0)

    if args.platforms:
        platforms = [ALL_PLATFORMS[p] for p in args.platforms]
    else:
        platforms = [ALL_PLATFORMS["openai"]]
        if USE_GEMINI:
            platforms.append(ALL_PLATFORMS["gemini"])
        if USE_ANTHROPIC:
            platforms.append(ALL_PLATFORMS["anthropic"])
    platform_models = {"OpenAI": OPENAI_ANSWER_MODEL, "Gemini": GEMINI_MODEL,
                       "Anthropic": ANTHROPIC_MODEL}
    models = {name: platform_models[name] for name, _ in platforms}
    print(f"\nPlatforms: {', '.join(f'{n} ({m})' for n, m in models.items())}"
          f" | {RUNS_PER_QUESTION} run{'' if RUNS_PER_QUESTION == 1 else 's'} per question")

    # 1. One record per question, platform and run.
    records = []
    for question in questions:
        print(f"\nQUESTION: {question}")
        for name, ask in platforms:
            results = []
            for run in range(1, RUNS_PER_QUESTION + 1):
                record = {
                    "question": question,
                    "platform": name,
                    "run": run,
                    "answer": None,
                    "brands": [],
                    "position": None,
                    "error": None,
                }
                try:
                    reply = ask(question)
                    # A platform may return (text, extra fields), e.g. Gemini's "searches".
                    if isinstance(reply, tuple):
                        reply, extra = reply
                        record.update(extra)
                    record["answer"] = reply
                    record["brands"] = extract_brands(record["answer"])
                    record["position"] = position_of(brand, record["brands"])
                    pos = record["position"]
                    results.append(f"#{pos}" if pos else "-")
                except Exception as e:
                    record["error"] = f"{type(e).__name__}: {e}"
                    results.append("error")
                records.append(record)
            print(f"  {name}: runs [{', '.join(results)}]")

    # 2. Summary. Runs with an error don't count.
    def tally(rs):
        ok = [r for r in rs if r["error"] is None]
        hits = [r for r in ok if r["position"] is not None]
        return {"named": len(hits), "answers": len(ok), "failed": len(rs) - len(ok),
                "best_position": min((r["position"] for r in hits), default=None)}

    succeeded = [r for r in records if r["error"] is None]
    named = [r for r in succeeded if r["position"] is not None]
    total = len(succeeded)
    percent = round(100 * len(named) / total, 1) if total else 0.0
    per_platform = {name: tally([r for r in records if r["platform"] == name])
                    for name, _ in platforms}
    per_question = [
        {"question": q,
         **tally([r for r in records if r["question"] == q]),
         "per_platform": {name: tally([r for r in records
                                       if r["question"] == q and r["platform"] == name])
                          for name, _ in platforms}}
        for q in questions
    ]

    summary = {
        "runs_per_question": RUNS_PER_QUESTION,
        "answers_succeeded": total,
        "answers_failed": len(records) - total,
        "answers_named": len(named),
        "percent_named": percent,
        "named_first": sum(1 for r in named if r["position"] == 1),
        "per_platform": per_platform,
        "per_question": per_question,
    }

    def runs_text(t):
        s = f"{t['named']} of {t['answers']}"
        return s + (f" ({t['failed']} failed)" if t["failed"] else "")

    print(f"\n=== SUMMARY for {brand} ({RUNS_PER_QUESTION} run{'' if RUNS_PER_QUESTION == 1 else 's'} per question) ===")
    print(f"Answers that succeeded: {total}"
          + (f" ({summary['answers_failed']} failed)" if summary["answers_failed"] else ""))
    print(f"Named in {len(named)} of {total} answers ({percent}%)")
    print(f"Named first: {summary['named_first']} time(s)")
    print("Per platform: " + ", ".join(
        f"{n} {p['named']}/{p['answers']} runs" for n, p in per_platform.items()))
    print("Per question:")
    for pq in per_question:
        print(f"  {runs_text(pq)} - {pq['question']}")
        print("      " + ", ".join(f"{n} {runs_text(t)}" for n, t in pq["per_platform"].items()))

    # 3. Save everything for reuse.
    results_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json")
    with open(results_file, "w", encoding="utf-8") as f:
        json.dump({
            "brand": brand,
            "website": website,
            "questions_source": questions_source,
            "profile": profile,  # name, summary, location, category, questions (None if not generated)
            "date": datetime.now().isoformat(timespec="seconds"),
            "models": models,  # the answer model used for each platform
            "helper_model": OPENAI_MODEL,  # brand extraction and question generation
            "records": records,
            "summary": summary,
        }, f, ensure_ascii=False, indent=2)
    print(f"\nSaved {len(records)} records to {results_file}")
    mins, secs = divmod(round(time.time() - started), 60)
    print(f"Took {mins}m {secs}s")