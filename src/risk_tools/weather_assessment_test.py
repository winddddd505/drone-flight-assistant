"""无人机气象风险评估的中文终端手动验收脚本。"""
from __future__ import annotations

from src.risk_tools.weather_assessment import (
    DRONE_MODELS,
    METRICS,
    run,
)


def _read_number(label: str, unit: str) -> float:
    while True:
        raw = input(f"请输入{label}（{unit}）：").strip()
        try:
            return float(raw)
        except ValueError:
            print("请输入有效数字。")


def main() -> None:
    print("===== 无人机气象风险评估测试 =====")
    print("请输入作业时段的气象数据；本脚本只按配置的矩阵评估，不代表飞行许可。")
    for index, model in enumerate(DRONE_MODELS, 1):
        print(f"{index}. {model}")
    while True:
        choice = input("请选择无人机型号（1-3）：").strip()
        if choice in {str(n) for n in range(1, len(DRONE_MODELS) + 1)}:
            model = DRONE_MODELS[int(choice) - 1]
            break
        print("选项无效，请输入 1、2 或 3。")

    inputs = {}
    for metric, (unit, _, _, _, _) in METRICS.items():
        label = "作业时段最高小时降雨量" if metric == "降雨量" else metric
        inputs[metric] = _read_number(label, unit)

    result = run({
        "weather_data": inputs,
        "task_params": {"drone_model": model, "city": "手动输入"},
    })
    if result["status"] != "success":
        print("评估失败：" + "；".join(result.get("reasons", [])))
        return

    print("\n===== 评估结果 =====")
    print(f"无人机型号：{result['drone_model']}")
    print(f"强制禁飞阈值：{'已触发' if result['hard_no_fly_triggered'] else '未触发'}")
    if result["hard_no_fly_triggered"]:
        for reason in result["reasons"]:
            print(f"- {reason}")
        print(result["aggregation_note"])
        print("说明：" + result["disclaimer"])
        return
    print("| 指标 | 输入值 | 可能性 | 严重性 | 单项分数 | 风险等级 | 硬性阈值 |")
    for item in result["metrics"]:
        print(
            f"| {item['metric']} | {item['value']:g} {item['unit']} | "
            f"{item['likelihood']} | {item['severity']} | {item['risk_score']} | "
            f"{item['risk_level']} | {item['threshold']}（"
            f"{'已触发' if item['hard_no_fly'] else '未触发'}） |"
        )
    print(f"最高单项风险：{result['risk_level']}（分数 {result['risk_score']}）")
    print(result["aggregation_note"])
    print("说明：" + result["disclaimer"])


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n评估已取消。")
