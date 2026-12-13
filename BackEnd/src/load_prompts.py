"""Seed a user's drafting templates (prompts and their tags) from the seed YAML.

Builds the records here and leaves the SQL to domains/channels/repository.py, so this
module imports no database code (04a §8 step 9 import rules).
"""

def _seed_records(kind, yaml_dir):
    """Records for one seed kind: from yaml_dir if given (tests, tools), else the merged
    default + profile seed (CORE-24)."""
    from config_manager import load_seed_records, load_yaml_records
    return load_yaml_records(yaml_dir) if yaml_dir else load_seed_records(kind)

def sync_prompts_table(db_path, yaml_dir=None, only_missing=False):
    """Sync the current user's templates (prompts and prompt_tags) to the seed YAML.

    Updates existing records, inserts new ones and deletes ones the seed no longer has.
    A seed template with unsafe placeholders (CORE-28) is skipped. db_path is ignored.

    only_missing (step 6, POST /api/v2/defaults:restore): insert the seed records whose
    id isn't there and touch nothing else - no update, no delete (BR-TMPL-01, fixes
    L-09). Returns how many records were inserted (0 when the seed is empty).
    """
    from domains.channels import repository
    from prompt import unsafe_template_fields
    new_data = []
    for record in _seed_records('promptTemplates', yaml_dir):
        bad = unsafe_template_fields(record.get('template') or '')
        if bad:
            print(f"Skipping seed prompt '{record.get('id')}': unsafe placeholders {bad}")
            continue
        new_data.append(record)
    if not new_data:
        print("Prompts seed is empty or missing, skipping sync")
        return 0
    return repository.seed_templates(new_data, only_missing)


def main():

    sync_prompts_table("")
    result = "Prompt data has been successfully loaded into the SQLite database."
    print(result)
    return result
if __name__ == '__main__':
    main()
