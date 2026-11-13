from llm import LLM
from brainstorm_models import BrainstormRequest
import uuid
from project_brainstorming_ideas import save_project_brainstorm_idea
from db_manager import get_db_connection
from load_prompts import sync_prompts_table

def ensure_prompts_tables_exist():
    """Create prompts and prompt_tags tables if they don't exist"""
    conn = get_db_connection()
    cursor = conn.cursor()
    
    # Create prompts table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS prompts (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            template TEXT NOT NULL
        )
    ''')
    
    # Create prompt_tags table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS prompt_tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            prompt_id TEXT NOT NULL,
            tag TEXT NOT NULL,
            FOREIGN KEY (prompt_id) REFERENCES prompts (id)
        )
    ''')
    
    conn.commit()
    conn.close()

def brainstorm_agent_create(llm_name):
    """Build a brainstorm agent for the calling request.

    Request-scoped on purpose - see content_agent_create() in rag_run.py."""
    system_prompt = "Please create output as a json array list named brainstorm_ideas"
    return LLM(llm_name, system_prompt)

# With more channels than this in one prompt, guidance is given only for the ones
# the user selected - every channel's full guidance would crowd out the business
# context. Content types are always listed.
MAX_CHANNELS_WITH_GUIDANCE = 5


def resolve_campaign_channels(selected_names) -> list:
    """The channels a project's ideas may target (CORE-27).

    The selection comes from the client, so it is only ever used to filter the user's
    own enabled channels - never trusted as a channel definition. An empty or wholly
    unknown selection means every enabled channel.
    """
    from channels import list_enabled
    enabled = list_enabled()
    wanted = {(name or "").strip().lower() for name in (selected_names or []) if name}
    chosen = [c for c in enabled if c["name"].lower() in wanted or c["id"].lower() in wanted]
    return chosen or enabled


