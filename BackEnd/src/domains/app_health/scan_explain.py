"""Plain-words explanations of scans, written by the user's own AI model.

- explain_run()     "What happened" for one finished run (CORE-63). Saved with the run
                    the first time it's made; ↻ Ask again replaces it.
- explain_finding() "💡 Explain this" for one finding, with a prompt for the user's
                    builder (CORE-60). Not saved.

Both are one LLM call with a fixed template, not a tool-using agent: scanner output,
finding titles and scanned-site text are untrusted, so the worst a hostile string can
do is mislead the explanation. Nothing it says can make anything happen.

What goes to the model, and nothing else:
- the app's language, framework, kind and builder (never its name or description);
- the scanner's catalogue text and the run's options, status, message, steps, counts;
- up to MAX_FINDINGS findings: severity, title, rule, a file *name* (no folders) and the
  first 200 characters of the scanner's fix advice (CORE-69);
- the last OUTPUT_TAIL bytes of output;
- what changed since the previous successful run (CORE-71): the counts, its date, whether
  its settings or scanner version differed, whether either run was cut short, and up to
  MAX_GONE findings it had that this run didn't (same fields as above, no fix text).
  Findings are tagged [new] or [there last time] and listed new first.

Before anything is sent, redact() replaces the app's own folder path and addresses (as
typed, and as a scanner container sees them: /src, /roots/N, host.docker.internal)
with ‹your code folder› / ‹your app's address›, and scan_output.mask() hides common key
shapes once more. Redaction is literal and case-insensitive, with \\ and / alike. It's
a best effort: a scanner that prints a path in some other form can still pass it to the
user's own chosen model, the same model that already reads their surveys and drafts.

The templates are config files (config/default/scanPrompts/*.yaml), not rows in the
user's `prompts` table: a non-platform tag there marks an editor template (CORE-28), and
these must never appear in the Content Editor or draft a post.
"""

import os
import re
from functools import lru_cache
from typing import List, Optional

import yaml
from fastapi import HTTPException

MAX_FINDINGS = 50
MAX_GONE = 10          # findings the previous run had and this one didn't (CORE-71)
OUTPUT_TAIL = 8 * 1024
# Room for What happened's paste-ready prompt as well as its explanation: a cut answer
# loses the end of the <pre> block, which is the part meant to be copied.
ANSWER_LIMIT = 8000
# Where What happened's paste block goes when the app's builder isn't one the
# explain-finding template names (or wasn't said).
ANY_AGENT = "the AI coding agent you build with (for example Claude Code, Cursor or Lovable)"
CODE_FOLDER = "‹your code folder›"
APP_ADDRESS = "‹your app's address›"

NO_LLM = ("Choose an AI model in Config Manager (Settings and Tools → ⚙️ Config Manager → 🤖 LLMs) "
          "for a fuller explanation.")
LLM_FAILED = "The AI model didn't answer this time. Try again in a moment, or check it in Config Manager."
NOT_FINISHED = "This check is still running. We'll explain the results when it finishes."
NOT_EXPLAINED = "This check didn't start, so there's nothing to explain. Its message says why."


# ---- templates -------------------------------------------------------------------

def _prompts_dir() -> str:
    location = os.environ.get("AFTERCARE_CONFIG_LOCATION", "./config")
    return os.path.join(location, "default", "scanPrompts")


@lru_cache(maxsize=4)
def load_prompt(name: str) -> dict:
    with open(os.path.join(_prompts_dir(), f"{name}.yaml"), encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data.get("template"), str) or not isinstance(data.get("system"), str):
        raise ValueError(f"scan prompt {name} needs `system` and `template`")
    return data


class _Blank(dict):
    def __missing__(self, key):
        return ""


def fill(template: str, values: dict) -> str:
    # format_map only parses the template's own braces; values go in as they are.
    return template.format_map(_Blank(values))


# ---- what leaves core ------------------------------------------------------------------

