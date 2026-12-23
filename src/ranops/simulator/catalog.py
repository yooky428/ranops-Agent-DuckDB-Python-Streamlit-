"""小区主数据规格与隐藏场景定义。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd

UTC = timezone.utc

TECH_SPECS: dict[str, dict[str, Any]] = {
    "GSM": {
        "count": 12,
        "base_util": (0.28, 0.46),
        "base_coverage": (-86.0, -79.0),
        "base_quality": (16.5, 20.0),
        "base_interference": (-103.0, -98.0),
        "base_users": (35, 90),
        "capacity_kbps": (240.0, 380.0),
        "peak_thpt_kbps": None,
    },
    "UMTS": {
        "count": 10,
        "base_util": (0.24, 0.44),
        "base_coverage": (-89.0, -82.0),
        "base_quality": (-8.5, -5.0),
        "base_interference": (-98.0, -93.0),
        "base_users": (70, 180),
        "capacity_kbps": (2200.0, 3600.0),
        "peak_thpt_kbps": (5200.0, 9800.0),
    },
    "LTE": {
        "count": 14,
        "base_util": (0.28, 0.50),
        "base_coverage": (-96.0, -87.0),
        "base_quality": (13.5, 18.0),
        "base_interference": (-106.0, -99.0),
        "base_users": (180, 480),
        "capacity_kbps": (18000.0, 30000.0),
        "peak_thpt_kbps": (32000.0, 52000.0),
    },
    "NR": {
        "count": 14,
        "base_util": (0.25, 0.48),
        "base_coverage": (-101.0, -91.0),
        "base_quality": (14.5, 19.5),
        "base_interference": (-105.0, -98.0),
        "base_users": (220, 620),
        "capacity_kbps": (52000.0, 82000.0),
        "peak_thpt_kbps": (80000.0, 140000.0),
    },
}

CLUSTERS = [
    {"cluster_id": 0, "cluster_name": "天河", "region": "广州"},
    {"cluster_id": 1, "cluster_name": "越秀", "region": "广州"},
    {"cluster_id": 2, "cluster_name": "海珠", "region": "广州"},
    {"cluster_id": 3, "cluster_name": "白云", "region": "广州"},
    {"cluster_id": 4, "cluster_name": "番禺", "region": "广州"},
]

VENDORS = ["华为", "中兴", "爱立信", "诺基亚"]

BANDS_BY_TECH: dict[str, list[tuple[str, float]]] = {
    "GSM": [("GSM900", 930.0), ("GSM1800", 1820.0)],
    "UMTS": [("UMTS2100", 2140.0), ("UMTS900", 940.0)],
    "LTE": [("LTE1800", 1860.0), ("LTE2100", 2140.0), ("LTE2600", 2635.0)],
    "NR": [("NR700", 758.0), ("NR2600", 2635.0), ("NR3500", 3540.0)],
}

# 本地小时 0..23 的归一化昼夜曲线（Asia/Shanghai）
DIURNAL = np.array(
    [0.26, 0.22, 0.20, 0.19, 0.20, 0.24, 0.36, 0.52, 0.68, 0.77, 0.82, 0.86,
     0.88, 0.86, 0.84, 0.86, 0.90, 0.94, 0.98, 1.00, 0.95, 0.84, 0.64, 0.44],
    dtype=float,
)
DIURNAL_NORM = (DIURNAL - DIURNAL.min()) / (DIURNAL.max() - DIURNAL.min())

SCENARIO_DEFS: list[dict[str, Any]] = [
    {
        "scenario_id": "S01", "category": "congestion", "cell_id": "LTE_004",
        "start_day": 12, "end_day": 16, "start_hour": 0, "end_hour": 23,
        "params": {"util_add": 0.26, "util_add_peak": 0.16, "user_mult": 1.75, "access_drop": 0.012, "drop_add": 0.006},
        "description": "LTE_004 连续 5 天资源利用率抬升、用户数上升，忙时拥塞。",
    },
    {
        "scenario_id": "S02", "category": "congestion", "cell_id": "NR_007",
        "start_day": 24, "end_day": 28, "start_hour": 0, "end_hour": 23,
        "params": {"util_add": 0.24, "util_add_peak": 0.15, "user_mult": 1.70, "access_drop": 0.011, "drop_add": 0.006},
        "description": "NR_007 连续 5 天高负荷，忙时资源利用率接近饱和。",
    },
    {
        "scenario_id": "S03", "category": "interference", "cell_id": "UMTS_002",
        "start_day": 9, "end_day": 13, "start_hour": 0, "end_hour": 23,
        "params": {"interference_add": 9.0, "quality_add": -4.5, "thpt_mult": 0.78, "drop_add": 0.022, "access_drop": 0.003},
        "description": "UMTS_002 上行干扰电平抬升约 9 dB，信号质量与掉话率劣化。",
    },
    {
        "scenario_id": "S04", "category": "interference", "cell_id": "LTE_009",
        "start_day": 18, "end_day": 22, "start_hour": 0, "end_hour": 23,
        "params": {"interference_add": 10.0, "quality_add": -5.0, "thpt_mult": 0.75, "drop_add": 0.024, "access_drop": 0.003},
        "description": "LTE_009 上行干扰升高约 10 dB，SINR 与掉话率明显劣化。",
    },
    {
        "scenario_id": "S05", "category": "weak_coverage", "cell_id": "LTE_006",
        "start_day": 7, "end_day": 11, "start_hour": 0, "end_hour": 23,
        "params": {"coverage_add": -10.0, "quality_add": -1.5, "thpt_mult": 0.66, "traffic_mult": 0.72, "drop_add": 0.004, "access_drop": 0.018},
        "description": "LTE_006 覆盖电平下降约 10 dB，吞吐量与接入成功率下降。",
    },
    {
        "scenario_id": "S06", "category": "weak_coverage", "cell_id": "NR_003",
        "start_day": 15, "end_day": 19, "start_hour": 0, "end_hour": 23,
        "params": {"coverage_add": -11.0, "quality_add": -1.8, "thpt_mult": 0.64, "traffic_mult": 0.70, "drop_add": 0.004, "access_drop": 0.020},
        "description": "NR_003 覆盖收缩约 11 dB，吞吐量、流量与接入成功率下降。",
    },
    {
        "scenario_id": "S07", "category": "outage", "cell_id": "GSM_004",
        "start_day": 14, "end_day": 14, "start_hour": 2, "end_hour": 10,
        "params": {},
        "description": "GSM_004 第 15 个业务日 02:00–10:59 UTC 退服 9 小时。",
    },
    {
        "scenario_id": "S08", "category": "outage", "cell_id": "NR_008",
        "start_day": 28, "end_day": 28, "start_hour": 6, "end_hour": 14,
        "params": {},
        "description": "NR_008 第 29 个业务日 06:00–14:59 UTC 退服 9 小时。",
    },
    {
        "scenario_id": "S09", "category": "neighbor_issue", "cell_id": "UMTS_006",
        "start_day": 11, "end_day": 15, "start_hour": 0, "end_hour": 23,
        "params": {"ho_drop": 0.27, "drop_add": 0.022, "thpt_mult": 0.95, "traffic_mult": 0.94, "access_drop": 0.003},
        "description": "UMTS_006 邻区关系缺失，连续 5 天切换成功率下降、掉话率上升。",
    },
    {
        "scenario_id": "S10", "category": "neighbor_issue", "cell_id": "GSM_009",
        "start_day": 21, "end_day": 25, "start_hour": 0, "end_hour": 23,
        "params": {"ho_drop": 0.27, "drop_add": 0.022, "thpt_mult": 0.95, "traffic_mult": 0.94, "access_drop": 0.003},
        "description": "GSM_009 邻区关系缺失，连续 5 天切换成功率下降、掉话率上升。",
    },
    {
        "scenario_id": "S11", "category": "config_regression", "cell_id": "LTE_011",
        "start_day": 17, "end_day": 21, "start_hour": 0, "end_hour": 23,
        "params": {
            "config_change": {"tilt_deg_delta": 6.0, "tx_power_dbm_delta": -2.0},
            "impact": {"coverage_add": -8.0, "quality_add": -1.5, "thpt_mult": 0.68, "traffic_mult": 0.74, "drop_add": 0.004, "access_drop": 0.015},
        },
        "description": "LTE_011 下倾角 +6°、发射功率 -2 dB 配置生效后覆盖与吞吐持续劣化。",
    },
    {
        "scenario_id": "S12", "category": "config_regression", "cell_id": "NR_005",
        "start_day": 9, "end_day": 13, "start_hour": 0, "end_hour": 23,
        "params": {
            "config_change": {"tilt_deg_delta": 4.0, "tx_power_dbm_delta": -6.0},
            "impact": {"coverage_add": -9.0, "quality_add": -2.0, "thpt_mult": 0.66, "traffic_mult": 0.74, "drop_add": 0.004, "access_drop": 0.016},
        },
        "description": "NR_005 下倾角 +4°、发射功率 -6 dB 配置生效后覆盖与吞吐持续劣化。",
    },
]

# (cell_id, stale_start_day, stale_end_day)：快照导出时间回退 10 天
STALE_CM_BLOCKS: list[tuple[str, int, int]] = [
    ("LTE_013", 4, 8),
    ("NR_012", 12, 17),
    ("GSM_010", 20, 23),
]

NEIGHBOR_RELATION_TYPES = ["intra_freq", "intra_freq", "intra_freq", "inter_freq", "inter_freq"]


def build_cells(seed: int) -> pd.DataFrame:
    """生成 50 个小区的稳定主数据。"""
    rng = np.random.default_rng(seed + 17)
    rows: list[dict[str, Any]] = []
    for tech, spec in TECH_SPECS.items():
        n = int(spec["count"])
        for i in range(1, n + 1):
            cluster = CLUSTERS[(i - 1) % len(CLUSTERS)]
            base_util = rng.uniform(*spec["base_util"])
            coverage = rng.uniform(*spec["base_coverage"])
            quality = rng.uniform(*spec["base_quality"])
            interference = rng.uniform(*spec["base_interference"])
            users = rng.uniform(*spec["base_users"])
            capacity = rng.uniform(*spec["capacity_kbps"])
            peak = None if spec["peak_thpt_kbps"] is None else float(rng.uniform(*spec["peak_thpt_kbps"]))
            bands = BANDS_BY_TECH[tech]
            band_name, freq_mhz = bands[(i - 1 + cluster["cluster_id"]) % len(bands)]
            rows.append(
                {
                    "cell_id": f"{tech}_{i:03d}",
                    "cell_name": f"{cluster['cluster_name']}-{tech}-{i:03d}",
                    "tech": tech,
                    "band": band_name,
                    "freq_mhz": float(freq_mhz),
                    "site_id": f"SITE-{cluster['cluster_id'] + 1:02d}-{i:02d}",
                    "cluster_id": int(cluster["cluster_id"]),
                    "cluster_name": cluster["cluster_name"],
                    "region": cluster["region"],
                    "vendor": VENDORS[(i + cluster["cluster_id"]) % len(VENDORS)],
                    "latitude": round(23.05 + cluster["cluster_id"] * 0.04 + float(rng.uniform(-0.02, 0.02)), 5),
                    "longitude": round(113.25 + cluster["cluster_id"] * 0.05 + float(rng.uniform(-0.02, 0.02)), 5),
                    "base_util": round(float(base_util), 4),
                    "base_coverage_dbm": round(float(coverage), 2),
                    "base_quality_db": round(float(quality), 2),
                    "base_interference_dbm": round(float(interference), 2),
                    "base_users": round(float(users), 1),
                    "capacity_kbps": round(float(capacity), 1),
                    "peak_thpt_kbps": None if peak is None else round(peak, 1),
                    "base_tilt_deg": float(rng.choice([3.0, 4.0, 5.0, 6.0])),
                    "base_azimuth_deg": float([0, 60, 120, 180, 240, 300][(i - 1) % 6]),
                    "base_tx_power_dbm": float(rng.choice([42.0, 43.0, 44.0, 46.0])),
                    "antenna_height_m": float(rng.choice([25.0, 30.0, 35.0, 40.0])),
                    "pci": int(0 if tech == "GSM" else rng.integers(1, 1000)),
                    "tac": int(0 if tech not in ("LTE", "NR") else rng.integers(100, 900)),
                }
            )
    return pd.DataFrame(rows)


def scenario_window(start_date: Any, sc: dict[str, Any]) -> tuple[pd.Timestamp, pd.Timestamp]:
    base = pd.Timestamp(start_date).normalize()
    start = base + pd.Timedelta(days=int(sc["start_day"]), hours=int(sc["start_hour"]))
    end = base + pd.Timedelta(days=int(sc["end_day"]), hours=int(sc["end_hour"]))
    return start, end


def build_scenarios(start_date: Any) -> list[dict[str, Any]]:
    out = []
    for sc in SCENARIO_DEFS:
        start, end = scenario_window(start_date, sc)
        out.append(
            {
                "scenario_id": sc["scenario_id"],
                "category": sc["category"],
                "cell_id": sc["cell_id"],
                "tech": sc["cell_id"].split("_")[0],
                "start_ts": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end_ts": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "start_date": start.strftime("%Y-%m-%d"),
                "end_date": end.strftime("%Y-%m-%d"),
                "start_day": int(sc["start_day"]),
                "end_day": int(sc["end_day"]),
                "params": sc["params"],
                "description": sc["description"],
            }
        )
    return out


def iso_ts(ts: Any) -> str:
    ts = pd.Timestamp(ts)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def day_start(start_date: Any, day_offset: int) -> datetime:
    base = datetime.fromisoformat(str(start_date)).replace(tzinfo=UTC)
    return base + timedelta(days=day_offset)
