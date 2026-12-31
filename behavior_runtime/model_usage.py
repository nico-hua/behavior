"""Aggregate completed model requests without conflating model calls and robot actions."""

TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens", "cache_hit_tokens")


def _empty():
    return dict.fromkeys(TOKEN_FIELDS, None) | {
        "calls": 0, "failed_calls": 0, "missing_usage_calls": 0, "duration_ms": 0, "total_tokens": 0,
        "usage_complete": True, "complete_total_tokens": 0, "coverage": None, "missing_reasons": {},
    }


def _add(summary, event):
    summary["calls"] += 1
    summary["failed_calls"] += event["status"] == "failed"
    summary["duration_ms"] += event["duration_ms"]
    if event.get("total_tokens") is None:
        summary["missing_usage_calls"] += 1
        reason = "request_failed" if event["status"] == "failed" else "provider_omitted_usage"
        reasons = summary["missing_reasons"]
        reasons[reason] = reasons.get(reason, 0) + 1
        if summary["calls"] == 1:
            summary["total_tokens"] = None
    for field in TOKEN_FIELDS:
        if event.get(field) is not None:
            summary[field] = (summary[field] or 0) + event[field]
    summary["usage_complete"] = not summary["missing_usage_calls"]
    summary["complete_total_tokens"] = summary["total_tokens"] if summary["usage_complete"] else None
    summary["coverage"] = (summary["calls"] - summary["missing_usage_calls"]) / summary["calls"]


def attach_usage(run, events):
    """Build a fresh snapshot from persisted events, including after a controller interruption."""
    totals = {"planner": _empty(), "agent": _empty(), "total": _empty(), "robots": {}}
    tasks = {}
    seen = set()
    for row in [*run.get("previous_tasks", []), *run["tasks"].values()]:
        tasks[row["task_id"]] = row["model_usage"] = _empty()
    for event in events:
        if call_id := event.get("call_id"):
            if call_id in seen:
                continue
            seen.add(call_id)
        _add(totals["total"], event)
        _add(totals[event["component"]], event)
        if event["component"] == "agent":
            rid = event["robot_id"]
            if rid not in totals["robots"]:
                totals["robots"][rid] = _empty()
            _add(totals["robots"][rid], event)
            if event["task_id"] in tasks:
                _add(tasks[event["task_id"]], event)
    run["model_usage"] = totals
