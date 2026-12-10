"""兼容旧地理编码入口；已停用高德，仅接受现有经纬度。"""
from src.tools.amap.weather import WeatherError, coordinate


def geocode(address: str, city: str | None = None) -> str | None:
    try:
        return coordinate(address.strip()) if address else None
    except WeatherError:
        return None


async def ageocode(address: str, city: str | None = None) -> str | None:
    return geocode(address, city)


async def ageocode_or_raw(text: str, city: str | None = None) -> str:
    """:func:`geocode_or_raw` 的异步版本。"""
    coord = await ageocode(text, city)
    return coord if coord else text.strip()


def geocode_or_raw(text: str, city: str | None = None) -> str:
    """尝试地理编码；失败时原样返回（交由上层决定如何提示）。

    返回值保证非空字符串：要么是 ``经度,纬度``，要么是原始输入。
    """
    coord = geocode(text, city)
    return coord if coord else text.strip()


def geocode_many(
    places: list[str], city: str | None = None
) -> tuple[list[str], list[str]]:
    """批量地理编码。

    Returns:
        ``(resolved, failed)`` —— 成功转换为坐标的列表（保持原序），
        与未能解析的地名列表。
    """
    resolved: list[str] = []
    failed: list[str] = []
    for place in places:
        coord = geocode(place, city)
        if coord:
            resolved.append(coord)
        else:
            failed.append(place)
    return resolved, failed
