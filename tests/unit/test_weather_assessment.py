import pytest

from src.risk_tools.weather_assessment import AssessmentError, assess_weather_risk, run


def test_manual_input_hard_threshold_boundaries():
    result = assess_weather_risk({
        "平均风速": 12, "气温": -20, "相对湿度": 95, "能见度": 5, "降雨量": 0,
    }, "M400")
    assert result["status"] == "success"
    assert result["hard_no_fly_triggered"] is True
    checks = result["hard_no_fly_checks"]
    assert checks["平均风速"]["triggered"] is True
    assert checks["气温"]["triggered"] is False
    assert checks["相对湿度"]["triggered"] is True
    assert checks["能见度"]["triggered"] is False
    assert checks["降雨量"]["triggered"] is False
    assert result["assessment_performed"] is False
    assert result["metrics"] == []
    assert result["risk_score"] is None


def test_manual_input_outside_temperature_and_rain_trigger():
    result = assess_weather_risk({
        "平均风速": 5, "气温": 50.1, "相对湿度": 30, "能见度": 20, "降雨量": 0.01,
    }, "M4T")
    assert result["hard_no_fly_checks"]["气温"]["triggered"] is True
    assert result["hard_no_fly_checks"]["降雨量"]["triggered"] is True


def test_hourly_forecast_is_filtered_to_complete_work_period():
    result = assess_weather_risk({
        "source": "和风天气",
        "hourly": [
            {"time": "2026-12-15T08:00+08:00", "windspeed": "99", "temperature": "20",
             "humidity": "20", "visibility": "20", "precip": "0"},
            {"time": "2026-12-15T09:00+08:00", "windspeed": "36", "temperature": "21",
                 "humidity": "60", "visibility": "12", "precip": "0"},
            {"time": "2026-12-15T10:00+08:00", "windspeed": "36", "temperature": "22",
             "humidity": "80", "visibility": "6", "precip": "0.2"},
        ],
    }, work_start="2026-12-15T09:00", work_end="2026-12-15T11:00")
    assert result["work_period"]["start"] == "2026-12-15T09:00"
    wind = next(metric for metric in result["metrics"] if metric["metric"] == "平均风速")
    assert wind["value"] == 10
    assert result["hard_no_fly_triggered"] is False


@pytest.mark.parametrize(("model", "rain", "triggered"), [
    ("M4T", 0.01, True), ("M350 RTK", 16, False), ("M400", 16.01, True),
])
def test_model_specific_rain_threshold(model, rain, triggered):
    result = assess_weather_risk({
        "平均风速": 5, "气温": 20, "相对湿度": 30, "能见度": 20, "降雨量": rain,
    }, model)
    assert result["hard_no_fly_triggered"] is triggered


def test_missing_manual_data_and_incomplete_hourly_period_fail_closed():
    with pytest.raises(AssessmentError, match="能见度"):
        assess_weather_risk({"平均风速": 2, "气温": 20, "相对湿度": 50, "降雨量": 0})
    with pytest.raises(AssessmentError, match="覆盖不完整"):
        assess_weather_risk({
            "hourly": [{"time": "2026-12-15T09:00+08:00", "windspeed": 4,
                        "temperature": 20, "humidity": 50, "visibility": 10, "precip": 0}],
        }, work_start="2026-12-15T09:00", work_end="2026-12-15T11:00")


def test_stategraph_run_uses_uav_parameters_and_returns_structured_error():
    ok = run({
        "weather_data": {"平均风速": 3, "气温": 20, "相对湿度": 50, "能见度": 10, "降雨量": 0},
        "uav_params": {"model": "M4T"}, "task_params": {},
    })
    assert ok["status"] == "success"
    assert ok["drone_model"] == "M4T"

    error = run({"weather_data": {}, "uav_params": {"model": "M350 RTK"}})
    assert error["status"] == "error"
    assert error["data_complete"] is False
    assert error["risk_score"] is None
