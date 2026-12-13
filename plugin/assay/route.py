"""Intent detection for the orchestrator: what does the user want to do with which key?"""
from __future__ import annotations

import re

from assay.trackers.keys import KeyContext

# Assay's own test, story-analysis, ... keys; they are never tracker keys.
_ASSAY_KEY = re.compile(r"\b[A-Z][A-Z0-9]{1,15}-[TASPEB]\d+\b")

# Order matters: more specific phrases first; first match wins.
INTENTS: list[tuple[str, list[str]]] = [
    # Only a request to open Assay's own UI: "ui" ends the request ("ui tests", "ui bugs" are ordinary QA work).
    ("ui", [r"\b(?:open|start|launch|show)(?: me)? (?:the )?(?:assay )?(?:local |web )?ui(?: page)?"
            r"(?: for [\w-]+)?(?: in (?:the|a|my) browser)?(?: please)?[\s.!?]*$",
            r"^\s*assay ui\s*$",
            r"\b(?:show|open|see|browse)(?: me)? (?:all )?(?:my |the )?tests? in (?:the|a|my) browser\b"]),
    ("report", [r"\b(?:show|open)(?: me)? the (?:report|results? page)\b", r"^\s*report for\b",
                r"\breport (?:for|of) (?:the )?(?:area|story|test|run)\b"]),
    ("reset_exploration", [r"\bforget (?:everything|all|what)\b", r"\bforget the exploration\b",
                           r"\bstart (?:again )?from scratch\b", r"\breset (?:the )?(?:exploration|app map)\b"]),
    ("knowledge", [r"\bload (?:help )?docs?\b", r"\bingest\b", r"\badd documentation\b", r"\binterview\b",
                   r"\bimport (?:the )?kb\b", r"\bknowledge\b",
                   r"\b(?:import|load|add|ingest|bring in|read in)\b.*\b(?:checklists?|docs?|documentation|"
                   r"articles?|user guides?|help pages?|manuals?)\b"]),
    ("design_from_exploration", [r"\b(?:create|design|write) tests? (?:from|based on) (?:the )?exploration\b",
                                 r"\btests? from (?:the )?exploration\b"]),
    # A verdict on one pull request (safe to merge without manual QA?), drafted as a PR comment.
    ("pr_check", [r"\b(?:check|review|verify|assess|analy[sz]e)\b[^.?!]{0,30}\b(?:pr|pull request|merge request|mr)\b",
                  r"\b(?:pr|pull request)\b[^.?!]{0,30}\b(?:ready|safe) to merge\b",
                  r"\bgithub\.com/[\w.-]+/[\w.-]+/pull/\d+",
                  r"\bdev\.azure\.com/\S+/_git/\S+/pullrequest/\d+",
                  r"\.visualstudio\.com/\S+/_git/\S+/pullrequest/\d+",
                  r"/-/merge_requests/\d+",
                  r"^[^\s/!#]+(?:/[^\s/!#]+)+!\d+$",
                  r"\b(?:check|review|verify|assess|analy[sz]e)\b[^!?]{0,30}?(?<!\S)[^\s/!#]+(?:/[^\s/!#]+)+!\d+"]),
    ("review_tests", [r"\breview tests?\b", r"\bqa review\b"]),
    ("design_tests", [r"\bcreate tests?\b", r"\bdesign tests?\b", r"\btest design\b", r"\bwrite tests?\b"]),
    ("tech_analysis", [r"\bacceptance criteria\b.*\b(?:branch|code|pr|pull request|diff|merge request)\b",
                       r"\bacs?\b.*\b(?:met|implemented|covered)\b.*\b(?:branch|code|pr|pull request|diff)\b",
                       r"\bimpact analysis\b", r"\btech(?:nical)? analysis\b", r"\bwhat does the code\b",
                       r"\bcode truth\b", r"\bhow does the code\b"]),
    ("bug_triage", [r"\btriage\b", r"\b(?:report|file|raise|log) (?:a |the )?bugs?\b", r"\bcreate (?:a )?bug\b"]),
    ("automation_handoff", [r"\bautomate\b", r"\bautomation\b", r"\bhand ?off\b"]),
    ("explore_and_test", [r"\bexplore and test\b", r"\btest (?:the )?existing\b", r"^\s*test (?:the )?app\b",
                          r"^\s*test the .+? (?:feature|area|function|page|pages|flow)s?\b", r"\bcover (?:the )?.+? (?:feature|function|area)\b",
                          r"\bcover .+ with tests\b"]),
    ("survey", [r"\bexplore the (?:whole )?app\b", r"\bexplore the .+ area\b", r"\bmap (?:the )?app\b", r"\blearn (?:the )?app\b",
                r"\blearn the .+ area\b", r"\bsurvey\b"]),
    ("execute", [r"\brun tests?\b", r"\brun (?:the )?[\w ]{0,40}?\b(?:plan|set)\b",
                r"\brun\b.*\b[a-z][a-z0-9]{1,15}-[spe]\d+\b", r"\bexecute\b", r"\bre-?run\b", r"\bretest\b"]),
    ("explore", [r"\bexplore\b", r"\bcrawl\b", r"\blook around\b"]),
    ("reanalyse", [r"\bre-?analy[sz]e\b", r"\bupdate analysis\b", r"\bstory (?:was )?(?:changed|updated)\b"]),
    ("groom", [r"\bgroom(?:ing)?\b", r"\brefine(?:ment)?\b"]),
    ("analyse", [r"\banaly[sz]e\b", r"\banalysis\b"]),
]
MODE_BY_INTENT = {"groom": "grooming", "analyse": "analysis", "reanalyse": "analysis", "design_tests": "analysis"}


