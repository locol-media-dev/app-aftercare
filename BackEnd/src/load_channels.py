"""Seed a user's channels (and their tags) from the seed YAML.

Builds the records here and leaves the SQL to domains/channels/repository.py, so this
module imports no database code (04a §8 step 9 import rules).
"""

def _seed_records(kind, yaml_dir):
    """Records for one seed kind: from yaml_dir if given (tests, tools), else the merged
    default + profile seed (CORE-24)."""
    from config_manager import load_seed_records, load_yaml_records
    return load_yaml_records(yaml_dir) if yaml_dir else load_seed_records(kind)

def sync_channel_table(db_path, yaml_dir=None, only_missing=False):
    """Sync the current user's channels (and their tags) to the seed YAML.

    Updates existing records, inserts new ones and deletes ones the seed no longer has.
    db_path is ignored (the current user's database is used); yaml_dir overrides the
    merged default + profile seed (tests, tools).

    only_missing (step 6, POST /api/v2/defaults:restore): insert the seed records whose
    id isn't there and touch nothing else - no update, no delete (BR-TMPL-01, fixes
    L-09). Returns how many records were inserted (0 when the seed is empty).
    """
    from channels import CHANNEL_FIELDS, encode_content_types
    from domains.channels import repository
    new_data = _seed_records('channels', yaml_dir)
    if not new_data:
        print("Channels seed is empty or missing, skipping sync")
        return 0
    known = {"id", "name", "tags", *CHANNEL_FIELDS}
    records = []
    for record in new_data:
        unknown = set(record) - known
        if unknown:
            print(f"Channel '{record.get('id')}': ignoring unknown fields {sorted(unknown)}")
        records.append({"id": record["id"], "name": record.get("name"), "description": record.get("description"),
                        "content_types": encode_content_types(record.get("content_types")),
                        "guidance": record.get("guidance"), "max_length": record.get("max_length"),
                        "enabled": 0 if record.get("enabled") is False else 1,
                        "tags": record.get("tags", [])})
    return repository.seed_channels(records, only_missing)


def main():
    sync_channel_table("")
    result = "Channel data has been successfully loaded into the SQLite database."
    print(result)
    return result

if __name__ == '__main__':
    main()
