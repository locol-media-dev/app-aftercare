"""CORE-41: voice tools over MCP."""

import pytest
from limits import parse as parse_limit

import db_manager
import find_your_voice as fyv
import main
from domains.voice.public import list_voices as get_voices

ENOUGH = "I write the way I talk. Short sentences, plain words. " * 8


@pytest.fixture
def fake_llm(monkeypatch):
    calls = []

    class FakeLLM:
        def __init__(self, llm_name, system_prompt, tools=None):
            pass

        async def invoke(self, prompt):
            calls.append(prompt)

            class R:
                output = "Write in short, plain sentences."
            return R()

    monkeypatch.setattr(fyv, "LLM", FakeLLM)
    return calls


def _voices(mcp):
    with db_manager.user_context(mcp.user_id):
        return get_voices()


def test_analyse_returns_a_prompt_and_saves_nothing(mcp, fake_llm):
    result = mcp.call("analyse_writing_samples", samples=ENOUGH)
    assert result == {"suggested_name": "My voice", "voice_prompt": "Write in short, plain sentences."}
    assert len(fake_llm) == 1
    assert _voices(mcp) == []


@pytest.mark.parametrize("samples,message", [
    ("too short", fyv.TOO_SHORT_MESSAGE),
    ("x" * (fyv.MAX_SAMPLE_CHARS + 1), fyv.TOO_LONG_MESSAGE),
])
def test_length_limits_use_core_31_messages_without_an_llm_call(mcp, fake_llm, samples, message):
    assert message in mcp.call_error("analyse_writing_samples", samples=samples)
    assert fake_llm == []


def test_analyse_shares_the_find_your_voice_budget(mcp, fake_llm):
    for _ in range(20):
        main.limiter.limiter.hit(parse_limit("20/minute"), f"user:{mcp.user_id}", "api.v2.voices.analyse")
    assert "Too many AI requests" in mcp.call_error("analyse_writing_samples", samples=ENOUGH)
    assert fake_llm == []


def test_save_and_update(mcp):
    saved = mcp.call("save_voice", name="Plain", prompt="Write plainly.")
    assert [v["name"] for v in _voices(mcp)] == ["Plain"]
    mcp.call("update_voice", voice_id=saved["voice_id"], prompt="Write very plainly.")
    voice = _voices(mcp)[0]
    assert (voice["name"], voice["voice_prompt"]) == ("Plain", "Write very plainly.")
    assert "No voice with that id." in mcp.call_error("update_voice", voice_id="nope", name="x")


@pytest.mark.parametrize("name,prompt", [("", "p"), ("x" * 81, "p"), ("ok", ""), ("ok", "p" * 5001)])
def test_save_validates(mcp, name, prompt):
    mcp.call_error("save_voice", name=name, prompt=prompt)
    assert _voices(mcp) == []
