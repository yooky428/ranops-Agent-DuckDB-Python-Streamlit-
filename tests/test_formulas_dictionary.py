from __future__ import annotations

import math

import pytest

from ranops.analytics.formulas import (
    access_success_rate,
    convert_to_kbps,
    drop_rate,
    ho_success_rate,
    iqr_bounds,
    relative_deviation,
    resource_utilization_rate,
    robust_z_score,
    safe_ratio,
)
from ranops.storage.dictionary import REQUIRED_METRIC_KEYS, DataDictionary


def test_dictionary_fields_complete(dictionary: DataDictionary) -> None:
    assert dictionary.version == "1.0.0"
    assert len(dictionary.metric_names) == 13
    for name in dictionary.metric_names:
        spec = dictionary.metric(name)
        for key in REQUIRED_METRIC_KEYS:
            assert key in spec and spec[key] not in (None, "", []), f"{name} 缺少 {key}"
        assert float(spec["valid_min"]) <= float(spec["valid_max"])
        assert spec["techs"], name
    rows = dictionary.flatten_rows()
    for r in rows:
        assert r["source_system"]
        assert r["missing_policy"] or r["kind"] == "alarm_code"
    assert len(dictionary.alarm_codes) == 10


def test_throughput_unit_conversion() -> None:
    factors = {"Kbps": 1.0, "Mbps": 1000.0, "bps": 0.001}
    assert convert_to_kbps(500, "Kbps", factors) == 500.0
    assert convert_to_kbps(12.5, "Mbps", factors) == pytest.approx(12500.0)
    assert convert_to_kbps(8000, "bps", factors) == pytest.approx(8.0)
    assert convert_to_kbps(None, "Mbps", factors) is None
    assert convert_to_kbps(float("nan"), "Kbps", factors) is None
    with pytest.raises(ValueError):
        convert_to_kbps(1.0, "GBps", factors)
    with pytest.raises(ValueError):
        convert_to_kbps("abc", "Kbps", factors)


def test_ratio_formulas_and_boundaries() -> None:
    assert access_success_rate(95, 100) == pytest.approx(0.95)
    assert ho_success_rate(90, 100) == pytest.approx(0.90)
    # 掉话率 = 异常释放 / (正常 + 异常)
    assert drop_rate(5, 95) == pytest.approx(0.05)
    assert resource_utilization_rate(3, 4) == pytest.approx(0.75)
    # 分母为 0 返回 NaN，而不是 0 或异常值
    assert math.isnan(access_success_rate(0, 0))
    assert math.isnan(drop_rate(0, 0))
    assert math.isnan(safe_ratio(1, 0))
    # 有界比率边界
    assert access_success_rate(100, 100) == 1.0
    assert drop_rate(0, 100) == 0.0
    with pytest.raises(ValueError):
        access_success_rate(101, 100)
    with pytest.raises(ValueError):
        drop_rate(-1, 100)
    with pytest.raises(ValueError):
        resource_utilization_rate(5, 4)


def test_relative_deviation_and_robust_z() -> None:
    assert relative_deviation(80, 100) == pytest.approx(-0.2)
    assert relative_deviation(130, -100) == pytest.approx(2.3)
    assert math.isnan(relative_deviation(1, 0))
    # MAD > 0 使用 1.4826*MAD
    assert robust_z_score(12, 10, 1.0) == pytest.approx(2 / 1.4826)
    # MAD = 0 时使用 fallback scale，不得除零
    z = robust_z_score(10.5, 10.0, 0.0, fallback_scale=0.25)
    assert z == pytest.approx(2.0)
    assert math.isnan(robust_z_score(None, 1, 1))  # type: ignore[arg-type]
    lo, hi = iqr_bounds(10, 20, 1.5)
    assert (lo, hi) == (-5.0, 35.0)
