import sqlite3
import yaml
import os
from db_manager import get_db_connection
from safe_paths import list_yaml_files
from sql_identifiers import quote_identifier

def _seed_records(kind, yaml_dir):
    """Records for one seed kind: from yaml_dir if given (tests, tools), else the merged
    default + profile seed (CORE-24)."""
    from config_manager import load_seed_records, load_yaml_records
    return load_yaml_records(yaml_dir) if yaml_dir else load_seed_records(kind)

def sync_prompts_table(db_path, yaml_dir=None, only_missing=False):
    """
    Syncs the 'prompts' table and its related 'prompt_tags' table in SQLite with data from multiple YAML files.
    - Updates existing records
    - Inserts new records
    - Deletes obsolete records
    - Updates/deletes related tags in 'prompt_tags'

    :param db_path: Path to the SQLite database file (ignored, uses user-specific db)
    :param yaml_dir: Directory containing YAML files
    only_missing (step 6, POST /api/v2/defaults:restore): insert the seed records whose
    id isn't there and touch nothing else - no update, no delete (BR-TMPL-01, fixes
    L-09). Returns how many records were inserted (0 when the seed is empty).
    """
    conn = get_db_connection()
    cursor = conn.cursor()

    # Pre-quoted through the shared whitelist so every f-string below interpolates
    # a validated identifier rather than a bare string.
    table_name = quote_identifier("prompts")
    tag_table_name = quote_identifier("prompt_tags")

    # Load new records from all YAML files. A seed template with an unsafe placeholder
    # (see prompt.unsafe_template_fields) is skipped and logged rather than seeded.
    from prompt import unsafe_template_fields
    new_data = []
    for record in _seed_records('promptTemplates', yaml_dir):
        bad = unsafe_template_fields(record.get('template') or '')
        if bad:
            print(f"Skipping seed prompt '{record.get('id')}': unsafe placeholders {bad}")
            continue
        new_data.append(record)

    # These syncs delete rows missing from the seed, so an empty seed (a missing or
    # unreadable config directory) must never be applied.
    if not new_data:
        print("Prompts seed is empty or missing, skipping sync")
        conn.close()
        return 0

    # Get existing records (id) from the database
    cursor.execute(f"SELECT id FROM {table_name}")
    existing_ids = {row[0] for row in cursor.fetchall()}  # Set of existing prompt IDs

    # Extract ids from new dataset
    new_ids = {record['id'] for record in new_data}

    # Identify records to be removed (present in DB but not in new data)
    ids_to_remove = existing_ids - new_ids

    # Insert or update records
    for record in new_data:
        record_id = record['id']
        name = record.get('name', None)  # Required field
        template = record.get('template', None)  # Required field
        tags = record.get('tags', [])  # Get tags list (default to empty list)

        if only_missing and record_id in existing_ids:
            continue
        if record_id in existing_ids:
            # Update existing record using id
            update_query = f"""
            UPDATE {table_name} 
            SET name = ?, template = ?
            WHERE id = ?;
            """
            cursor.execute(update_query, (name, template, record_id))

            # Delete existing tags before inserting new ones
            cursor.execute(f"DELETE FROM {tag_table_name} WHERE prompt_id = ?", (record_id,))
        else:
            # Insert new record
            insert_query = f"""
            INSERT INTO {table_name} (id, name, template)
            VALUES (?, ?, ?);
            """
            cursor.execute(insert_query, (record_id, name, template))

        # Insert tags into prompt_tags table
        for tag in tags:
            tag_insert_query = f"""
            INSERT INTO {tag_table_name} (prompt_id, tag)
            VALUES (?, ?);
            """
            cursor.execute(tag_insert_query, (record_id, tag))

    # Automatically delete obsolete records and their tags
    if ids_to_remove and not only_missing:
        cursor.execute(f"DELETE FROM {table_name} WHERE id IN ({','.join(['?']*len(ids_to_remove))})", list(ids_to_remove))
        cursor.execute(f"DELETE FROM {tag_table_name} WHERE prompt_id IN ({','.join(['?']*len(ids_to_remove))})", list(ids_to_remove))
        print(f"Deleted {len(ids_to_remove)} outdated records and related tags.")

    # Commit changes and close connection
    conn.commit()
    conn.close()
    return len(new_ids - existing_ids)


# Main function
def main():

    sync_prompts_table("")
    result = "Prompt data has been successfully loaded into the SQLite database."
    print(result)
    return result
if __name__ == '__main__':
    main()
