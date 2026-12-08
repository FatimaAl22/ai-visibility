"""Small helpers used everywhere: the logger, hiding API keys, website and
address clean-up, and the progress stages."""
import logging
import os
import re
import threading
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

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

class TimedOut(TimeoutError):
    """An outside call didn't finish within its time limit."""

def with_time_limit(fn, seconds, what):
    """Run fn() and wait at most `seconds`. Returns its value or raises its error;
    raises TimedOut("<what> timed out after Ns") if it is late. A late call can't
    be stopped: it is abandoned (its thread ends at the client's own timeout)."""
    box, finished = {}, threading.Event()

    def target():
        try:
            box["value"] = fn()
        except BaseException as e:
            box["error"] = e
        finally:
            finished.set()

    threading.Thread(target=target, daemon=True, name=f"limited-{what}").start()
    if not finished.wait(seconds):
        raise TimedOut(f"{what} timed out after {seconds:g}s")
    if "error" in box:
        raise box["error"]
    return box["value"]

def _count(name):
    setattr(_call_stats, name, getattr(_call_stats, name, 0) + 1)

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

def normalize_website(raw):
    """"example.com", "www.example.com" or "https://www.example.com/about" -> "www.example.com" / "example.com"."""
    host = raw.strip().split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    return host.split("@")[-1].split(":", 1)[0].lower().strip(".")

def domain_stem(website):
    """The domain name without www. and the extension: "www.example.com" -> "example"."""
    return website.removeprefix("www.").split(".")[0]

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
