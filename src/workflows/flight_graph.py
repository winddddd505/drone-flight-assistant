"""Fixed-order StateGraph for drone preflight inspection assessment."""
from langgraph.graph import END, START, StateGraph

from src.workflows.flight_state import FlightState
from src.workflows.nodes import (
    comprehensive_node,
    energy_node,
    initialize_node,
    micro_weather_node,
    payload_node,
    report_node,
    route_node,
    task_node,
    weather_node,
)


def build_flight_graph():
    """Build the workflow; independent assessment modules plug into fixed nodes."""
    builder = StateGraph(FlightState)
    builder.add_node("initialize", initialize_node)
    builder.add_node("weather", weather_node)
    builder.add_node("micro_weather", micro_weather_node)
    builder.add_node("payload", payload_node)
    builder.add_node("energy", energy_node)
    builder.add_node("task", task_node)
    builder.add_node("comprehensive", comprehensive_node)
    builder.add_node("route", route_node)
    builder.add_node("report", report_node)

    builder.add_edge(START, "initialize")
    builder.add_edge("initialize", "weather")
    builder.add_edge("weather", "micro_weather")
    builder.add_edge("micro_weather", "payload")
    builder.add_edge("payload", "energy")
    builder.add_edge("energy", "task")
    builder.add_edge("task", "comprehensive")
    builder.add_edge("comprehensive", "route")
    builder.add_edge("route", "report")
    builder.add_edge("report", END)
    return builder.compile()
