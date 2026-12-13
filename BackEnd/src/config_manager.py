"""The seed configuration: where config/default/ and an edition profile live, and the
merged seed records for channels, LLMs and templates (CORE-24).

Channel, template and LLM CRUD moved to domains/channels and domains/llm after v2
step 7; the seed loaders (load_channels.py, load_llms.py, load_prompts.py) read their
records from here.
"""
import os
import re

def get_config_location():
    """The directory holding default/ and any edition profile (AFTERCARE_CONFIG_LOCATION)."""
    return os.environ.get('AFTERCARE_CONFIG_LOCATION', './config')

def get_config_root():
    """
    Returns the root path for the default seed configuration: <location>/default.
    """
    return os.path.join(get_config_location(), "default")

# Convenience constant
CONFIG_ROOT = get_config_root()

def get_channels_path():
    """Returns the path to the default channels configuration directory."""
    return os.path.join(get_config_root(), "channels")

def get_llms_path():
    """Returns the path to the default LLMs configuration directory."""
    return os.path.join(get_config_root(), "llms")

def get_prompt_templates_path():
    """Returns the path to the default prompt templates directory."""
    return os.path.join(get_config_root(), "promptTemplates")

# =============================================================================
# Edition profiles (CORE-24)
# =============================================================================
#
# One image serves both editions, and the seed is baked into it. AFTERCARE_CONFIG_PROFILE
# names an overlay directory next to default/ (e.g. config/personal/) whose records are
# added to the default seed, a record with the same id replacing the default one. The
# cloud leaves it unset and seeds exactly config/default/; Compose sets "personal" to
# add the example LLMs. Only a single safe path segment is accepted as a name.

SEED_KINDS = ("channels", "llms", "promptTemplates")
_PROFILE_NAME = re.compile(r"^[a-z0-9-]{1,32}$")
_reported_bad_profiles = set()

def get_config_profile():
    """The configured profile name, or None. An invalid name is logged once and ignored."""
    raw = (os.environ.get('AFTERCARE_CONFIG_PROFILE') or '').strip()
    if not raw:
        return None
    if not _PROFILE_NAME.match(raw) or raw == "default":
        if raw not in _reported_bad_profiles:
            _reported_bad_profiles.add(raw)
            print(f"[ERROR] AFTERCARE_CONFIG_PROFILE={raw!r} is not a valid profile name "
                  f"(lowercase letters, digits and '-', at most 32); using config/default only")
        return None
    return raw

def get_seed_dirs(kind):
    """The directories a seed kind is read from, in order: default, then the profile's."""
    if kind not in SEED_KINDS:
        raise ValueError(f"Unknown seed kind: {kind}")
    dirs = [os.path.join(get_config_root(), kind)]
    profile = get_config_profile()
    if profile:
        profile_dir = os.path.join(get_config_location(), profile, kind)
        if os.path.isdir(profile_dir):
            dirs.append(profile_dir)
    return dirs

def load_yaml_records(directory):
    """Every record in every .yaml/.yml file in a directory, multi-document files included.

    A missing directory yields no records.
    """
    import yaml
    from safe_paths import list_yaml_files
    records = []
    if not os.path.isdir(directory):
        return records
    for file_path in list_yaml_files(directory):
        with open(file_path, "r", encoding="utf-8") as file:
            for doc in yaml.safe_load_all(file):
                if isinstance(doc, dict):
                    records.append(doc)
                elif isinstance(doc, list):
                    records.extend(doc)
    return records

def load_seed_records(kind):
    """The merged seed for one kind: default records plus the profile's, by id.

    Order is kept (default records first, in file order, then new profile records); a
    profile record with an existing id replaces that record in place.
    """
    dirs = get_seed_dirs(kind)
    merged = {}
    for index, directory in enumerate(dirs):
        for record in load_yaml_records(directory):
            record_id = record.get('id')
            if record_id is None:
                print(f"[WARN] Seed record without an id in {directory}; skipped")
                continue
            if index > 0 and kind == "llms" and record_id == "default":
                print("[WARN] The config profile overrides the 'default' LLM row, which is "
                      "the Bifrost marker row; it should normally stay as shipped")
            merged[record_id] = record
    return list(merged.values())
