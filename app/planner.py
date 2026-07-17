from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any


CONCEPTS = {
    "profit": ("profit", "profitability", "margin", "money", "commercial value"),
    "revenue": ("revenue", "sales", "income", "growth", "value"),
    "cash": ("cash", "collection", "receivable", "payment", "liquidity", "working capital"),
    "cost": ("cost", "spend", "expense", "budget", "leakage", "discount"),
    "customer": ("customer", "client", "guest", "loyalty", "repeat", "retention"),
    "risk": ("risk", "weak", "worst", "decline", "loss", "lost", "cancel", "overdue", "dormant", "failure"),
    "conversion": ("conversion", "funnel", "lead", "booking", "win rate"),
    "quality": ("quality", "rating", "satisfaction", "review", "response", "resolution", "reliability"),
    "capacity": ("capacity", "utilization", "availability", "inventory", "headcount", "workforce"),
    "source": ("source", "channel", "campaign", "acquisition", "supplier"),
    "trend": ("trend", "change", "over time", "monthly", "growth", "decline"),
}

STOPWORDS = {
    "a", "about", "an", "and", "are", "by", "do", "for", "how", "i", "in", "is",
    "it", "me", "my", "of", "on", "our", "should", "the", "to", "we", "what",
    "where", "which", "why", "with",
}


def _normalized(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _tokens(text: str) -> set[str]:
    return {token for token in _normalized(text).split() if token not in STOPWORDS and len(token) > 2}


def _concepts(text: str) -> set[str]:
    normalized = _normalized(text)
    return {
        concept for concept, phrases in CONCEPTS.items()
        if any(_normalized(phrase) in normalized for phrase in phrases)
    }


def _score(objective: str, task: dict[str, str], index: int) -> tuple[int, int]:
    if not objective.strip():
        return 0, -index
    task_text = " ".join((task["key"], task["label"], task["question"]))
    token_score = len(_tokens(objective) & _tokens(task_text))
    concept_score = len(_concepts(objective) & _concepts(task_text))
    return concept_score * 10 + token_score * 2, -index


def build_analysis_plan(
    mode: str,
    objective: str,
    tasks: list[dict[str, str]],
    runner: Callable[[str], dict[str, Any]],
    limit: int = 4,
) -> dict[str, Any]:
    """Rank and preflight allowlisted questions without generating executable code."""
    limit = max(1, min(int(limit), 6))
    ranked = sorted(enumerate(tasks), key=lambda pair: _score(objective, pair[1], pair[0]), reverse=True)
    selected = ranked[:limit]
    steps = []
    for position, (source_index, task) in enumerate(selected, start=1):
        payload = runner(task["question"])
        interpretation = payload.get("interpretation") or {}
        ready = interpretation.get("supported") is not False and payload.get("result") is not None
        score = _score(objective, task, source_index)[0]
        steps.append({
            "position": position,
            "step_id": task["key"],
            "title": task["label"],
            "question": task["question"],
            "question_family": task["key"],
            "status": "ready" if ready else "blocked",
            "reason": (
                "Matches the stated objective and can be calculated from the current mapped fields."
                if ready and score > 0 else
                "Provides a baseline diagnostic and can be calculated from the current mapped fields."
                if ready else
                payload.get("clarification") or "The current mapping does not provide the required fields."
            ),
        })
    ready_count = sum(step["status"] == "ready" for step in steps)
    return {
        "mode": mode,
        "objective": objective.strip() or "General diagnostic review",
        "control": "allowlisted_verified_questions_only",
        "ready": ready_count,
        "blocked": len(steps) - ready_count,
        "steps": steps,
    }


def task_for_step(tasks: list[dict[str, str]], step_id: str) -> dict[str, str] | None:
    return next((task for task in tasks if task["key"] == step_id), None)
