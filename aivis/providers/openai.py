"""OpenAI: the client and the answers (Responses API with web search)."""
import os

from openai import OpenAI

from aivis import config  # noqa: F401  (loads .env before the client is created)
from aivis.config import OPENAI_ANSWER_MODEL
from aivis.providers import dedupe_sources, make_source

openai_client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=config.OPENAI_TIMEOUT)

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

def ask_openai(question, model=None):
    """Returns (answer text, {"sources": [...]})."""
    r = openai_client.responses.create(
        model=model or OPENAI_ANSWER_MODEL,
        tools=[{"type": "web_search"}],  # current tool type ("web_search_preview" is legacy)
        input=question,
    )
    return r.output_text, {"sources": openai_sources(r)}
