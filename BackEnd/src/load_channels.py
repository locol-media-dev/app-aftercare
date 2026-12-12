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

def sync_channel_table(db_path, yaml_dir=None, only_missing=False):
    """
    Syncs the 'channel' table and its related 'channel_tags' table in SQLite with data from multiple YAML files.
    - Updates existing records
    - Inserts new records
    - Deletes obsolete records
    - Updates/deletes related tags in 'channel_tags'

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
    table_name = quote_identifier("channels")
    tag_table_name = quote_identifier("channel_tags")

    # Load new records from all YAML files
    from channels import CHANNEL_FIELDS, encode_content_types
    new_data = _seed_records('channels', yaml_dir)

    # These syncs delete rows missing from the seed, so an empty seed (a missing or
    # unreadable config directory) must never be applied.
    if not new_data:
        print("Channels seed is empty or missing, skipping sync")
        conn.close()
        return 0
    known = {"id", "name", "tags", *CHANNEL_FIELDS}
    for record in new_data:
        unknown = set(record) - known
        if unknown:
            print(f"Channel '{record.get('id')}': ignoring unknown fields {sorted(unknown)}")

    # Get existing records (id) from the database
    cursor.execute(f"SELECT id FROM {table_name}")
    existing_ids = {row[0] for row in cursor.fetchall()}  # Set of existing channel IDs

    # Extract ids from new dataset
    new_ids = {record['id'] for record in new_data}

    # Identify records to be removed (present in DB but not in new data)
    ids_to_remove = existing_ids - new_ids

    # Insert or update records
    for record in new_data:
        record_id = record['id']
        name = record.get('name', None)  # Required field
        tags = record.get('tags', [])  # Get tags list (default to empty list)
        fields = (
            record.get('description'),
            encode_content_types(record.get('content_types')),
            record.get('guidance'),
            record.get('max_length'),
            0 if record.get('enabled') is False else 1,
        )

        if only_missing and record_id in existing_ids:
            continue
        if record_id in existing_ids:
            # Update existing record using id
            update_query = f"""
            UPDATE {table_name}
            SET name = ?, description = ?, content_types = ?, guidance = ?,
                max_length = ?, enabled = ?
            WHERE id = ?;
            """
            cursor.execute(update_query, (name, *fields, record_id))

            # Delete existing tags before inserting new ones
            cursor.execute(f"DELETE FROM {tag_table_name} WHERE channel_id = ?", (record_id,))
        else:
            # Insert new record
            insert_query = f"""
            INSERT INTO {table_name}
                (id, name, description, content_types, guidance, max_length, enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """
            cursor.execute(insert_query, (record_id, name, *fields))

        # Insert tags into channel_tags table
        for tag in tags:
            tag_insert_query = f"""
            INSERT INTO {tag_table_name} (channel_id, tag)
            VALUES (?, ?);
            """
            cursor.execute(tag_insert_query, (record_id, tag))

    # Automatically delete obsolete records and their tags
    if ids_to_remove and not only_missing:
        cursor.execute(f"DELETE FROM {table_name} WHERE id IN ({','.join(['?']*len(ids_to_remove))})", list(ids_to_remove))
        cursor.execute(f"DELETE FROM {tag_table_name} WHERE channel_id IN ({','.join(['?']*len(ids_to_remove))})", list(ids_to_remove))
        print(f"Deleted {len(ids_to_remove)} outdated records and related tags.")

    # Commit changes and close connection
    conn.commit()
    conn.close()
    return len(new_ids - existing_ids)


# Main function
def main():
    sync_channel_table("")
    result = "Channel data has been successfully loaded into the SQLite database."
    print(result)
    return result

if __name__ == '__main__':
    main()
