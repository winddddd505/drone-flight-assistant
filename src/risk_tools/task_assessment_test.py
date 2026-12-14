"""无人机任务适配度评估的中文终端演示脚本。"""
from __future__ import annotations

from src.risk_tools.task_assessment import (
    SUPPORTED_DRONES,
    SUPPORTED_SCENARIOS,
    evaluate_task,
)


def _choose(prompt: str, options: tuple[str, ...]) -> str:
    for index, option in enumerate(options, 1):
        print(f"{index}. {option}")
    while True:
        choice = input(prompt).strip()
        if choice.isdigit() and 1 <= int(choice) <= len(options):
            return options[int(choice) - 1]
        print(f"选项无效，请输入 1 到 {len(options)} 之间的数字。")


def main() -> None:
    print("===== 无人机任务适配度评估演示 =====")
    drone_model = _choose("请选择无人机型号：\n", SUPPORTED_DRONES)
    scenario = _choose("请选择应用场景：\n", SUPPORTED_SCENARIOS)
    result = evaluate_task(drone_model, scenario)

    print("\n===== 评估结果 =====")
    print(f"无人机型号：{result['drone_model']}")
    print(f"应用场景：{result['scenario']}")
    print(f"任务适配度：{result['suitability']}%")
    print(f"适配等级：{result['suitability_level']}")
    print(f"适配说明：{result['description']}")
    print(f"安全说明：{result['disclaimer']}")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n评估已取消。")