def _path_pattern(path: str) -> Optional["re.Pattern"]:
    path = (path or "").strip().rstrip("\\/")
    if len(path) < 3:
        return None
    pieces = re.split(r"[\\/]+", path)
    return re.compile(r"[\\/]+".join(re.escape(p) for p in pieces if p is not None), re.IGNORECASE)


def _url_variants(url: str) -> List[str]:
    url = (url or "").strip().rstrip("/")
    if not url:
        return []
    out = {url}
    match = re.match(r"^(https?://)([^/:]+)(:\d+)?(.*)$", url, re.IGNORECASE)
    if match:
        scheme, host, port, _rest = match.groups()
        port = port or ""
        out.add(f"{scheme}{host}{port}")
        if host.lower() in ("localhost", "127.0.0.1", "0.0.0.0"):
            out.add(f"{scheme}host.docker.internal{port}")
            out.add(f"host.docker.internal{port}")
        if host.lower() not in ("localhost", "127.0.0.1", "0.0.0.0") and "." in host:
            out.add(host)
    return sorted(out, key=len, reverse=True)  # longest first, so a URL wins over its host


# Inside a scan container the code is at /src and allowed roots at /roots/N (PERS-02).
# Only at the start of a path: "app/src/x.js" is the user's own relative path.
_CONTAINER_PATHS = re.compile(r"(?<![\w.\-/›])/(?:src|roots/\d+)(?=[/\s:'\"]|$)")


def redact(text: str, target: Optional[dict]) -> str:
    """Replace the app's own folder and addresses with placeholders (best effort)."""
    if not text:
        return ""
    target = target or {}
    code = (target.get("code") or {})
    if code.get("kind") == "local_path":
        pattern = _path_pattern(code.get("value", ""))
        if pattern:
            text = pattern.sub(CODE_FOLDER, text)
    elif code.get("kind") == "git_url":
        for variant in _url_variants(code.get("value", "")):
            text = re.sub(re.escape(variant), CODE_FOLDER, text, flags=re.IGNORECASE)
    urls = target.get("urls") or {}
    for url in (urls.get("local"), urls.get("public"), target.get("api_spec_url")):
        for variant in _url_variants(url or ""):
            text = re.sub(re.escape(variant), APP_ADDRESS, text, flags=re.IGNORECASE)
    return _CONTAINER_PATHS.sub(CODE_FOLDER, text)


def _safe(text: str, target: Optional[dict], limit: int = 2000) -> str:
    from domains.app_health import scan_output
    return scan_output.mask(redact(str(text or ""), target))[:limit]


def _file_name(location: str) -> str:
    """A finding's location as a file name only: "package-lock.json:12" from any folder."""
    location = (location or "").strip()
    if "://" in location:
        return APP_ADDRESS
    head = re.split(r"\s+\(\d+ places\)$", location)[0]
    name = re.split(r"[\\/]", head)[-1]
    return name or "(no file)"


def app_facts(answers: Optional[dict]) -> str:
    from domains.app_health import apps
    import question_sets
    answers = answers or {}
    builder = answers.get("builder") or ""
    if question_sets.is_blank(builder):
        builder = ""
    kind = apps.build_target(answers).get("app_kind", "unknown")
    lines = [f"Built with: {', '.join(answers.get('built_with') or []) or 'not said'}",
             f"Framework: {answers.get('framework') or 'not said'}",
             f"Kind of app: {kind}",
             f"Made with: {builder or 'not said'}"]
    return "\n".join(lines)


