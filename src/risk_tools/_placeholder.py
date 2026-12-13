"""Shared response shape for assessment modules not implemented yet."""
from typing import Any


def not_implemented_result(tool_name: str) -> dict[str, Any]:
    return {
        "status": "not_implemented",
        "risk_level": None,
        "risk_score": None,
        "reasons": [f"{tool_name}评估脚本尚未实现，当前没有生成风险结论。"],
        "test_mode": False,
    }