def describe_channels_for_prompt(channels, include_guidance=True) -> str:
    """One block per channel: name, content types, length limit and guidance."""
    blocks = []
    for channel in channels:
        lines = [f"Channel: {channel['name']}"]
        if channel.get("description"):
            lines.append(f"  About: {channel['description']}")
        if channel.get("content_types"):
            lines.append(f"  Content types: {', '.join(channel['content_types'])}")
        if channel.get("max_length"):
            lines.append(f"  Length limit: {channel['max_length']} characters")
        if include_guidance and channel.get("guidance"):
            guidance = "\n".join(f"    {line}" for line in channel["guidance"].strip().splitlines())
            lines.append(f"  Writing guidance:\n{guidance}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def normalise_platform(idea: dict, channels: list) -> dict:
    """Make an idea's platform exactly one of the campaign's channel names.

    Matching is case-insensitive on name or id. A platform matching none is set to
    the first channel, and the description says so, rather than dropping the idea.
    """
    if not channels:
        return idea
    raw = str(idea.get("platform") or "").strip()
    for channel in channels:
        if raw.lower() in (channel["name"].lower(), channel["id"].lower()):
            idea["platform"] = channel["name"]
            return idea
    fallback = channels[0]["name"]
    idea["platform"] = fallback
    note = f"(Channel was unclear; set to {fallback}.)"
    description = str(idea.get("description") or "").strip()
    idea["description"] = f"{description} {note}".strip()
    return idea


def _create_brainstorm_prompt(brainstorm_request: BrainstormRequest, channels=None) -> str:
    """Create a comprehensive prompt from the brainstorm request data"""
    if channels is None:
        channels = resolve_campaign_channels(brainstorm_request.selected_channels)
    
    business = brainstorm_request.business_survey
    strategic = brainstorm_request.strategic_survey
    
    prompt_parts = []
    
    # Business Context
    if business.get('business_name'):
        prompt_parts.append(f"Business: {business['business_name']}")
    
    if business.get('business_description'):
        prompt_parts.append(f"Description: {business['business_description']}")
    
    if business.get('industry'):
        prompt_parts.append(f"Industry: {business['industry']}")
    
    if business.get('target_audience'):
        prompt_parts.append(f"Target Audience: {business['target_audience']}")
    
    if business.get('services'):
        prompt_parts.append(f"Services: {business['services']}")
    
    if business.get('unique_value'):
        prompt_parts.append(f"Unique Value: {business['unique_value']}")
    
    # Goals and Strategy
    if business.get('business_goals'):
        goals = business['business_goals']
        if isinstance(goals, list):
            prompt_parts.append(f"Business Goals: {', '.join(goals)}")
        else:
            prompt_parts.append(f"Business Goals: {goals}")
    
    # Customer Insights
    if business.get('customer_challenges'):
        prompt_parts.append(f"Customer Challenges: {business['customer_challenges']}")
    
    if business.get('audience_interests'):
        prompt_parts.append(f"Audience Interests: {business['audience_interests']}")
    
    # Content Preferences
    if business.get('content_preference'):
        prompt_parts.append(f"Content Style: {business['content_preference']}")
    
    if business.get('content_types'):
        content_types = business['content_types']
        if isinstance(content_types, list):
            prompt_parts.append(f"Content Types: {', '.join(content_types)}")
        else:
            prompt_parts.append(f"Content Types: {content_types}")
    
    # Strategic Insights
    strategic_insights = []
    for key, value in strategic.items():
        if value:
            # Convert snake_case to readable format
            question = key.replace('_', ' ').title()
            strategic_insights.append(f"{question}: {value}")
    
    if strategic_insights:
        prompt_parts.append("Strategic Insights:")
        prompt_parts.extend(strategic_insights)
    
    # Create the final prompt
    business_context = "\n".join(prompt_parts)
    channel_names = ", ".join(c["name"] for c in channels)
    channel_block = describe_channels_for_prompt(
        channels, include_guidance=len(channels) <= MAX_CHANNELS_WITH_GUIDANCE
    )
    if len(channels) > 1:
        intro_rule = ("Start each channel's ideas with one that introduces the series on "
                      "that channel.")
    else:
        intro_rule = "Start the project with the first content idea being an introduction of the series."

    final_prompt = f"""
Based on the following business information, generate creative content ideas for brainstorming:

{business_context}

The ideas are for these channels only:

{channel_block}

Please generate a diverse set of content ideas that align with the business goals, target audience, and strategic insights provided. Focus on actionable, specific content concepts that would resonate with the target audience and support the business objectives.
{intro_rule} If there is a list of ideas provided, generate an item for each idea.


Return your response as a JSON array with the key "brainstorm_ideas", where each idea includes:
- title: A compelling headline or title
- description: A brief description of the content concept
- content_type: One of the content types listed for the idea's channel
- platform: Exactly one of these channel names: {channel_names}
- goal: Which business goal this supports
"""
    
    return final_prompt

async def brainstorm_agent_invoke(brainstorm_request: BrainstormRequest):
    # Runs on the LLM the user chose for generation (CORE-23), resolved against the
    # requesting user's own llms table.
    from llm_selection import resolve_pipeline_llm_id
    brainstorm_agent = brainstorm_agent_create(resolve_pipeline_llm_id())

    # Note: Prompts tables are pre-created and loaded during user database initialization in db_manager.py

    channels = resolve_campaign_channels(brainstorm_request.selected_channels)
    prompt = _create_brainstorm_prompt(brainstorm_request, channels)
    result = await brainstorm_agent.invoke(prompt)
    llm_data = result
    if llm_data:
    # Extract brainstorm_ideas JSON from output string if present
        llm_data = result.output if hasattr(result, 'output') else {}
        try:
            import json
            import re
            # Remove newlines and extract JSON
            output_str = llm_data.replace('\n', '').replace('\r', '')
            # Try to find JSON pattern for brainstorm_ideas
            json_match = re.search(r'\{.*"brainstorm_ideas".*\}', output_str)
            if json_match:
                extracted_json = json.loads(json_match.group())
                llm_data = extracted_json
        except (json.JSONDecodeError, AttributeError, KeyError):
            pass  # Fall back to original llm_data
        
        # Save brainstorm ideas to database
        if isinstance(llm_data, dict) and 'brainstorm_ideas' in llm_data:
            project_id = brainstorm_request.project_id
            brainstorm_ideas = llm_data['brainstorm_ideas']
            
            # Save each idea with a unique ID
            for idea in brainstorm_ideas:
                normalise_platform(idea, channels)
                idea_id = str(uuid.uuid4())
                idea['id'] = idea_id
                save_project_brainstorm_idea(project_id, idea_id, idea)
        
        return llm_data