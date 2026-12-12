"""What other code may use from D3 drafting (04a §3)."""
from domains.drafting.model import ORIGINS, DraftVersion, restrict_html  # noqa: F401
from domains.drafting.service import (  # noqa: F401
    MAX_IDEAS_PER_BATCH,
    activity,
    compose_revision,
    current,
    current_for_project,
    draft_batch,
    history,
    require_idea,
    revise,
    save_manual,
)
from domains.drafting.repository import delete_for_idea, delete_for_project  # noqa: F401
