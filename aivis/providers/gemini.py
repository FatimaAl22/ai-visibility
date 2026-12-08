"""Gemini: the client and the answers (Google Search grounding)."""
import os
import time

from google import genai
from google.genai import errors as genai_errors, types

from aivis import config  # noqa: F401  (loads .env before the client is created)
from aivis.config import GEMINI_MODEL, GEMINI_RETRIES, GEMINI_RETRY_WAIT, GEMINI_THINKING_LEVEL
from aivis.providers import dedupe_sources, make_source
from aivis.util import _count, log

gemini_client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(timeout=config.GEMINI_TIMEOUT * 1000),  # in milliseconds
)


GEMINI_SEARCH_TOOL = types.Tool(google_search=types.GoogleSearch())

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
