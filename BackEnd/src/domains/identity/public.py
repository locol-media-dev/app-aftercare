"""What other code may use from G1 identity (04a §3)."""
from domains.identity.service import (  # noqa: F401
    ALLOWED_START_PAGES,
    change_email,
    change_password,
    close_account,
    export_account,
    get_account,
    get_start_page,
    is_active,
    set_start_page,
)
