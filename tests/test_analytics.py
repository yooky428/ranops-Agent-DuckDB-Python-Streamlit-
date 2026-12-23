from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ranops.analytics.detector import compute_anomaly_hourly, compute_daily_trend, compute_sustained_anomalies
from ranops.analytics.events import build_event_cases


def _mini_pm(dictionary, days: int = 20, metric: str = "interference_dbm", base: float = -100.0, cells: int = 1) -> pd.DataFrame:
    start = pd.Timestamp("2026-11-18")
    n_t = days * 24
    ts = pd.date_range(start, periods=n_t, freq="h")
    frames = []
    for ci in range(cells):
        cid = f"LTE_{ci + 1:03d}"
        df = pd.DataFrame({"ts_utc": ts, "cell_id": cid, "tech": "LTE", "band": "LTE1800" if ci % 2 == 0 else "LTE2600"})
        day_idx = np.repeat(np.arange(days), 24)
        hour = np.tile(np.arange(24), days)
        for m in dictionary.metric_names:
            if m == metric:
                df[m] = base + day_idx * 1.0 + hour * 0.01 + ci * 0.5
            else:
                df[m] = 0.5
            df[f"imputed_{m}"] = False
        # 比率计数器（用于同人群比率重算）
        df["res_available"] = 1000.0
        df["res_used"] = 500.0 + ci * 100.0
        df["avail_minutes"] = np.where(hour < 2, 60.0, 59.0)
        df["total_minutes"] = 60.0
        df["access_successes"], df["access_attempts"] = 990.0, 1000.0
        df["ho_successes"], df["ho_attempts"] = 980.0, 1000.0
        df["drop_abnormal"], df["drop_total"] = 10.0, 1000.0
        for k, v in (("resource_utilization_rate", 0.5), ("availability_rate", 1.0), ("access_success_rate", 0.99), ("ho_success_rate", 0.98), ("drop_rate", 0.01)):
            df[k] = v
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    out["date"] = pd.to_datetime(out["ts_utc"]).dt.strftime("%Y-%m-%d")
    return out


def _row(res: pd.DataFrame, ts: str, metric: str, cell: str = "LTE_001") -> pd.Series:
    sub = res[(res["ts_utc"] == ts) & (res["metric"] == metric) & (res["cell_id"] == cell)]
    assert len(sub) == 1
    return sub.iloc[0]


def test_baseline_uses_only_previous_14_days_no_future_leakage(dictionary, anomaly_cfg) -> None:
    pm = _mini_pm(dictionary)
    res0 = compute_anomaly_hourly(pm, dictionary, anomaly_cfg)
    target_ts = "2026-12-02T16:00:00Z"  # idx14, 本地小时 0；前 14 天为 11-18..12-01 的 16:00
    older_target_ts = "2026-12-03T16:00:00Z"  # 前 14 天为 11-19..12-02，不包含 11-18
    r0 = _row(res0, target_ts, "interference_dbm")
    assert int(r0["baseline_n"]) == 14
    # 线性趋势：14 个历史样本中位数为第 7/8 个（day 6 与 day 7）均值
    expected_median = -100.0 + 6.5 + 0.16
    assert r0["baseline_median"] == pytest.approx(expected_median, abs=1e-4)
    assert r0["exclusion_reason"] == "ok"

    pm_future = pm.copy()
    pm_future.loc[pm_future["ts_utc"] >= pd.Timestamp("2026-12-02T16:00:00"), "interference_dbm"] = 999.0
    res_future = compute_anomaly_hourly(pm_future, dictionary, anomaly_cfg)
    rf = _row(res_future, target_ts, "interference_dbm")
    for col in ("baseline_median", "baseline_q1", "baseline_q3", "baseline_mad", "baseline_n"):
        assert rf[col] == r0[col], col
    ro, rfo = _row(res0, older_target_ts, "interference_dbm"), _row(res_future, older_target_ts, "interference_dbm")
    assert rfo["baseline_median"] == ro["baseline_median"]

    pm_boundary = pm.copy()
    pm_boundary.loc[pm_boundary["ts_utc"] == pd.Timestamp("2026-11-18T16:00:00"), "interference_dbm"] = 1000.0
    res_boundary = compute_anomaly_hourly(pm_boundary, dictionary, anomaly_cfg)
    rb = _row(res_boundary, target_ts, "interference_dbm")
    assert int(rb["baseline_n"]) == 14 and rb["baseline_median"] != r0["baseline_median"]
    rbo = _row(res_boundary, older_target_ts, "interference_dbm")
    assert rbo["baseline_median"] == ro["baseline_median"]  # 窗口外（第 15 天前）不影响

    # min_samples=5：第 5 个自然日（idx4）仅 4 个历史样本不可评估，idx5 起可评估
    early4 = _row(res0, "2026-11-22T16:00:00Z", "interference_dbm")
    assert early4["exclusion_reason"] == "baseline_insufficient"
    early5 = _row(res0, "2026-11-23T16:00:00Z", "interference_dbm")
    assert int(early5["baseline_n"]) == 5 and early5["exclusion_reason"] == "ok"


