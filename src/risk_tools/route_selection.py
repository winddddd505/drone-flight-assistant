"""Route selection integration point for the flight workflow."""
from typing import Any

from src.risk_tools._placeholder import not_implemented_result


def run(data: dict[str, Any]) -> dict[str, Any]:
    """Accept route candidates and assessment results; replace with real selection later."""
    result = not_implemented_result("航线选择")
    result.update({"all_routes": [], "best_route": None})
    return result
