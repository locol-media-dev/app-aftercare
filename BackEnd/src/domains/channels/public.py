"""What other code may use from D6 channels and templates (04a §3)."""
from domains.channels.service import (  # noqa: F401
    create_channel,
    create_template,
    delete_channel,
    delete_template,
    get_channel,
    get_template,
    list_channels,
    list_templates,
    templates_for_channel,
    update_channel,
    update_template,
)