def test_persistence_combines_with_robust_z_iqr_and_directional_threshold(dictionary, anomaly_cfg) -> None:
    pm = _mini_pm(dictionary)
    t1, t2 = pd.Timestamp("2026-12-02T16:00:00"), pd.Timestamp("2026-12-02T17:00:00")
    pm_one = pm.copy()
    pm_one.loc[pm_one["ts_utc"] == t1, "interference_dbm"] = 500.0
    r_one = _row(compute_anomaly_hourly(pm_one, dictionary, anomaly_cfg), "2026-12-02T16:00:00Z", "interference_dbm")
    assert bool(r_one["is_candidate"]) is True and bool(r_one["is_anomaly"]) is False
    assert int(r_one["persistence_run_length"]) == 1

    pm_two = pm.copy()
    pm_two.loc[pm_two["ts_utc"].isin([t1, t2]), "interference_dbm"] = 500.0
    res_two = compute_anomaly_hourly(pm_two, dictionary, anomaly_cfg)
    a1 = _row(res_two, "2026-12-02T16:00:00Z", "interference_dbm")
    a2 = _row(res_two, "2026-12-02T17:00:00Z", "interference_dbm")
    assert bool(a1["is_anomaly"]) and bool(a2["is_anomaly"])
    assert int(a1["persistence_run_length"]) == 2 and a1["direction"] == "high"
    assert a1["robust_z"] > 3 and a1["abs_dev"] > 0 and a1["value"] > a1["iqr_upper"]


def test_imputed_values_never_enter_anomaly_detection(dictionary, anomaly_cfg) -> None:
    pm = _mini_pm(dictionary)
    t1, t2 = pd.Timestamp("2026-12-02T16:00:00"), pd.Timestamp("2026-12-02T17:00:00")
    pm_obs = pm.copy()
    pm_obs.loc[pm_obs["ts_utc"].isin([t1, t2]), "interference_dbm"] = 500.0
    res_obs = compute_anomaly_hourly(pm_obs, dictionary, anomaly_cfg)
    o1 = _row(res_obs, "2026-12-02T16:00:00Z", "interference_dbm")
    assert bool(o1["is_anomaly"]) and o1["exclusion_reason"] == "ok"

    pm_imp = pm.copy()
    mask = pm_imp["ts_utc"].isin([t1, t2])
    pm_imp.loc[mask, "interference_dbm"] = 500.0
    pm_imp.loc[mask, "imputed_interference_dbm"] = True
    res_imp = compute_anomaly_hourly(pm_imp, dictionary, anomaly_cfg)
    i1 = _row(res_imp, "2026-12-02T16:00:00Z", "interference_dbm")
    assert bool(i1["is_imputed"]) and not bool(i1["is_observed"])
    assert i1["exclusion_reason"] == "imputed" and not bool(i1["is_anomaly"])
    assert not (res_imp["is_imputed"].astype(bool) & res_imp["is_anomaly"].astype(bool)).any()
    assert not (res_imp.loc[res_imp["exclusion_reason"] != "ok", "is_anomaly"].astype(bool)).any()


def test_peer_group_baseline_and_ratio_recompute(dictionary, anomaly_cfg) -> None:
    pm = _mini_pm(dictionary, days=20, cells=2)
    res = compute_anomaly_hourly(pm, dictionary, anomaly_cfg)
    # 两个小区不同频段 → 各自人群仅 1 个小区，排除自身后无同人群基线
    p0 = _row(res, "2026-12-02T16:00:00Z", "resource_utilization_rate", "LTE_001")
    assert int(p0["peer_baseline_n"]) == 0 and pd.isna(p0["peer_baseline"])
    # 同频段同制式：手工改为同频段后，同人群比率基线 = 同人群分子和/分母和（排除自身）
    pm2 = pm.copy()
    pm2["band"] = "LTE1800"
    pm2["res_used"] = np.where(pm2["cell_id"] == "LTE_001", 400.0, 600.0)
    pm2.loc[pm2["cell_id"] == "LTE_001", "resource_utilization_rate"] = 0.4
    pm2.loc[pm2["cell_id"] == "LTE_002", "resource_utilization_rate"] = 0.6
    res2 = compute_anomaly_hourly(pm2, dictionary, anomaly_cfg)
    p1 = _row(res2, "2026-12-02T16:00:00Z", "resource_utilization_rate", "LTE_001")
    assert int(p1["peer_baseline_n"]) >= 10
    assert p1["peer_baseline"] == pytest.approx(0.6)  # 只有另一个小区，且按 600/1000 重算
    assert p1["peer_method"] == "ratio_recomputed_peers_14d_same_hour"
    # 同人群基线不得泄漏未来：修改目标小时之后的同行小区值，不影响该小时 peer_baseline
    pm_f = pm2.copy()
    pm_f.loc[pm_f["ts_utc"] >= pd.Timestamp("2026-12-02T16:00:00"), "res_used"] = 999.0
    r3 = _row(compute_anomaly_hourly(pm_f, dictionary, anomaly_cfg), "2026-12-02T16:00:00Z", "resource_utilization_rate", "LTE_001")
    assert r3["peer_baseline"] == pytest.approx(p1["peer_baseline"])


