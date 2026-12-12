from persist_data import retrieve_dropdown_values, retrieve_llm_dropdown_values

# The Content Editor's channel and LLM dropdowns. Its project and idea lists come from
# /api/v2 since the v2 refactor's step 4 (domains/campaigns).


def get_channels():
    return retrieve_dropdown_values('channels')


def get_llms():
    return retrieve_llm_dropdown_values('llms')
