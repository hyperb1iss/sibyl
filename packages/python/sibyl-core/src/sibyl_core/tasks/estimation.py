"""Aggregation of task effort estimates."""

from sibyl_core.models.tasks import TaskEstimate


def calculate_project_estimate(estimates: list[TaskEstimate]) -> TaskEstimate:
    """Aggregate task estimates into a project estimate.

    Args:
        estimates: List of individual task estimates.

    Returns:
        Combined TaskEstimate for the project.
    """
    if not estimates:
        return TaskEstimate(
            estimated_hours=0,
            confidence=0,
            reason="No task estimates provided",
        )

    # Sum hours, use weighted average for confidence
    total_hours = sum(e.estimated_hours or 0 for e in estimates)
    total_confidence = sum(e.confidence * (e.estimated_hours or 0) for e in estimates)
    avg_confidence = total_confidence / total_hours if total_hours > 0 else 0

    return TaskEstimate(
        estimated_hours=round(total_hours, 1),
        confidence=round(avg_confidence, 2),
        based_on_tasks=sum(e.based_on_tasks for e in estimates),
        reason=f"Aggregated from {len(estimates)} task estimate(s)",
    )
