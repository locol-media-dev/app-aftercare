from bifrost_manager import VK_PREFIX
from db_crypto import encrypt_value, decrypt_or_none

def _seed_records(kind, yaml_dir):
    """Records for one seed kind: from yaml_dir if given (tests, tools), else the merged
    default + profile seed (CORE-24)."""
    from config_manager import load_seed_records, load_yaml_records
    return load_yaml_records(yaml_dir) if yaml_dir else load_seed_records(kind)

def sync_table(db_path, table_name="llms", yaml_dir=None, only_missing=False):
    """Sync the current user's LLM rows to the seed YAML.

    Updates existing rows, inserts new ones and deletes ones the seed no longer has. A
    row holding a gateway virtual key (Bifrost-provisioned) only has its name updated,
    so a config reload can't revert the routing. Keys are encrypted at rest. db_path
    and table_name are kept for the callers' signature; the table is always `llms`.

    only_missing (step 6, POST /api/v2/defaults:restore): insert the seed records whose
    id isn't there and touch nothing else - no update, no delete (BR-TMPL-01, fixes
    L-09). Returns how many records were inserted (0 when the seed is empty).
    """
    from domains.llm import repository
    new_data = _seed_records('llms', yaml_dir)
    if not new_data:
        print("LLM seed is empty or missing, skipping sync")
        return 0
    provisioned = {llm_id for llm_id, key in repository.stored_keys()
                   if (decrypt_or_none(key) or "").startswith(VK_PREFIX)}
    records = [{"id": r["id"], "name": r.get("name", ""), "APIstyle": r.get("APIstyle", ""),
                "APIkey": encrypt_value(r.get("APIkey", "")), "APIurl": r.get("APIurl", ""),
                "model": r.get("model", "")} for r in new_data]
    return repository.apply_seed(records, provisioned, only_missing)


def main():
    sync_table("", "llms")
    result = "LLM data has been successfully loaded into the SQLite database."
    print(result)
    return result

if __name__ == '__main__':
    main()
