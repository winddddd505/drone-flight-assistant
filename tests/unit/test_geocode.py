from src.tools.amap import geocode


def test_geocode_accepts_coordinate_only():
    assert geocode.geocode('116.397428,39.90923') == '116.397428,39.90923'
    assert geocode.geocode('石联村光伏生态农场') is None


def test_geocode_raw_fallback():
    assert geocode.geocode_or_raw('某地') == '某地'


def test_geocode_many_coordinates_only():
    resolved, failed = geocode.geocode_many(['116.39,39.90', '某地点'])
    assert resolved == ['116.39,39.9']
    assert failed == ['某地点']