def run_inputs(run: dict, scanner: Optional[dict], answers: Optional[dict], output: str) -> dict:
    """The template values for explain_run. Pure, so tests can pin exactly what's sent."""
    from domains.app_health import apps
    from domains.app_health import scan_wording
    target = apps.build_target(answers or {})
    scanner = scanner or {}
    comparison = run.get("comparison")
    findings = run.get("findings") or []
    if comparison:
        # New first, so the 50 cap drops old findings before new ones (CORE-71). Each
        # half keeps the worst-first order the run was stored in.
        findings = [f for f in findings if f.get("new")] + [f for f in findings if not f.get("new")]
    findings = findings[:MAX_FINDINGS]

    def line(f: dict, tag: str = "", with_fix: bool = True) -> str:
        return (f"- {tag}[{scan_wording.GROUP_TITLES[scan_wording.SEVERITY_GROUP.get(f.get('severity'), 'minor')]}] "
                f"{_safe(f.get('title'), target, 200)} ({_safe(f.get('rule_id'), target, 100)}) "
                f"in {_safe(_file_name(f.get('location')), target, 120)}"
                # The scanner's own advice, short: what "Paste into your AI agent to fix"
                # tells the agent to change (CORE-69). Explain this sends up to 1000 of it.
                + (f" — fix: {_safe(f.get('fix'), target, 200)}" if with_fix and f.get("fix") else ""))

    def tag(f: dict) -> str:
        if not comparison:
            return ""
        return "[new] " if f.get("new") else "[there last time] "
    listed = "\n".join(line(f, tag(f)) for f in findings) or "(none)"
    gone = run.get("gone") or []
    gone_listed = "\n".join(line(f, with_fix=False) for f in gone[:MAX_GONE])
    if len(gone) > MAX_GONE:
        gone_listed += f"\n- and {len(gone) - MAX_GONE} more"
    tail = (output or "").encode("utf-8")[-OUTPUT_TAIL:].decode("utf-8", "ignore")
    options = _options_words(run.get("options"))
    steps = ", ".join(f"{s['label']} ({scan_wording.duration(s.get('seconds'))})"
                      for s in run.get("steps") or []) or "not reported"
    status_words = {"succeeded": "finished", "failed": "stopped before it finished",
                    "skipped": "didn't run", "cancelled": "was stopped"}
    return {
        "app_facts": app_facts(answers),
        "agent_place": _builder_place(answers) or ANY_AGENT,
        "scanner_name": _safe(scanner.get("name") or run.get("scanner"), target, 80),
        "scanner_summary": _safe(scanner.get("summary"), target, 300),
        "scanner_explanation": _safe(scanner.get("explanation"), target, 2000),
        "scanner_not_checked": _safe(scanner.get("not_checked"), target, 300),
        "options": _safe(options, target, 500),
        "status": status_words.get(run.get("status"), run.get("status") or ""),
        "message": _safe(run.get("message"), target, 600) or "(none)",
        "duration": scan_wording.duration(run.get("duration_seconds")) or "unknown",
        "steps": _safe(steps, target, 800),
        "counts": scan_wording.counts_phrase(run.get("summary")) or "none",
        "findings": listed,
        "comparison": _safe(comparison_text(run), target, 1500),
        "gone": gone_listed or "(none)",
        "output": _safe(tail, target, OUTPUT_TAIL + 512) or "(the check printed nothing)",
    }


def _options_words(options: Optional[dict]) -> str:
    return ", ".join(f"{k}: {v if not isinstance(v, list) else ', '.join(map(str, v))}"
                     for k, v in (options or {}).items()) or "the defaults"


