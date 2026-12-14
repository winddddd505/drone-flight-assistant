"""Shared state schema for one drone inspection assessment run."""
from __future__ import annotations

from typing import Any, TypedDict


class FlightState(TypedDict, total=False):
    user_input: str
    task_params: dict[str, Any]
    uav_params: dict[str, Any]
    uav_status: dict[str, Any]
    route_candidates: list[dict[str, Any]]

    weather_data: dict[str, Any]
    sensor_data: dict[str, Any]
    weather_risk: dict[str, Any]
    micro_weather_risk: dict[str, Any]
    payload_risk: dict[str, Any]
    energy_result: dict[str, Any]
    task_risk: dict[str, Any]
    comprehensive_risk: dict[str, Any]
    route_selection: dict[str, Any]
    route_results: list[dict[str, Any]]
    recommended_route: dict[str, Any] | None

    status: str
    errors: list[str]
    input_gaps: list[str]
    final_report: dict[str, Any]