def test_daily_trend_7day_rolling_no_future_leakage(dictionary, anomaly_cfg) -> None:
    pm = _mini_pm(dictionary, days=12)
    trend0 = compute_daily_trend(pm, dictionary, anomaly_cfg)
    t0 = trend0[(trend0["metric"] == "interference_dbm") & (trend0["cell_id"] == "LTE_001")].sort_values("date").reset_index(drop=True)
    idx = 7
    assert t0.loc[idx, "ma7"] == pytest.approx(t0.loc[idx - 6: idx, "daily_mean"].mean(), abs=1e-4)
    assert t0.loc[idx, "baseline_median_7d"] == pytest.approx(t0.loc[0: idx - 1, "daily_mean"].median(), abs=1e-4)  # 前 14 日窗口（当前仅 7 日）
    assert t0.loc[4, "baseline_median_7d"] != t0.loc[4, "baseline_median_7d"]  # idx4 仅 4 个历史日 < min_samples=5 → NaN
    assert pd.notna(t0.loc[5, "baseline_median_7d"])
    pm_f = pm.copy()
    pm_f.loc[pm_f["ts_utc"] >= pd.Timestamp("2026-11-28"), "interference_dbm"] += 50.0
    trend_f = compute_daily_trend(pm_f, dictionary, anomaly_cfg)
    tf = trend_f[(trend_f["metric"] == "interference_dbm") & (trend_f["cell_id"] == "LTE_001")].sort_values("date").reset_index(drop=True)
    for col in ("daily_mean", "baseline_median_7d", "ma7", "ma7_prev", "ma7_delta", "rel_dev_vs_baseline"):
        pd.testing.assert_series_equal(t0.loc[:9, col], tf.loc[:9, col], check_names=False)
    assert tf.loc[11, "ma7"] > t0.loc[11, "ma7"]


def test_sustained_anomaly_rules(dictionary, anomaly_cfg) -> None:
    ts = pd.date_range("2026-11-20T00:00:00Z", periods=8, freq="h")
    flags = [False, True, True, True, False, True, True, False]
    df = pd.DataFrame({
        "date": "2026-11-20", "cell_id": "LTE_001", "tech": "LTE", "band": "LTE1800", "metric": "quality_db",
        "ts_utc": ts.strftime("%Y-%m-%dT%H:%M:%SZ"), "is_observed": True, "is_candidate": flags, "is_anomaly": flags,
        "direction": ["low" if f else "" for f in flags],
    })
    row = compute_sustained_anomalies(df, anomaly_cfg).iloc[0]
    assert int(row["anomaly_hours"]) == 5 and int(row["longest_streak"]) == 3 and bool(row["is_sustained"]) is True
    assert row["dominant_direction"] == "low"
    df2 = df.copy()
    df2["is_anomaly"] = [True, False, True, False, False, False, False, False]
    df2["is_candidate"] = df2["is_anomaly"]
    row2 = compute_sustained_anomalies(df2, anomaly_cfg).iloc[0]
    assert int(row2["anomaly_hours"]) == 2 and bool(row2["is_sustained"]) is False


