"""The one place that downloads web pages: the site text for detection and
questions (fetch_site_text, _fetch_page) and the counted, same-site requests
of "Can AI read your site?" (_CrawlBudget)."""
import re
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from aivis import config
from aivis.config import (CRAWL_MAX_REQUESTS, CRAWL_MAX_SECONDS, CRAWL_TIMEOUT, SITE_MAX_CHARS,
                          SITE_MAX_PAGES, SITE_PAGE_HINTS, SITE_SKIP_SEGMENTS, SITE_TIMEOUT,
                          SITE_USER_AGENT)
from aivis.util import TimedOut, log, scrub_secrets, with_time_limit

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
    """Returns (final_url, visible_text, links) for an HTML page. SITE_TIMEOUT is
    per network wait; the whole download has SITE_PAGE_TIME_LIMIT."""
    return with_time_limit(lambda: _download_page(url), config.SITE_PAGE_TIME_LIMIT,
                           "page download")

def _download_page(url):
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

class SiteText(tuple):
    """(text, pages read): the text cut to SITE_MAX_CHARS, as sent to the AI.
    .full_pages: [(url, full visible text)] of every page read, not cut (used to
    count how often each location is mentioned)."""
    full_pages = ()

def fetch_site_text(website):
    """Homepage plus up to SITE_MAX_PAGES internal pages, as visible text.
    No new page is started after SITE_READ_TIME_LIMIT seconds.
    Returns a SiteText: (text cut to SITE_MAX_CHARS, urls read), .full_pages."""
    started = time.monotonic()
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

    chunks, read, full = [f"[{home_url}]\n{text}"], [home_url], [(home_url, text)]
    for url in pages:
        if time.monotonic() - started > config.SITE_READ_TIME_LIMIT:
            log.info(f"  (site reading took over {config.SITE_READ_TIME_LIMIT}s: "
                     f"the other pages are skipped)")
            break
        try:
            final_url, page_text, _ = _fetch_page(url)
            chunks.append(f"[{final_url}]\n{page_text}")
            read.append(final_url)
            full.append((final_url, page_text))
        except Exception as e:
            log.info(f"  (skipped {url}: {type(e).__name__})")
    combined = "\n\n".join(chunks)[:SITE_MAX_CHARS]
    if len(combined.strip()) < 200:
        raise RuntimeError("the site has almost no readable text (it may need JavaScript to load)")
    site = SiteText((combined, read))
    site.full_pages = full
    return site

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
        try:  # CRAWL_TIMEOUT is per network wait; the whole request has CRAWL_REQUEST_TIME_LIMIT
            # A copy: a late request that is abandoned can't change what was returned.
            return with_time_limit(lambda: self._request(req, dict(out), max_bytes),
                                   config.CRAWL_REQUEST_TIME_LIMIT, "request")
        except TimedOut as e:
            out["error"] = str(e)
            return out

    def _request(self, req, out, max_bytes):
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
