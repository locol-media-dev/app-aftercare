"""What other code may use from D7 LLM configuration (04a §3)."""
from domains.llm.service import (  # noqa: F401
    UNREADABLE_KEY_PLACEHOLDER,
    create_llm,
    delete_llm,
    get_llm,
    list_llms,
    mask_api_key,
    test_llm,
    update_llm,
)
