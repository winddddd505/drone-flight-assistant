"""Energy assessment integration point for the flight workflow."""
from typing import Any

from src.risk_tools._placeholder import not_implemented_result


def run(data: dict[str, Any]) -> dict[str, Any]:
    """Accept UAV, task, and weather inputs; replace with the real assessment later."""
    return not_implemented_result("能耗")