def comparison_text(run: dict) -> str:
    """The {comparison} block: what changed since the previous successful run (CORE-71).

    Plain facts for the model: the baseline's date, the three counts, and anything that
    makes "new" or "gone" mean less than it seems (changed settings, an updated scanner,
    a run cut short). The template tells the model what to do with each.
    """
    from domains.app_health import scan_wording
    previous = run.get("previous")
    if not previous:
        return "There is no earlier finished check of this kind to compare with. Don't call anything new."
    when_ = scan_wording.short_date(previous.get("finished_at") or previous.get("created_at"))
    comparison = run.get("comparison")
    if not comparison:
        return (f"This run has no results to compare. The last check that finished, on {when_}, found "
                f"{previous.get('found') or 0} problems "
                f"({scan_wording.counts_phrase(previous.get('summary')) or 'none'}).")
    lines = [f"Compared with the last check that finished, on {when_}:",
             f"New since then: {comparison['new']}",
             f"Still there from then: {comparison['still']}"]
    if comparison.get("gone") is None:
        lines.append("No longer reported: unknown, because this run was cut short. "
                     "Don't say anything went away.")
    else:
        lines.append(f"No longer reported: {comparison['gone']}")
    mine, theirs = run.get("options"), previous.get("options")
    if mine is None or theirs is None:
        lines.append("Settings: not recorded for both checks, so it isn't known whether they changed.")
    elif mine == theirs:
        lines.append("Settings: the same both times.")
    else:
        changed = sorted(k for k in set(mine) | set(theirs) if mine.get(k) != theirs.get(k))
        lines.append("Settings changed between the two checks: " + "; ".join(
            f"{k} was {_options_words({k: theirs[k]}).split(': ', 1)[1] if k in theirs else 'not set'}, "
            f"now {_options_words({k: mine[k]}).split(': ', 1)[1] if k in mine else 'not set'}"
            for k in changed))
    if (run.get("scanner_version") or "") == (previous.get("scanner_version") or ""):
        lines.append("Scanner version: the same both times.")
    else:
        lines.append(f"Scanner version changed: was {previous.get('scanner_version') or 'unknown'}, "
                     f"now {run.get('scanner_version') or 'unknown'}.")
    if previous.get("truncated"):
        lines.append("The earlier check was cut short, so some 'new' problems may just not have fitted then.")
    return "\n".join(lines)


def _builder_place(answers: Optional[dict]) -> Optional[str]:
    """Where a paste-ready prompt goes for this app's builder ("Lovable's chat"), from the
    explain-finding template's builder list (seed data, so no builder name is in code).
    None for "By hand", no answer, or a builder the list doesn't name."""
    import question_sets
    builder = (answers or {}).get("builder") or ""
    if question_sets.is_blank(builder):
        return None
    return (load_prompt("explain-finding").get("builders") or {}).get(builder)


def finding_inputs(finding: dict, scanner: Optional[dict], answers: Optional[dict]) -> dict:
    """The template values for explain_finding (CORE-60): no app name, path or URL."""
    from domains.app_health import apps
    target = apps.build_target(answers or {})
    prompt = load_prompt("explain-finding")
    builder = (answers or {}).get("builder") or ""
    place = _builder_place(answers)
    looks_secret = bool(re.search(r"secret|key|token|password|credential", " ".join(
        str(finding.get(k) or "") for k in ("title", "rule_id")), re.IGNORECASE))
    location = finding.get("location") or ""
    where = _file_name(location) if "://" not in location else APP_ADDRESS
    return {
        "app_facts": app_facts(answers),
        "scanner_name": _safe((scanner or {}).get("name"), target, 80),
        "severity": finding.get("severity", ""),
        "title": _safe(finding.get("title"), target, 200),
        "location": _safe(where, target, 200),
        "rule_id": _safe(finding.get("rule_id"), target, 100),
        "fix": _safe(finding.get("fix"), target, 1000),
        "reference_url": finding.get("reference_url") or "(none)",
        "secret_rule": prompt.get("secret_rule", "") if looks_secret else "",
        "prompt_section": fill(prompt.get("prompt_section", ""), {"builder": builder, "builder_place": place})
        if place else "",
        "builder": builder if place else "",
    }


# ---- the model call -------------------------------------------------------------------

def _no_llm_configured(llm_row: dict) -> bool:
    return llm_row.get("APIstyle") != "plugin" and not (llm_row.get("model") or "").strip()


