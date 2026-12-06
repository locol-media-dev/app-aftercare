"""The survey question sets, as BackEnd sees them (CORE-37, CORE-38).

Until the MCP interface only Web read Web/question-sets/*.yaml; BackEnd stored a project's
question-set *name* and nothing else. An assistant needs the questions themselves, so
this reads the same directory: AFTERCARE_QUESTION_SETS_LOCATION, defaulting to where the
image (and a checkout) puts it, ../Web/question-sets relative to BackEnd/. In k8s the
ConfigMap is mounted over that directory in the one container both processes share, so
no second mount is needed.

The format is Web's: a few top-level keys (name, page_configs_file, project_survey,
additional_instructions, and the optional description) and, otherwise, one mapping per
page (a "section") of question_id -> {question, help, type, options, required,
conditional_on, channels}. Pages are taken in the YAML's order; their titles come from
the page_configs_file next to it. A question with no type is free text, as Web renders
it.

Files are only ever chosen by listing the directory and matching a set's `name`, never
by a path from a request, and every read is confined to the directory (safe_paths).

The blank/required rules are Web's (surveyRequired.py): empty strings, empty lists and a
selectbox's "Select ..." placeholder count as unanswered.
"""

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import yaml
from fastapi import HTTPException

from safe_paths import resolve_within

BUSINESS_FILE = "business_survey_questions.yaml"
# The App survey (CORE-56). Not a project set (project_survey: false); apps.py uses it.
APP_FILE = "app_survey.yaml"
RESERVED_KEYS = {"name", "page_configs_file", "project_survey", "additional_instructions", "description"}
MAX_TEXT_ANSWER = 5000

TYPE_NAMES = {"text_input": "text", "text_area": "long_text", "selectbox": "select",
              "multiselect": "multiselect"}


def directory() -> str:
    configured = os.environ.get("AFTERCARE_QUESTION_SETS_LOCATION", "").strip()
    if configured:
        return configured
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "Web", "question-sets")


def _read(filename: str) -> dict:
    path = resolve_within(directory(), filename)
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if isinstance(data, dict) else {}


@dataclass
class Question:
    id: str
    question: str
    help: str
    type: str
    required: bool
    options: List[str] = field(default_factory=list)
    conditional_on: Optional[dict] = None
    # What the brainstorm sends the LLM in place of the question text, when set.
    llm_prompt: str = ""
    page_key: str = ""
    # A finder Web may offer beside a text answer. Only "folders" exists: the App survey's
    # folder path, browsed through the app-scanner plugins (CORE-70). Empty for none.
    browse: str = ""

    def as_dict(self, answer=None) -> dict:
        out = {"question_id": self.id, "question": self.question, "help": self.help,
               "type": self.type, "required": self.required}
        if self.options:
            out["options"] = self.options
        if self.conditional_on:
            out["only_if"] = self.conditional_on
        out["answer"] = answer
        return out


@dataclass
class Page:
    key: str
    title: str
    description: str
    questions: List[Question]


@dataclass
class QuestionSet:
    name: str
    filename: str
    description: str
    pages: List[Page]

    def question(self, question_id: str) -> Optional[Question]:
        for page in self.pages:
            for q in page.questions:
                if q.id == question_id:
                    return q
        return None


def _question(qid: str, raw: dict, page_key: str = "") -> Question:
    if raw.get("channels"):
        qtype = "channels"
    else:
        qtype = TYPE_NAMES.get(raw.get("type") or "text_area", "long_text")
    options = [str(o) for o in (raw.get("options") or [])]
    return Question(id=qid, question=str(raw.get("question", qid)), help=str(raw.get("help", "")),
                    type=qtype, required=bool(raw.get("required")), options=options,
                    conditional_on=raw.get("conditional_on") if isinstance(raw.get("conditional_on"), dict) else None,
                    llm_prompt=str(raw.get("llm_prompt", "")), page_key=page_key,
                    browse="folders" if raw.get("browse") == "folders" else "")


def _build(filename: str, data: dict) -> QuestionSet:
    page_configs = {}
    if data.get("page_configs_file"):
        try:
            page_configs = _read(str(data["page_configs_file"]))
        except (OSError, ValueError, yaml.YAMLError):
            page_configs = {}
    pages = []
    for key, section in data.items():
        if key in RESERVED_KEYS or not isinstance(section, dict):
            continue
        questions = [_question(str(qid), raw, key) for qid, raw in section.items() if isinstance(raw, dict)]
        if not questions:
            continue
        config = page_configs.get(key) if isinstance(page_configs.get(key), dict) else {}
        pages.append(Page(key=key, title=str(config.get("title", key)),
                          description=str(config.get("description", "")), questions=questions))
    return QuestionSet(name=str(data.get("name", filename)), filename=filename,
                       description=str(data.get("description", "")), pages=pages)