def test_hourly_anomalies_aggregate_into_events_with_gap_tolerance() -> None:
    cfg = {"events": {"gap_tolerance_hours": 2, "min_anomaly_hours": 2, "min_distinct_metrics": 1}}
    ts_all = pd.date_range("2026-11-20T00:00:00Z", periods=13, freq="h")
    iso = ts_all.strftime("%Y-%m-%dT%H:%M:%SZ")
    ch = pd.DataFrame({
        "cell_id": "LTE_001", "ts_utc": iso, "tech": "LTE", "is_imputed_any": False, "has_unfilled_gap": False,
        "cm_prev_config_hash": "", "cm_config_hash": "abc", "neighbor_removed": "", "neighbor_added": "", "alarm_total_cnt": 0,
    })
    anomaly_ts = [0, 1, 2, 6, 8, 12]
    an = pd.DataFrame({
        "cell_id": "LTE_001", "tech": "LTE", "ts_utc": [iso[i] for i in anomaly_ts],
        "metric": ["coverage_dbm"] * len(anomaly_ts), "is_anomaly": True, "anomaly_score": [5.0] * len(anomaly_ts),
    })
    events = build_event_cases(ch, an, pd.DataFrame(), cfg)
    assert len(events) == 2
    first, second = events.iloc[0], events.iloc[1]
    assert first["start_ts"] == iso[0] and first["end_ts"] == iso[3] and int(first["anomaly_hours"]) == 3
    assert second["start_ts"] == iso[6] and second["end_ts"] == iso[9] and int(second["duration_hours"]) == 3
    assert int(second["anomaly_hours"]) == 2 and second["anomaly_share"] == pytest.approx(2 / 3, abs=1e-4)
    assert first["event_id"] == "EVT-LTE_001-20261120T0000" and second["event_id"] == "EVT-LTE_001-20261120T0600"
    an_split = an[an["ts_utc"].isin([iso[0], iso[1], iso[2], iso[6], iso[8]])].copy()
    ev_split = build_event_cases(ch, an_split, pd.DataFrame(), cfg)
    assert sorted(ev_split["start_ts"].tolist()) == [iso[0], iso[6]]
    assert sorted(ev_split["end_ts"].tolist()) == [iso[3], iso[9]]


def test_gold_anomaly_table_and_peer_and_persistence(env, gold, contracts) -> None:
    an = pd.read_parquet(env.settings.gold_dir / "anomaly_hourly")
    assert len(an) == 468000
    assert not (an["is_imputed"].astype(bool) & an["is_anomaly"].astype(bool)).any()
    truth_anom = an[an["is_anomaly"].astype(bool)]
    assert len(truth_anom) > 0 and truth_anom["exclusion_reason"].eq("ok").all() and truth_anom["is_observed"].all()
    assert (an["exclusion_reason"] == "baseline_insufficient").any() and (an["exclusion_reason"] == "not_applicable").any()
    assert not an.loc[an["exclusion_reason"] != "ok", "is_anomaly"].astype(bool).any()
    assert an["peer_baseline"].notna().mean() > 0.8
    assert (an["is_anomaly"] & (an["persistence_run_length"] < 2)).sum() == 0
    assert (an["is_anomaly"] & ~an["is_candidate"]).sum() == 0
    assert "band" in an.columns and an["band"].nunique() >= 8
    # 7 日趋势与 14 日基线
    tr = gold["trend"]
    assert len(tr) == 19500 and "ma7" in tr.columns and "baseline_median_7d" in tr.columns


def test_kpi_aggregates_recompute_ratios_and_weight_throughput(gold, contracts) -> None:
    ag = gold["aggregates"]
    assert set(ag["agg_level"]) == {"cell_hour", "tech_hour", "band_hour"}
    assert len(ag) == 36000 + 2880 + 7200
    assert not ag.duplicated(subset=["agg_level", "date", "tech", "band", "local_hour", "cell_id"]).any()
    # 人工验证一个 tech_hour 分组：比率 = 分子和 / 分母和；吞吐量 = 流量加权
    pm = gold["pm_silver"]
    day, tech, lh = "2026-11-30", "LTE", 19
    sub = pm[(pm["date"].astype(str) == day) & (pm["tech"] == tech) & (pm["local_hour"] == lh)]
    row = ag[(ag["agg_level"] == "tech_hour") & (ag["date"] == day) & (ag["tech"] == tech) & (ag["local_hour"] == lh)].iloc[0]
    den, num = sub["access_attempts"].sum(), sub["access_successes"].sum()
    assert row["access_success_rate"] == pytest.approx(num / den, abs=1e-5)
    valid = sub[~sub["imputed_dl_thpt_kbps"].astype(bool) & sub["dl_thpt_kbps"].notna() & sub["dl_traffic_mb"].notna() & ~sub["imputed_dl_traffic_mb"].astype(bool)]
    exp_w = (valid["dl_thpt_kbps"] * valid["dl_traffic_mb"]).sum() / valid["dl_traffic_mb"].sum()
    assert row["dl_thpt_kbps"] == pytest.approx(exp_w, rel=1e-4)
    # 不能等于简单算术平均（流量加权与简单平均存在差异）
    assert abs(row["dl_thpt_kbps"] - valid["dl_thpt_kbps"].mean()) > 1e-3