async def _ask(prompt_name: str, values: dict) -> dict:
    """{text, llm_label}. 409 no_llm when there's no model to ask; 502 when it failed."""
    from llm import LLM, get_llm
    from llm_selection import resolve_pipeline_llm_id
    from quill_html_to_delta import extract_html
    prompt = load_prompt(prompt_name)
    llm_id = resolve_pipeline_llm_id()
    try:
        row = get_llm(llm_id)
    except HTTPException:
        raise HTTPException(status_code=409, detail={"code": "no_llm", "message": NO_LLM})
    if _no_llm_configured(row):
        raise HTTPException(status_code=409, detail={"code": "no_llm", "message": NO_LLM})
    try:
        agent = LLM(llm_id, prompt["system"])   # request-scoped (§4.5), never cached
        result = await agent.invoke(fill(prompt["template"], values))
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, str) else LLM_FAILED
        raise HTTPException(status_code=502, detail={"code": "llm_failed", "message": detail})
    except Exception as e:  # provider errors, timeouts: say so plainly, never a 500 page
        print(f"[SCANS] explanation failed: {type(e).__name__}")
        raise HTTPException(status_code=502, detail={"code": "llm_failed", "message": LLM_FAILED})
    text = extract_html(str(result.output or ""))[:ANSWER_LIMIT]
    return {"text": text, "llm_label": str(row.get("name") or llm_id)[:80]}


# ---- the two explanations ---------------------------------------------------------------

async def explain_run(user_id: str, run_id: str, again: bool = False) -> dict:
    """What happened (CORE-63): the saved reading, or a new one (saved if it worked)."""
    from fastapi.concurrency import run_in_threadpool
    from domains.app_health import apps
    from domains.app_health import scans
    from domains.app_health import repository
    from plugins import app_scanner

    def load():
        conn = repository.connect()
        try:
            run = scans.run_with_findings(conn, run_id)
            output = scans.get_output(conn, run_id)
            conn.commit()
            return run, (output or {}).get("text", "")
        finally:
            conn.close()
    run, output = await run_in_threadpool(load)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    if run["status"] in scans.ACTIVE:
        raise HTTPException(status_code=409, detail={"code": "not_finished", "message": NOT_FINISHED})
    if run["status"] == scans.REFUSED:
        raise HTTPException(status_code=409, detail={"code": "not_started", "message": NOT_EXPLAINED})
    if run.get("explanation") and not again:
        return {**run["explanation"], "saved": True}

    conn = repository.connect()
    try:
        setting = scans.get_setting(conn, run["app_id"], run["scanner"])
    finally:
        conn.close()
    if run.get("options") is None:
        # Runs made before CORE-71 didn't record their options: the current ones are the
        # best guess, as they were for every run before.
        run["options"] = (setting or {}).get("options") or {}
    scanner = await run_in_threadpool(app_scanner.find_scanner, user_id, run["scanner"])
    answers = await run_in_threadpool(apps.get_answers, run["app_id"])
    answer = await _ask("explain-scan-run", run_inputs(run, scanner, answers, output))

    def save():
        conn = repository.connect()
        try:
            scans.save_explanation(conn, run_id, answer["text"], answer["llm_label"])
            conn.commit()
            return scans.get_explanation(conn, run_id)
        finally:
            conn.close()
    saved = await run_in_threadpool(save)
    return {**saved, "saved": True}


async def explain_finding(user_id: str, run_id: str, fingerprint: str) -> dict:
    """💡 Explain this (CORE-60). Regenerated on each click; not stored."""
    from fastapi.concurrency import run_in_threadpool
    from domains.app_health import apps
    from domains.app_health import scans
    from domains.app_health import repository
    from plugins import app_scanner

    def load():
        conn = repository.connect()
        try:
            run = scans.get_run(conn, run_id)
            findings = scans.findings_for(conn, run_id) if run else []
            conn.commit()
            return run, findings
        finally:
            conn.close()
    run, findings = await run_in_threadpool(load)
    finding = next((f for f in findings if f["fingerprint"] == fingerprint), None) if run else None
    if finding is None:
        raise HTTPException(status_code=404, detail="Finding not found.")
    scanner = await run_in_threadpool(app_scanner.find_scanner, user_id, run["scanner"])
    answers = await run_in_threadpool(apps.get_answers, run["app_id"])
    return await _ask("explain-finding", finding_inputs(finding, scanner, answers))
