"""CORE-23: the user chooses which LLM row the pipeline uses."""

import asyncio

import pytest
from fastapi import HTTPException

import config_manager
from llm_selection import get_selection, resolve_pipeline_llm_id, set_selection
from models import LLMConfig


def _add_llm(llm_id="claude-x", key="sk-test", url=""):
    config_manager.create_llm(LLMConfig(id=llm_id, name=llm_id, APIstyle="claude",
                                        APIkey=key, APIurl=url, model="m"))


def test_default_until_chosen(user_db):
    assert resolve_pipeline_llm_id() == "default"
    selection = get_selection()
    assert selection["llm_id"] == "default" and selection["name"] == "App Aftercare Default"
    assert selection["chosen_was_deleted"] is False


def test_choose_and_resolve(user_db):
    _add_llm()
    result = set_selection("claude-x")
    assert result["llm_id"] == "claude-x" and result["has_key"] is True
    assert resolve_pipeline_llm_id() == "claude-x"
    assert "APIkey" not in result and "sk-test" not in str(result)


def test_deleted_choice_falls_back_and_says_so(user_db):
    _add_llm()
    set_selection("claude-x")
    config_manager.delete_llm("claude-x")
    assert resolve_pipeline_llm_id() == "default"
    assert get_selection()["chosen_was_deleted"] is True


def test_both_gone_still_returns_default_for_the_404(user_db):
    config_manager.delete_llm("default")
    assert resolve_pipeline_llm_id() == "default"
    assert get_selection()["exists"] is False


def test_cannot_choose_an_id_that_is_not_yours(user_db):
    with pytest.raises(HTTPException) as err:
        set_selection("someone-elses")
    assert err.value.status_code == 404


def test_key_flags(user_db):
    _add_llm("nokey", key="")
    _add_llm("local", key="", url="http://host.docker.internal:11434/v1")
    assert set_selection("nokey")["has_key"] is False
    local = set_selection("local")
    assert local["has_key"] is False and local["is_local_server"] is True


@pytest.mark.parametrize("module, call", [
    ("story_creation_agent", "story"),
    ("brainstorm_agent", "brainstorm"),
    ("brainstorm_content_snippet", "snippet"),
    ("generate_project_items", "drafts"),
])
def test_pipeline_steps_use_the_chosen_llm(user_db, monkeypatch, module, call):
    import importlib
    _add_llm()
    set_selection("claude-x")
    used = []

    class FakeLLM:
        def __init__(self, llm_name, *a, **k):
            used.append(llm_name)
            self.llm_selected = {"id": llm_name}

        async def invoke(self, prompt):
            class R:
                output = "{}"
                timestamp = "t"
            return R()

    target = importlib.import_module(module)
    if call == "drafts":
        import rag_run
        monkeypatch.setattr(rag_run, "LLM", FakeLLM)
        monkeypatch.setattr(rag_run, "insert_query_history", lambda *a, **k: None, raising=False)
        monkeypatch.setattr(target, "persist_items", lambda *a, **k: None)
        monkeypatch.setattr(target, "get_items", lambda *a, **k: [])
        from generate_items_models import GenerateItemsRequest
        request = GenerateItemsRequest(project_id="p", selected_ideas=[{
            "id": "i", "title": "T", "description": "D", "content_type": "story",
            "platform": "Reddit", "goal": "G"}])
        asyncio.run(target.process_generate_project_items(request))
        assert used and set(used) == {"claude-x"}
        return

    monkeypatch.setattr(target, "LLM", FakeLLM)
    if call == "story":
        from story_creation_models import StoryCreationRequest
        asyncio.run(target.story_creation_agent_invoke(StoryCreationRequest(business_survey={})))
    elif call == "brainstorm":
        from brainstorm_models import BrainstormRequest
        asyncio.run(target.brainstorm_agent_invoke(BrainstormRequest(
            project_id="p", business_survey={}, strategic_survey={})))
    elif call == "snippet":
        monkeypatch.setattr(target, "save_brainstorm_content_snippet", lambda *a, **k: None)
        asyncio.run(target.idea_brainstorm_invoke(
            target.IdeaBrainstormRequest(idea_id="i", prompt="Suggest headlines")))
    assert used == ["claude-x"]
