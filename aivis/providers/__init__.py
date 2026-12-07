"""The AI platforms (openai.py, gemini.py, anthropic.py) and what they share:
cited sources and retrying after a rate limit (429)."""
import re
import time

from aivis.config import RATE_LIMIT_RETRIES, RATE_LIMIT_WAIT
from aivis.util import _count, clean_url, log, url_domain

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