def _prompt_context(active) -> KeyContext:
    """How a prompt's keys are read: with the active project's remembered default repository and tracker URL (a file
    read, no database). Never raises: any trouble gives the bare context."""
    try:
        found = active.entry() or {}
        return KeyContext(kind="prompt", default_repo=found.get("default_repo") or None,
                          base_url=found.get("base_url") or None)
    except Exception:  # noqa: BLE001
        return KeyContext(kind="prompt")


def _find_keys(text: str) -> list[str]:
    """Assay keys and the active tracker's keys, in text order (repeats kept)."""
    found = [(m.start(), m.group()) for m in _ASSAY_KEY.finditer(text)]
    try:
        from assay.trackers import active

        found += [(m.start, m.key) for m in active.active_format().find(text, _prompt_context(active))]
    except Exception:  # noqa: BLE001  routing must never fail because of a tracker format
        from assay.trackers import DEFAULT_KEYS

        found += [(m.start, m.key) for m in DEFAULT_KEYS.find(text, KeyContext(kind="prompt"))]
    keys: list[str] = []
    seen: set[int] = set()
    for start, key in sorted(found, key=lambda f: f[0]):
        if start not in seen:  # one occurrence found by both sources; repeated keys stay
            seen.add(start)
            keys.append(key)
    return keys


def route(message: str) -> dict:
    text = (message or "").strip()
    keys = _find_keys(text)
    result = {"intent": "ambiguous", "mode": None, "key": keys[0] if keys else None, "keys": keys}
    lowered = text.lower()
    for intent, patterns in INTENTS:
        if intent in ("survey", "explore_and_test", "design_from_exploration") and keys:
            continue  # a story key means story work, not story-less exploration
        if any(re.search(p, lowered) for p in patterns):
            if intent == "design_tests" and not keys:
                intent = "design_from_exploration"  # no story: design from what exploration found
            result["intent"] = intent
            result["mode"] = MODE_BY_INTENT.get(intent)
            return result
    if keys and len(text.split()) <= 2:
        result["intent"] = "auto_route"
    return result