def _yaml_files() -> List[str]:
    try:
        names = sorted(os.listdir(directory()))
    except OSError:
        return []
    return [n for n in names if n.endswith((".yaml", ".yml"))]


def list_sets() -> List[dict]:
    """The project question sets: name and purpose. Business survey and page configs excluded."""
    out = []
    for filename in _yaml_files():
        try:
            data = _read(filename)
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if "name" not in data or data.get("project_survey", True) is False:
            continue
        out.append({"name": str(data["name"]), "description": str(data.get("description", "")),
                    "filename": filename})
    return out


def load_set(name: str) -> QuestionSet:
    """A project question set by its `name`, or a 404 naming the tool to list them."""
    for entry in list_sets():
        if entry["name"] == name:
            return _build(entry["filename"], _read(entry["filename"]))
    raise HTTPException(status_code=404,
                        detail=f"No question set called '{name}'. Use list_question_sets.")


def business_set() -> QuestionSet:
    return _build(BUSINESS_FILE, _read(BUSINESS_FILE))


def app_set() -> QuestionSet:
    """The App survey My Apps asks (CORE-56)."""
    return _build(APP_FILE, _read(APP_FILE))


# ---- answers ---------------------------------------------------------------

def is_blank(value) -> bool:
    """Web's surveyRequired.is_blank: empty, whitespace, [] or a "Select ..." placeholder."""
    if not value:
        return True
    if isinstance(value, str):
        return not value.strip() or "Select" in value
    if isinstance(value, list):
        return not value
    return False


def condition_holds(cond: Optional[dict], answers: dict) -> bool:
    """Whether a question's conditional_on is met. `value` may be one value or a list of
    them (CORE-56: "Both" shows the local and the public address questions alike)."""
    if not cond:
        return True
    wanted = cond.get("value")
    actual = answers.get(cond.get("field"))
    if isinstance(wanted, list):
        return actual in wanted
    return actual == wanted


def _applies(question: Question, answers: dict) -> bool:
    return condition_holds(question.conditional_on, answers)


def unanswered(qset: QuestionSet, answers: dict) -> Dict[str, List[str]]:
    """{page title: [question text]} of required questions still blank."""
    out = {}
    for page in qset.pages:
        missing = [q.question for q in page.questions
                   if q.required and _applies(q, answers) and is_blank(answers.get(q.id))]
        if missing:
            out[page.title] = missing
    return out


def pages_with_answers(qset: QuestionSet, answers: dict) -> List[dict]:
    return [{"page": index + 1, "title": page.title, "description": page.description,
             "questions": [q.as_dict(answers.get(q.id)) for q in page.questions]}
            for index, page in enumerate(qset.pages)]


def validate(qset: QuestionSet, answers: dict, channel_names: Optional[List[str]] = None
             ) -> Tuple[dict, List[str]]:
    """(clean answers, problems). Any problem means the caller saves nothing."""
    clean, problems = {}, []
    if not isinstance(answers, dict) or not answers:
        return {}, ["Give at least one answer, as {question_id: value}."]
    for qid, value in answers.items():
        question = qset.question(qid)
        if question is None:
            problems.append(f"'{qid}' isn't a question in {qset.name}.")
            continue
        if question.type in ("text", "long_text"):
            if not isinstance(value, str):
                problems.append(f"'{qid}' needs text.")
            elif len(value) > MAX_TEXT_ANSWER:
                problems.append(f"'{qid}': that answer is too long for one question. "
                                f"Keep it under {MAX_TEXT_ANSWER:,} characters.")
            else:
                clean[qid] = value
        elif question.type == "select":
            choices = [o for o in question.options if not is_blank(o)]
            if value not in choices:
                problems.append(f"'{qid}' must be one of: {', '.join(choices)}.")
            else:
                clean[qid] = value
        elif question.type == "multiselect":
            if not isinstance(value, list) or any(v not in question.options for v in value):
                problems.append(f"'{qid}' must be a list drawn from: {', '.join(question.options)}.")
            else:
                clean[qid] = value
        elif question.type == "channels":
            names = channel_names or []
            by_lower = {n.lower(): n for n in names}
            if not isinstance(value, list) or any(not isinstance(v, str) or v.lower() not in by_lower for v in value):
                problems.append(f"'{qid}' must be a list of your enabled channels: {', '.join(names)}.")
            else:
                clean[qid] = [by_lower[v.lower()] for v in value]
    return clean, problems


# ---- the business survey, for the read tools ---------------------------------

def business_unanswered(answers: dict) -> Dict[str, List[str]]:
    return unanswered(business_set(), answers)


def business_pages(answers: dict) -> List[dict]:
    return pages_with_answers(business_set(), answers)
