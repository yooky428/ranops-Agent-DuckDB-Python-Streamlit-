from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from raninsight.analytics import (
    ANOMALY_METRICS,
    build_cell_daily_trend,
    build_daily_cell_kpi,
    build_tech_daily_kpi,
    build_tech_hour_profile,
    recent_window,
)
from raninsight.config import PM_METRICS


def _daily_frame(cell_id: str = "LTE_001", days: int = 12) -> pd.DataFrame:
    dates = [(pd.Timestamp("2026-11-18") + pd.Timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]
    base_vals = {
        "throughput_kbps": [100, 102, 98, 101, 99, 103, 97, 40, 100, 101, 99, 102],
        "prb_utilization": [0.40, 0.41, 0.39, 0.40, 0.42, 0.38, 0.40, 0.95, 0.40, 0.41, 0.39, 0.40],
        "rsrp_dbm": [-90, -89, -91, -90, -88, -92, -90, -90, -90, -89, -91, -90],
        "sinr_db": [15, 16, 14, 15, 17, 13, 15, 15, 15, 16, 14, 15],
        "drop_rate": [0.01, 0.011, 0.009, 0.010, 0.012, 0.008, 0.010, 0.010, 0.010, 0.011, 0.009, 0.010],
        "ho_success_rate": [0.98, 0.981, 0.979, 0.980, 0.982, 0.978, 0.980, 0.980, 0.980, 0.981, 0.979, 0.980],
        "users": [200, 205, 195, 200, 210, 190, 200, 10, 200, 205, 195, 200],
        "traffic_mb": [1000, 1020, 980, 1000, 1040, 960, 1000, 100, 1000, 1020, 980, 1000],
    }
    data = {"date": dates, "cell_id": cell_id, "tech": "LTE"}
    for m in PM_METRICS:
        data[m] = base_vals[m]
    return pd.DataFrame(data)


def test_baseline_excludes_current_and_future_days():
    daily = _daily_frame()
    trend = build_cell_daily_trend(daily)
    # 前 2 天不足 3 个基线样本
    assert trend["base_throughput_kbps"].iloc[:2].isna().all()
    # 第 4 天基线 = 前 3 天中位数
    assert trend["base_throughput_kbps"].iloc[3] == float(np.median([100, 102, 98]))
    # 修改未来日期（第 8~12 天）不改变第 1~7 天的任何基线/z/iqr 值
    daily_changed = daily.copy()
    daily_changed.loc[7:, "throughput_kbps"] = [9999] * 5
    trend_changed = build_cell_daily_trend(daily_changed)
    for col in ["base_throughput_kbps", "z_throughput_kbps", "iqr_lower_throughput_kbps", "iqr_upper_throughput_kbps", "rel_dev_throughput_kbps"]:
        a = trend[col].iloc[:7].to_numpy(dtype=float)
        b = trend_changed[col].iloc[:7].to_numpy(dtype=float)
        assert np.allclose(a, b, equal_nan=True)


def test_zscore_iqr_anomaly_and_ma7():
    daily = _daily_frame()
    trend = build_cell_daily_trend(daily)
    row7 = trend.iloc[7]
    assert bool(row7["is_anomaly"]) is True
    assert "throughput_kbps" in row7["anomaly_metrics"]
    assert "prb_utilization" in row7["anomaly_metrics"]
    assert bool(row7["anomaly_throughput_kbps"]) is True
    assert bool(row7["anomaly_prb_utilization"]) is True
    assert row7["z_throughput_kbps"] < -3
    assert row7["throughput_kbps"] < row7["iqr_lower_throughput_kbps"]
    # 用户数不做方向性异常判定
    assert not trend["anomaly_users"].any()
    # 7 日滚动均值含当日
    assert np.isclose(trend["ma7_throughput_kbps"].iloc[7], np.mean(daily["throughput_kbps"].iloc[1:8]))
    # 大幅下降的相对偏离为负
    assert trend["rel_dev_throughput_kbps"].iloc[7] < -0.5
    assert set(ANOMALY_METRICS) == {"throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate", "ho_success_rate"}


def test_daily_aggregation_weighting_and_alarm_merge():
    pm = pd.DataFrame(
        {
            "ts_utc": [pd.Timestamp("2026-11-18 00:00"), pd.Timestamp("2026-11-18 01:00"), pd.Timestamp("2026-11-18 00:00")],
            "local_hour": [8, 9, 8],
            "date": ["2026-11-18"] * 3, "tech": ["LTE", "LTE", "NR"],
            "cell_id": ["LTE_001", "LTE_001", "NR_001"],
            "throughput_kbps": [1000.0, 4000.0, 5000.0], "prb_utilization": [0.4, 0.8, 0.5],
            "rsrp_dbm": [-90.0, -80.0, -95.0], "sinr_db": [10.0, 20.0, 15.0],
            "drop_rate": [0.01, 0.03, 0.02], "ho_success_rate": [0.98, 0.96, 0.99],
            "users": [100.0, 200.0, 300.0], "traffic_mb": [10.0, 30.0, 25.0],
            "is_imputed": [False, True, False], "suspicious_flag": [False, True, False],
            "tx_power_dbm": [44.0, 44.0, 46.0], "tilt_deg": [5.0, 5.0, 6.0],
            "neighbors": ["LTE_002", "LTE_002", "NR_002"], "band": ["B3", "B3", "n41"],
        }
    )
    rdc = pd.DataFrame({"date": ["2026-11-18"], "cell_id": ["LTE_001"], "alarm_id": ["A1"], "alarm_type": ["高负荷"], "severity": ["major"]})
    daily = build_daily_cell_kpi(pm, rdc)
    lte = daily.loc[daily["cell_id"] == "LTE_001"].iloc[0]
    # 吞吐量按话务量加权：(1000*10 + 4000*30) / 40 = 3250
    assert lte["throughput_kbps"] == pytest.approx(3250.0)
    assert lte["traffic_mb"] == pytest.approx(40.0)
    assert lte["users"] == pytest.approx(150.0)
    assert lte["users_peak"] == pytest.approx(200.0)
    assert lte["imputed_hours"] == 1
    assert lte["alarm_count"] == 1
    assert lte["critical_alarms"] == 0
    assert "高负荷" in lte["alarm_types"]
    tech = build_tech_daily_kpi(daily)
    lte_tech = tech.loc[tech["tech"] == "LTE"].iloc[0]
    assert lte_tech["cells"] == 1
    assert lte_tech["throughput_kbps"] == pytest.approx(3250.0)
    profile = build_tech_hour_profile(pm)
    assert set(profile["tech"]) == {"LTE", "NR"}
    assert len(profile) == 3
    win = recent_window(pd.DataFrame({"date": ["2026-11-10", "2026-11-18", "2026-11-19"]}), "2026-11-18", days=7)
    assert win["date"].tolist() == ["2026-11-18"]

