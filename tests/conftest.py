"""共享测试配置；测试不读取本机密钥。"""
import pytest


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch):
    """测试不读取本机真实 .env，避免密钥和模型配置干扰。"""
    from src.config.settings import Settings, get_settings
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def mock_env_vars(monkeypatch):
    """模拟环境变量，并清空 settings 缓存使其重新读取。"""
    monkeypatch.setenv("ZHIPUAI_API_KEY", "test_api_key")
    monkeypatch.setenv("QWEATHER_API_HOST", "test.qweatherapi.com")
    monkeypatch.setenv("QWEATHER_API_KEY", "test_qweather_key")
    monkeypatch.setenv("APP_NAME", "测试无人机助手")
    monkeypatch.setenv("DEBUG", "true")

    from src.config.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


