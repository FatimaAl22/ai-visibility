"""Shared test setup. Every test runs fully offline:

- .env is never read: dotenv.load_dotenv is replaced before aivis is imported,
  and the API keys are set to fake values.
- Any attempt to open a network connection (or look up a host name) is blocked
  and makes the test fail, even if the code under test catches the error.
- The OpenAI, Gemini and Anthropic clients are replaced with fakes. A test that
  expects an AI call queues a reply on the fake (fake_ai.openai.responses.reply(...));
  an AI call nobody queued a reply for fails the test.
- config.RESULTS_DIR points to a temporary folder, so results/ is never read or written.
"""
import json
import os
import socket
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# ---------- Before importing the project: no .env, fake keys ----------
import dotenv

dotenv.load_dotenv = lambda *a, **k: False   # aivis/config.py calls load_dotenv() on import
os.environ["FLASK_SKIP_DOTENV"] = "1"
for var in ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
    os.environ[var] = f"fake-{var.lower()}-for-tests"

# ---------- Network guard ----------
NETWORK_ATTEMPTS = []


def _blocked(what):
    def guard(*args, **kwargs):
        NETWORK_ATTEMPTS.append(f"{what}{args[1:2] if what.startswith('socket.') else args[:1]}")
        raise ConnectionRefusedError(f"Network blocked in tests: {what}")
    return guard


socket.socket.connect = _blocked("socket.connect")
socket.socket.connect_ex = _blocked("socket.connect_ex")
socket.getaddrinfo = _blocked("getaddrinfo")
socket.create_connection = _blocked("create_connection")

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aivis import config  # noqa: E402  (imported after the guards on purpose)
from aivis.analysis.competitors import analyze_competitors  # noqa: E402
from aivis.analysis.fixes import analyze_fixes  # noqa: E402
from aivis.analysis.sources import analyze_sources  # noqa: E402
from aivis.pipeline import summarize  # noqa: E402
from aivis.providers import anthropic as anthropic_provider  # noqa: E402
from aivis.providers import gemini as gemini_provider  # noqa: E402
from aivis.providers import openai as openai_provider  # noqa: E402


# ---------- Fake AI clients ----------
class UnexpectedAICall(AssertionError):
    pass


class FakeEndpoint:
    """One API method (e.g. openai.responses.create). Replies are queued by the
    test; each call takes the next one. A reply may be an Exception to raise."""

    def __init__(self, label, unexpected):
        self.label, self.calls, self._replies, self._unexpected = label, [], [], unexpected

    def reply(self, *replies):
        self._replies.extend(replies)
        return self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._replies:
            self._unexpected.append(self.label)
            raise UnexpectedAICall(f"unexpected AI call: {self.label}")
        r = self._replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    # Gemini's method is generate_content, not create.
    generate_content = create


class FakeAI:
    def __init__(self):
        self.unexpected = []
        self.openai = types.SimpleNamespace(
            responses=FakeEndpoint("openai.responses.create", self.unexpected),
            chat=types.SimpleNamespace(
                completions=FakeEndpoint("openai.chat.completions.create", self.unexpected)))
        self.gemini = types.SimpleNamespace(
            models=FakeEndpoint("gemini.models.generate_content", self.unexpected))
        self.anthropic = types.SimpleNamespace(
            messages=FakeEndpoint("anthropic.messages.create", self.unexpected))


def openai_text(text):
    """A fake OpenAI Responses API reply with this output text and no citations."""
    return types.SimpleNamespace(output_text=text, output=[])


def chat_json(obj):
    """A fake chat.completions reply whose message content is this object as JSON."""
    msg = types.SimpleNamespace(content=json.dumps(obj))
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


@pytest.fixture(autouse=True)
def fake_ai(monkeypatch):
    ai = FakeAI()
    monkeypatch.setattr(openai_provider, "openai_client", ai.openai)
    monkeypatch.setattr(gemini_provider, "gemini_client", ai.gemini)
    monkeypatch.setattr(anthropic_provider, "_anthropic_client", ai.anthropic)
    yield ai
    assert not ai.unexpected, f"AI calls without a queued fake reply: {ai.unexpected}"


@pytest.fixture(autouse=True)
def no_network():
    NETWORK_ATTEMPTS.clear()
    yield
    attempts = list(NETWORK_ATTEMPTS)
    NETWORK_ATTEMPTS.clear()
    assert not attempts, f"A real network call was attempted: {attempts}"


@pytest.fixture(autouse=True)
def results_dir(tmp_path, monkeypatch):
    """config.RESULTS_DIR in a temporary folder: results/ is never touched."""
    d = tmp_path / "results"
    monkeypatch.setattr(config, "RESULTS_DIR", str(d))
    return d


# ---------- Test data ----------
def load_fixture(name):
    with open(FIXTURES / name, encoding="utf-8") as f:
        return json.load(f) if name.endswith(".json") else f.read()


@pytest.fixture
def saved_check():
    """A small invented check as saved before the analyses (records only)."""
    return load_fixture("check_brightpath.json")


@pytest.fixture
def full_check(saved_check):
    """The same check with summary and every analysis built by the real functions
    (no AI calls: the name grouping saved in the fixture is reused)."""
    data = json.loads(json.dumps(saved_check))
    platforms = list(data["models"])
    data["summary"] = summarize(data["records"], data["questions"], platforms,
                                      runs=1, workers=1)
    data["analysis"] = analyze_competitors(data, exclude=[])
    # "Why AI picks them" needs a model call; here it is present but skipped (tests/test_why.py covers it).
    data["why"] = {"status": "skipped", "reason": "not built in the test fixture"}
    data["sources_analysis"] = analyze_sources(data)
    data["fixes"] = analyze_fixes(data)
    return data
