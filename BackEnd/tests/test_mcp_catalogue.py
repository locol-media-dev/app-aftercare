"""CORE-33: the MCP catalogue is exactly what the master story lists.

Pins every tool's name, access and annotations, every prompt and resource, so a handler
can't be added, renamed or given different access without this test (and CORE-33) being
updated too. It also checks the real catalogue against the rules every skill follows.
"""

import pytest

from mcp_server import context, runtime

# name -> (scope, read_only, destructive)
TOOLS = {
    "get_overview": ("read", True, False),
    "get_business_survey": ("read", True, False),
    "list_story_ideas": ("read", True, False),
    "list_projects": ("read", True, False),
    "get_project": ("read", True, False),
    "list_post_ideas": ("read", True, False),
    "get_draft": ("read", True, False),
    "get_draft_history": ("read", True, False),
    "list_voices": ("read", True, False),
    "list_channels": ("read", True, False),
    "get_business_survey_questions": ("read", True, False),
    "save_business_survey_answers": ("write", False, False),
    "generate_story_ideas": ("generate", False, False),
    "list_question_sets": ("read", True, False),
    "create_project": ("write", False, False),
    "get_project_survey_questions": ("read", True, False),
    "save_project_survey_answers": ("write", False, False),
    "set_project_voice": ("write", False, False),
    "generate_post_ideas": ("generate", False, False),
    "add_post_idea": ("write", False, False),
    "update_post_idea": ("write", False, False),
    "delete_post_idea": ("write", False, True),
    "set_post_idea_star": ("write", False, False),
    "generate_drafts": ("generate", False, False),
    "revise_draft": ("generate", False, False),
    "save_draft": ("write", False, False),
    "analyse_writing_samples": ("generate", False, False),
    "save_voice": ("write", False, False),
    "update_voice": ("write", False, False),
}
PROMPTS = {"catch_me_up", "find_my_voice", "tell_my_business_story", "find_story_ideas",
           "start_a_campaign", "plan_the_series", "draft_the_posts", "polish_a_draft",
           "survey_to_first_draft"}
RESOURCES = {
    "business_survey": "aftercare://business-survey",
    "channels": "aftercare://channels",
    "voices": "aftercare://voices",
    "project": "aftercare://projects/{project_id}",
    "draft": "aftercare://projects/{project_id}/ideas/{idea_id}/draft",
}
# Words no tool may use to describe itself: nothing is posted, and configuration stays
# in Config Manager (CORE-32 decisions).
FORBIDDEN = ("publish", "schedule", "api key", "apikey", "prompt template editing")


@pytest.fixture(scope="module")
def catalogue():
    runtime.load_handlers()
    return context.REGISTRY


def _of_kind(catalogue, kind):
    return {name: spec for name, spec in catalogue.items() if spec.kind == kind}


def test_tools_match_the_master_story(catalogue):
    tools = _of_kind(catalogue, "tool")
    assert set(tools) == set(TOOLS)
    for name, (scope, read_only, destructive) in TOOLS.items():
        spec = tools[name]
        assert spec.scope == scope, name
        assert spec.annotations.readOnlyHint is read_only, name
        assert spec.annotations.destructiveHint is destructive, name
        assert spec.annotations.openWorldHint is False, name


def test_prompts_and_resources_match(catalogue):
    assert set(_of_kind(catalogue, "prompt")) == PROMPTS
    resources = _of_kind(catalogue, "resource")
    assert {name: spec.uri for name, spec in resources.items()} == RESOURCES
    assert all(spec.scope == "read" for spec in resources.values())


def test_every_handler_wears_user_tool_and_has_a_story(catalogue):
    for spec in catalogue.values():
        assert getattr(spec.fn, "__aftercare_user_tool__", False), spec.name
        assert spec.scope in context.SCOPES and spec.story, spec.name


def test_llm_tools_are_generate_scoped_and_rate_limited(catalogue):
    for spec in _of_kind(catalogue, "tool").values():
        if spec.llm_limit:
            assert spec.scope == "generate", spec.name
            route, _ = spec.llm_limit
            import main
            # slowapi keys each decorated route as "<module>.<function>".
            assert route in main.limiter._route_limits, \
                f"{spec.name} shares a budget with a route that doesn't exist"
    generating = {n for n, (scope, _, _) in TOOLS.items() if scope == "generate"}
    assert generating == {n for n, s in _of_kind(catalogue, "tool").items() if s.llm_limit}


def test_ai_credit_is_mentioned_where_its_spent(catalogue):
    for name, spec in _of_kind(catalogue, "tool").items():
        if spec.scope == "generate":
            assert "AI credit" in spec.description, name


def test_no_tool_implies_posting_or_configuration(catalogue):
    for spec in catalogue.values():
        text = f"{spec.name} {spec.description}".lower()
        for word in FORBIDDEN:
            assert word not in text, (spec.name, word)


def test_replacing_tools_ask_first(catalogue):
    for name in ("generate_story_ideas", "generate_post_ideas"):
        assert "confirm_replace" in catalogue[name].description, name
