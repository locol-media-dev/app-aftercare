import sqlite3
import json
from datetime import datetime
from typing import List,Optional
from db_manager import get_db_connection
from sql_identifiers import quote_identifier

def save_project_data(project_id: str, survey_type: str, survey_data: dict, question_set: str = None):
    """
    Save survey data for a specific project.

    Parameters:
        project_id (str): The ID of the project
        survey_type (str): Type of survey (e.g., "project_survey", "business_survey")
        survey_data (dict): The survey response data
        question_set (str, optional): The question set name for the project

    Returns:
        dict: Success status and message
    """
    current_datetime = datetime.now().isoformat()
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        
        # Insert or update project data
        cursor.execute("""
            INSERT OR REPLACE INTO project_data
            (id, survey_type, survey_data, question_set, update_datetime, create_datetime)
            VALUES (?, ?, ?, ?, ?,
                COALESCE((SELECT create_datetime FROM project_data WHERE id = ?), ?))
        """, (
            project_id,
            survey_type,
            json.dumps(survey_data),
            question_set,
            current_datetime,
            project_id,
            current_datetime
        ))
        
        conn.commit()
        print(f"Saved project data for project_id: {project_id}, survey_type: {survey_type}")
        return {"success": True, "message": "Project data saved successfully"}
        
    except sqlite3.Error as e:
        print(f"Error saving project data: {e}")
        return {"success": False, "message": f"Database error: {e}"}
    except Exception as e:
        print(f"Unexpected error saving project data: {e}")
        return {"success": False, "message": f"Unexpected error: {e}"}
    finally:
        if conn:
            conn.close()

def get_project_data(project_id: str):
    """
    Retrieve survey data for a specific project.
    
    Parameters:
        project_id (str): The ID of the project to retrieve
    
    Returns:
        dict: Project data including survey responses, or empty dict if not found
    """
    try:
        conn = get_db_connection()
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT id, survey_type, survey_data, question_set, create_datetime, update_datetime
            FROM project_data
            WHERE id = ?
        """, (project_id,))
        
        row = cursor.fetchone()
        if row:
            project_data = dict(row)
            # Parse JSON survey data
            if project_data["survey_data"]:
                try:
                    project_data["survey_data"] = json.loads(project_data["survey_data"])
                except json.JSONDecodeError:
                    project_data["survey_data"] = {}
            else:
                project_data["survey_data"] = {}
            
            print(f"Retrieved project data for project_id: {project_id}")
            return project_data
        else:
            print(f"No project found with id: {project_id}")
            return {}
            
    except sqlite3.Error as e:
        print(f"Error retrieving project data: {e}")
        return {}
    except Exception as e:
        print(f"Unexpected error retrieving project data: {e}")
        return {}
    finally:
        if conn:
            conn.close()
