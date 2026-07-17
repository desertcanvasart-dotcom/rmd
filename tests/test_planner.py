from app.planner import build_analysis_plan, task_for_step


TASKS = [
    {"key": "profit", "label": "Profitability", "question": "Which package produced the highest net profit?"},
    {"key": "channel", "label": "Channel performance", "question": "Which lead source should I focus on?"},
    {"key": "risk", "label": "Cancellation risk", "question": "What is the cancellation rate?"},
]


def test_planner_ranks_matching_allowlisted_questions_and_preflights_steps():
    def runner(question):
        if "cancellation" in question:
            return {"result": None, "interpretation": {"supported": False}, "clarification": "Map booking status."}
        return {"result": {"rows": [[1]]}, "interpretation": {}, "clarification": None}

    plan = build_analysis_plan("travel", "Where are we losing profit and money?", TASKS, runner, 3)

    assert plan["control"] == "allowlisted_verified_questions_only"
    assert plan["steps"][0]["step_id"] == "profit"
    assert plan["ready"] == 2
    assert plan["blocked"] == 1
    assert plan["steps"][-1]["reason"] == "Map booking status."


def test_planner_caps_steps_and_rejects_unknown_step_lookup():
    runner = lambda question: {"result": {"rows": [[question]]}, "interpretation": {}}
    plan = build_analysis_plan("travel", "", TASKS, runner, 20)

    assert [step["step_id"] for step in plan["steps"]] == ["profit", "channel", "risk"]
    assert task_for_step(TASKS, "channel")["question"].startswith("Which lead source")
    assert task_for_step(TASKS, "not-allowed") is None
