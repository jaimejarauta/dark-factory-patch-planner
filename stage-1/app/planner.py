"""The plan policy the service uses. Re-exports the chosen bake-off variant."""
from app.planner_b import plan

__all__ = ["plan"]
