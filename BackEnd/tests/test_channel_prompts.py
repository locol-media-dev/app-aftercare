"""CORE-27: post ideas and story ideas follow the user's channels, not a hard-coded one."""

import asyncio
import re

import config_manager
from brainstorm_agent import (_create_brainstorm_prompt, normalise_platform,
                              resolve_campaign_channels)
from brainstorm_models import BrainstormRequest
from models import ChannelConfigUpdate
from story_creation_agent import _create_story_prompt
from story_creation_models import StoryCreationRequest

CHANNEL_WORDS = re.compile(r"reddit|subreddit", re.I)


def _request(selected=None):
    return BrainstormRequest(project_id="p", business_survey={"business_name": "Acme"},
                             strategic_survey={}, selected_channels=selected or [])


def _disable_all_but(*keep):
    for channel in resolve_campaign_channels([]):
        if channel["name"] not in keep:
            config_manager.update_channel(channel["id"], ChannelConfigUpdate(enabled=False))


def test_selected_channels_only(user_db):
    prompt = _create_brainstorm_prompt(_request(["LinkedIn", "newsletter"]))
    assert "Channel: LinkedIn" in prompt and "Channel: Newsletter" in prompt
    assert "Channel: Reddit" not in prompt
    assert "Exactly one of these channel names: LinkedIn, Newsletter" in prompt
    assert "introduces the series on that channel" in prompt


def test_no_selection_means_every_enabled_channel(user_db):
    names = {c["name"] for c in resolve_campaign_channels([])}
    assert names == {"Reddit", "LinkedIn", "Facebook", "X", "Blog", "Newsletter"}


def test_unknown_selection_falls_back_to_every_enabled_channel(user_db):
    assert len(resolve_campaign_channels(["Myspace"])) == 6


def test_disabled_channels_are_left_out(user_db):
    _disable_all_but("Blog")
    assert [c["name"] for c in resolve_campaign_channels([])] == ["Blog"]
    prompt = _create_brainstorm_prompt(_request())
    assert "first content idea being an introduction of the series" in prompt


def test_prompt_carries_content_types_and_guidance(user_db):
    prompt = _create_brainstorm_prompt(_request(["LinkedIn"]))
    assert "Content types: story post, lesson learned" in prompt
    assert "Writing guidance:" in prompt and "see more" in prompt


def test_prompt_has_no_channel_text_of_its_own(user_db):
    prompt = _create_brainstorm_prompt(_request(["Blog"]))
    assert not CHANNEL_WORDS.search(prompt), CHANNEL_WORDS.findall(prompt)


def test_guidance_is_dropped_when_there_are_many_channels(user_db):
    prompt = _create_brainstorm_prompt(_request())          # all six
    assert "Writing guidance:" not in prompt
    assert "Content types:" in prompt


def test_normalise_platform():
    channels = [{"id": "linkedin", "name": "LinkedIn"}, {"id": "reddit", "name": "Reddit"}]
    assert normalise_platform({"platform": "linkedin"}, channels)["platform"] == "LinkedIn"
    assert normalise_platform({"platform": "REDDIT"}, channels)["platform"] == "Reddit"
    unknown = normalise_platform({"platform": "Myspace", "description": "D"}, channels)
    assert unknown["platform"] == "LinkedIn"
    assert unknown["description"] == "D (Channel was unclear; set to LinkedIn.)"


def test_brainstorm_saves_ideas_with_normalised_platforms(user_db, monkeypatch):
    import brainstorm_agent

    saved = []

    class FakeLLM:
        def __init__(self, *a, **k):
            pass

        async def invoke(self, prompt):
            class R:
                output = ('{"brainstorm_ideas": [{"title": "t", "description": "d", '
                          '"content_type": "story post", "platform": "linkedin", "goal": "g"}]}')
            return R()

    monkeypatch.setattr(brainstorm_agent, "LLM", FakeLLM)
    monkeypatch.setattr(brainstorm_agent, "save_project_brainstorm_idea",
                        lambda project_id, idea_id, idea: saved.append(idea))
    asyncio.run(brainstorm_agent.brainstorm_agent_invoke(_request(["LinkedIn"])))
    assert saved[0]["platform"] == "LinkedIn"


def test_story_prompt_names_the_users_channels_and_new_keys(user_db):
    prompt = _create_story_prompt(StoryCreationRequest(business_survey={"business_name": "Acme"}))
    assert "a series of posts on Blog, Facebook, LinkedIn, Newsletter, Reddit, X." in prompt
    assert "post_topics" in prompt and "communities" in prompt and "channel" in prompt
    assert "reddit_post_topics" not in prompt and "subreddits" not in prompt
    _disable_all_but("Blog", "Newsletter")
    prompt = _create_story_prompt(StoryCreationRequest(business_survey={}))
    assert "a series of posts on Blog, Newsletter." in prompt
    assert not CHANNEL_WORDS.search(prompt)
