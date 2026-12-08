"""Anthropic: the client (created on first use) and the answers (server-side web search)."""
import os

import anthropic

from aivis import config  # noqa: F401  (loads .env before the client is created)
from aivis.config import ANTHROPIC_MODEL
from aivis.providers import dedupe_sources, make_source

# The Anthropic client is created on first use, so a missing key doesn't stop
# runs without Anthropic. ANTHROPIC_TIMEOUT, no automatic SDK retries.
_anthropic_client = None

def anthropic_client():
    global _anthropic_client
    if _anthropic_client is None:
        _anthropic_client = anthropic.Anthropic(
            api_key=os.getenv("ANTHROPIC_API_KEY"), timeout=float(config.ANTHROPIC_TIMEOUT),
            max_retries=0)
    return _anthropic_client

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
