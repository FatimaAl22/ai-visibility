"""The offline guards in conftest.py really block network and AI calls."""
import socket
import urllib.request

import pytest

import conftest
from aivis.providers.openai import ask_openai


def test_network_call_is_blocked_and_recorded():
    with pytest.raises(OSError):
        urllib.request.urlopen("https://example.com", timeout=1)
    assert conftest.NETWORK_ATTEMPTS, "the attempt should be recorded (and fail the test)"
    conftest.NETWORK_ATTEMPTS.clear()  # expected here; any other test would fail


def test_raw_socket_is_blocked():
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", 9))
    conftest.NETWORK_ATTEMPTS.clear()


def test_ai_call_without_a_queued_reply_is_caught(fake_ai):
    with pytest.raises(conftest.UnexpectedAICall):
        ask_openai("Which bootcamp?")
    assert fake_ai.unexpected == ["openai.responses.create"]
    fake_ai.unexpected.clear()  # expected here; any other test would fail


def test_env_keys_are_fakes():
    import os
    for var in ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        assert os.environ[var].startswith("fake-")
