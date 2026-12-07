"""Can AI read your site? How AI crawlers would see the website (no AI calls,
standard library only; requests go through site.fetch._CrawlBudget)."""
import json
import urllib.robotparser
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from aivis.config import SITE_USER_AGENT
from aivis.site.fetch import _CrawlBudget
from aivis.storage import load_results, save_results
from aivis.util import normalize_website, scrub_secrets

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

def recrawl_file(path):
    """Run only the site check for a saved check and save it back."""
    data = load_results(path)
    try:
        data["crawl"] = crawl_check(data["website"])
    except Exception as e:
        data["crawl"] = {"error": scrub_secrets(f"{type(e).__name__}: {e}")}
    save_results(data, path)
    return data["crawl"]
