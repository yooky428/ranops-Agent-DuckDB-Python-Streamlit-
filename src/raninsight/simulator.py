"""合成 50 小区 × 3 制式 × 30 天 × 小时级 PM/CM/RDC 数据，并刻意注入数据质量问题。"""

from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd

from raninsight.config import (
    DEFAULT_DAYS,
    DEFAULT_SEED,
    DEFAULT_START_DATE,
    LOCAL_OFFSET_HOURS,
    TECH_COUNTS,
    Settings,
)

UTC = timezone.utc

DIURNAL = np.array(
    [0.32, 0.28, 0.25, 0.24, 0.25, 0.30, 0.42, 0.58, 0.72, 0.80, 0.84, 0.87,
     0.88, 0.87, 0.85, 0.86, 0.90, 0.95, 1.00, 0.98, 0.90, 0.78, 0.60, 0.44]
)

TECH_SPECS: dict[str, dict[str, Any]] = {
    "LTE": {
        "bands": ["B3", "B41"], "thpt": (30000, 55000), "prb": (0.28, 0.52), "rsrp": (-95, -86), "sinr": (13, 20),
        "users": (160, 420), "traffic": (1600, 3800), "tilt": (4, 8), "power": (40, 46),
    },
    "NR": {
        "bands": ["n41", "n78"], "thpt": (80000, 140000), "prb": (0.25, 0.50), "rsrp": (-98, -88), "sinr": (14, 22),
        "users": (220, 560), "traffic": (4000, 9000), "tilt": (4, 8), "power": (42, 50),
    },
    "GSM": {
        "bands": ["900", "1800"], "thpt": (350, 800), "prb": (0.22, 0.45), "rsrp": (-86, -76), "sinr": (16, 22),
        "users": (35, 90), "traffic": (60, 160), "tilt": (3, 7), "power": (38, 44),
    },
}

SCENARIOS: list[dict[str, Any]] = [
    {"scenario_id": "S01", "category": "congestion", "cell_id": "LTE_004", "start_day": 10, "end_day": 14,
     "params": {"prb_add": 0.22, "thpt_mult": 0.62, "users_mult": 1.60, "traffic_mult": 1.50, "drop_add": 0.012, "ho_sub": 0.010}},
    {"scenario_id": "S02", "category": "congestion", "cell_id": "NR_007", "start_day": 12, "end_day": 16,
     "params": {"prb_add": 0.20, "thpt_mult": 0.65, "users_mult": 1.55, "traffic_mult": 1.45, "drop_add": 0.010, "ho_sub": 0.010}},
    {"scenario_id": "S03", "category": "interference", "cell_id": "NR_003", "start_day": 6, "end_day": 10,
     "params": {"sinr_sub": 6.0, "prb_add": 0.15, "thpt_mult": 0.70, "drop_add": 0.020, "ho_sub": 0.015}},
    {"scenario_id": "S04", "category": "interference", "cell_id": "LTE_009", "start_day": 17, "end_day": 21,
     "params": {"sinr_sub": 5.5, "prb_add": 0.12, "thpt_mult": 0.72, "drop_add": 0.018, "ho_sub": 0.012}},
    {"scenario_id": "S05", "category": "weak_coverage", "cell_id": "LTE_008", "start_day": 15, "end_day": 19,
     "params": {"rsrp_add": -12.0, "sinr_sub": 2.0, "thpt_mult": 0.60, "users_mult": 0.85, "traffic_mult": 0.80, "drop_add": 0.010}},
    {"scenario_id": "S06", "category": "weak_coverage", "cell_id": "GSM_006", "start_day": 8, "end_day": 12,
     "params": {"rsrp_add": -10.0, "sinr_sub": 1.5, "thpt_mult": 0.62, "users_mult": 0.90, "traffic_mult": 0.85, "drop_add": 0.008}},
    {"scenario_id": "S07", "category": "outage", "cell_id": "GSM_005", "start_day": 20, "end_day": 20, "params": {}},
    {"scenario_id": "S08", "category": "outage", "cell_id": "NR_010", "start_day": 25, "end_day": 25, "params": {}},
    {"scenario_id": "S09", "category": "neighbor_issue", "cell_id": "LTE_012", "start_day": 11, "end_day": 15,
     "params": {"ho_sub": 0.26, "drop_add": 0.025, "thpt_mult": 0.88, "traffic_mult": 0.92}},
    {"scenario_id": "S10", "category": "config_regression", "cell_id": "NR_006", "start_day": 18, "end_day": 22,
     "params": {"tilt_delta": 6.0, "power_delta": -4.0, "rsrp_add": -8.0, "sinr_sub": 2.5, "thpt_mult": 0.65, "traffic_mult": 0.80, "users_mult": 0.90, "drop_add": 0.010, "ho_sub": 0.010}},
]


def build_cells(seed: int = DEFAULT_SEED) -> pd.DataFrame:
    rng = np.random.default_rng(seed + 7)
    rows: list[dict[str, Any]] = []
    regions = ["天河", "越秀", "海珠", "白云", "番禺"]
    for tech, count in TECH_COUNTS.items():
        spec = TECH_SPECS[tech]
        for i in range(1, count + 1):
            rows.append(
                {
                    "cell_id": f"{tech}_{i:03d}",
                    "cell_name": f"{regions[(i - 1) % len(regions)]}-{tech}-{i:03d}",
                    "tech": tech,
                    "region": regions[(i - 1) % len(regions)],
                    "band": spec["bands"][(i - 1) % len(spec["bands"])],
                    "tx_power_dbm": float(round(rng.uniform(*spec["power"]), 1)),
                    "tilt_deg": float(round(rng.uniform(*spec["tilt"]), 1)),
                    "base_thpt_kbps": float(round(rng.uniform(*spec["thpt"]), 1)),
                    "base_prb": float(round(rng.uniform(*spec["prb"]), 4)),
                    "base_rsrp_dbm": float(round(rng.uniform(*spec["rsrp"]), 2)),
                    "base_sinr_db": float(round(rng.uniform(*spec["sinr"]), 2)),
                    "base_users": float(round(rng.uniform(*spec["users"]), 1)),
                    "base_traffic_mb": float(round(rng.uniform(*spec["traffic"]), 1)),
                }
            )
    cells = pd.DataFrame(rows)
    # 邻区表：同制式循环邻居 4 个
    neighbors: list[str] = []
    for _, row in cells.iterrows():
        peers = cells.loc[cells["tech"] == row["tech"], "cell_id"].tolist()
        pos = peers.index(row["cell_id"])
        nids = [peers[(pos + off) % len(peers)] for off in (1, 2, 3, -1)]
        neighbors.append(";".join(sorted(nids)))
    cells["neighbors"] = neighbors
    return cells


def _scenario_mask(times: pd.DatetimeIndex, start: date, sc: dict[str, Any]) -> np.ndarray:
    s = pd.Timestamp(start + timedelta(days=int(sc["start_day"])))
    # date + timedelta(hours=23) 会丢弃小时部分，需在 Timestamp 上再加 23 小时
    e = pd.Timestamp(start + timedelta(days=int(sc["end_day"]))) + pd.Timedelta(hours=23)
    return np.asarray((times >= s) & (times <= e))


def simulate_pm(cells: pd.DataFrame, start: date, days: int, seed: int) -> pd.DataFrame:
    n_cells = len(cells)
    n_hours = days * 24
    rng = np.random.default_rng(seed + 101)
    times = pd.date_range(pd.Timestamp(start), periods=n_hours, freq="h")
    local_hour = (times.hour.to_numpy() + LOCAL_OFFSET_HOURS) % 24
    diurnal = DIURNAL[local_hour]

    # 跨小区相关：全局 + 制式 AR(1) 因子
    def ar1(sigma: float, phi: float) -> np.ndarray:
        eps = rng.normal(0.0, sigma, n_hours)
        x = np.zeros(n_hours)
        for t in range(1, n_hours):
            x[t] = phi * x[t - 1] + eps[t]
        return np.exp(x)

    gf = ar1(0.025, 0.85)
    tech_factor = np.vstack([ar1(0.02, 0.90) for _ in TECH_COUNTS])  # 3 × T
    tech_index = cells["tech"].map({t: i for i, t in enumerate(TECH_COUNTS)}).to_numpy()
    factor = tech_factor[tech_index] * gf[None, :]  # n_cells × T

    def col(name: str) -> np.ndarray:
        return cells[name].to_numpy(dtype=float)[:, None]

    load = col("base_prb") * (0.55 + 0.60 * diurnal)[None, :] * factor * (1 + rng.normal(0, 0.035, (n_cells, n_hours)))
    load = np.clip(load, 0.02, 0.90)
    users = col("base_users") * (0.50 + 0.62 * diurnal)[None, :] * np.sqrt(factor) * (1 + rng.normal(0, 0.045, (n_cells, n_hours)))
    users = np.clip(users, 1.0, None)
    traffic = col("base_traffic_mb") * (0.45 + 0.70 * diurnal)[None, :] * np.sqrt(factor) * (1 + rng.normal(0, 0.045, (n_cells, n_hours)))
    traffic = np.clip(traffic, 0.5, None)
    throughput = col("base_thpt_kbps") * (1.0 - 0.45 * load ** 1.5) * (1 + rng.normal(0, 0.04, (n_cells, n_hours)))
    rsrp = col("base_rsrp_dbm") + 0.6 * (factor - 1.0) + rng.normal(0, 0.6, (n_cells, n_hours)) - 2.0 * (load - col("base_prb"))
    sinr = col("base_sinr_db") + rng.normal(0, 0.5, (n_cells, n_hours)) - 3.0 * np.clip(load - 0.65, 0, None)
    drop = np.clip(0.008 + 0.025 * load ** 2 + rng.normal(0, 0.001, (n_cells, n_hours)), 0.001, 0.2)
    ho = np.clip(0.985 - 0.020 * load + rng.normal(0, 0.002, (n_cells, n_hours)), 0.80, 0.999)

    df = pd.DataFrame(
        {
            "ts_utc": np.tile(times.to_numpy(), n_cells),
            "cell_id": np.repeat(cells["cell_id"].to_numpy(), n_hours),
            "tech": np.repeat(cells["tech"].to_numpy(), n_hours),
            "throughput_kbps": throughput.reshape(-1),
            "prb_utilization": load.reshape(-1),
            "rsrp_dbm": rsrp.reshape(-1),
            "sinr_db": sinr.reshape(-1),
            "drop_rate": drop.reshape(-1),
            "ho_success_rate": ho.reshape(-1),
            "users": users.reshape(-1),
            "traffic_mb": traffic.reshape(-1),
        }
    )
    df["ts_utc"] = pd.to_datetime(df["ts_utc"])

    for sc in SCENARIOS:
        mask = (df["cell_id"] == sc["cell_id"]) & np.tile(_scenario_mask(times, start, sc), n_cells)
        idx = df.index[mask]
        if len(idx) == 0:
            continue
        p = sc["params"]
        if sc["category"] == "outage":
            df.loc[idx, ["throughput_kbps", "users", "traffic_mb"]] *= 0.02
            df.loc[idx, "prb_utilization"] = 0.04
            df.loc[idx, "ho_success_rate"] = 0.85
            df.loc[idx, "rsrp_dbm"] -= 6.0
            df.loc[idx, "sinr_db"] -= 3.0
            continue
        df.loc[idx, "prb_utilization"] += p.get("prb_add", 0.0)
        df.loc[idx, "throughput_kbps"] *= p.get("thpt_mult", 1.0)
        df.loc[idx, "users"] *= p.get("users_mult", 1.0)
        df.loc[idx, "traffic_mb"] *= p.get("traffic_mult", 1.0)
        df.loc[idx, "drop_rate"] += p.get("drop_add", 0.0)
        df.loc[idx, "ho_success_rate"] -= p.get("ho_sub", 0.0)
        df.loc[idx, "rsrp_dbm"] += p.get("rsrp_add", 0.0)
        df.loc[idx, "sinr_db"] -= p.get("sinr_sub", 0.0)

    df["prb_utilization"] = df["prb_utilization"].clip(0.01, 0.99)
    df["drop_rate"] = df["drop_rate"].clip(0.001, 0.5)
    df["ho_success_rate"] = df["ho_success_rate"].clip(0.5, 0.999)
    df["throughput_kbps"] = df["throughput_kbps"].clip(lower=1.0)
    df["users"] = df["users"].clip(lower=0.5)
    df["traffic_mb"] = df["traffic_mb"].clip(lower=0.1)
    for c in ("throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate", "ho_success_rate", "users", "traffic_mb"):
        df[c] = df[c].round(4)
    return df


def _truth(issue_type: str, dataset: str, day: date, cell_id: str, ts_utc: str, column: str, detail: str, source_file: str = "") -> dict[str, str]:
    return {
        "issue_type": issue_type, "dataset": dataset, "date": day.isoformat(), "cell_id": str(cell_id),
        "ts_utc": str(ts_utc), "column": column, "detail": detail, "source_file": source_file,
    }


PM_RAW_COLUMNS = [
    "ts", "cell_id", "tech", "throughput", "throughput_unit", "prb_utilization", "rsrp_dbm", "sinr_db",
    "drop_rate", "ho_success_rate", "users", "traffic_mb",
]
UNIT_COLUMNS = ["throughput", "throughput_unit", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate", "ho_success_rate", "users", "traffic_mb"]


def _write_raw_pm(pm: pd.DataFrame, raw_dir, start: date, days: int, seed: int) -> list[dict[str, str]]:
    truth: list[dict[str, str]] = []
    pm = pm.copy()
    pm["_date"] = pd.to_datetime(pm["ts_utc"]).dt.date
    for d_idx in range(days):
        day = start + timedelta(days=d_idx)
        out_dir = raw_dir / "pm" / f"dt={day.isoformat()}"
        out_dir.mkdir(parents=True, exist_ok=True)
        rel = f"dt={day.isoformat()}/part.csv"
        rng = random.Random(seed * 1009 + d_idx)
        day_df = pm[pm["_date"] == day].sort_values(["ts_utc", "cell_id"]).reset_index(drop=True)
        raw = pd.DataFrame(
            {
                "ts": day_df["ts_utc"].map(lambda t: pd.Timestamp(t).strftime("%Y-%m-%dT%H:%M:%SZ")),
                "cell_id": day_df["cell_id"], "tech": day_df["tech"],
                "throughput": day_df["throughput_kbps"], "throughput_unit": "kbps",
                "prb_utilization": day_df["prb_utilization"], "rsrp_dbm": day_df["rsrp_dbm"], "sinr_db": day_df["sinr_db"],
                "drop_rate": day_df["drop_rate"], "ho_success_rate": day_df["ho_success_rate"],
                "users": day_df["users"], "traffic_mb": day_df["traffic_mb"],
            }
        )
        # 需要以 object 承载后续注入的非数值 / 空值（pandas 3 对 float 列赋字符串会报错）
        raw["throughput"] = raw["throughput"].astype(object)
        raw["tech"] = raw["tech"].astype(object)
        for i in range(0, len(raw), 7):  # 每 7 行约 1 行使用 Mbps，制造单位不一致
            val = raw.at[i, "throughput"]
            if pd.notna(val):
                raw.at[i, "throughput"] = float(val) / 1000.0
                raw.at[i, "throughput_unit"] = "Mbps"
        orig_ts = raw["ts"].tolist()
        orig_cell = raw["cell_id"].tolist()
        hour = day_df["ts_utc"].dt.hour.to_numpy()
        avail = set(range(len(raw)))

        def pick(n: int, pred=None, avail=avail, rng=rng) -> list[int]:
            cands = [i for i in sorted(avail) if pred is None or pred(i)]
            chosen = rng.sample(cands, n)
            for i in chosen:
                avail.discard(i)
            return chosen

        # 1) 缺失整行：直接从原始文件剔除
        missing_idx = pick(2)
        for i in missing_idx:
            truth.append(_truth("missing_row", "PM", day, orig_cell[i], orig_ts[i], "row", "整行缺失（原始文件未写入）", rel))

        # 2) 非法比率 >100% 或负值
        specs = [("ho_success_rate", 1.25), ("drop_rate", 1.30)] if d_idx % 2 == 0 else [("prb_utilization", 1.20), ("drop_rate", -0.05)]
        for i, (col, val) in zip(pick(2), specs, strict=False):
            raw.at[i, col] = val
            truth.append(_truth("illegal_rate", "PM", day, orig_cell[i], orig_ts[i], col, f"{col}={val} 超出合法范围 [0,1]", rel))

        # 3) 单指标缺失（留空）
        for i, col in zip(pick(3), ["sinr_db", "rsrp_dbm", "users"], strict=False):
            raw.at[i, col] = np.nan
            truth.append(_truth("missing_value", "PM", day, orig_cell[i], orig_ts[i], col, "单指标缺失（空值）", rel))

        # 4) 时间戳 +8h 错位：只选 UTC 16~23 时，回退后仍落在本分区日
        for i in pick(2, lambda i, hour=hour: hour[i] >= 16):
            ts0 = pd.Timestamp(day_df.at[i, "ts_utc"])
            raw.at[i, "ts"] = (ts0 + pd.Timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
            truth.append(_truth("timestamp_shift", "PM", day, orig_cell[i], orig_ts[i], "ts", "时间戳被错误叠加 +8h，跨出文件分区日", rel))

        # 5) Schema 错误：未知制式、非数值吞吐量
        i1, i2 = pick(2)
        raw.at[i1, "tech"] = "WCDMA"
        truth.append(_truth("schema_error", "PM", day, orig_cell[i1], orig_ts[i1], "tech", "未知制式 WCDMA", rel))
        raw.at[i2, "throughput"] = "bad"
        truth.append(_truth("schema_error", "PM", day, orig_cell[i2], orig_ts[i2], "throughput", "吞吐量非数值: bad", rel))

        # 6) 完全重复：复制 3 条未修改行追加
        dup_idx = pick(3)
        for i in dup_idx:
            truth.append(_truth("duplicate", "PM", day, orig_cell[i], orig_ts[i], "row", "完全重复记录（追加副本）", rel))

        out = raw.drop(index=missing_idx).copy()
        if dup_idx:
            out = pd.concat([out, raw.loc[dup_idx]], ignore_index=True)
        out.to_csv(out_dir / "part.csv", index=False, columns=PM_RAW_COLUMNS, float_format="%.4f", lineterminator="\n")
    return truth


def _write_raw_cm(cells: pd.DataFrame, raw_dir, start: date, days: int, seed: int) -> list[dict[str, str]]:
    truth: list[dict[str, str]] = []
    scenario = next(sc for sc in SCENARIOS if sc["category"] == "config_regression")
    for d_idx in range(days):
        day = start + timedelta(days=d_idx)
        out_dir = raw_dir / "cm" / f"dt={day.isoformat()}"
        out_dir.mkdir(parents=True, exist_ok=True)
        df = cells[["cell_id", "tech", "tx_power_dbm", "tilt_deg", "neighbors", "band"]].copy()
        df.insert(0, "snapshot_date", day.isoformat())
        if scenario["start_day"] <= d_idx <= scenario["end_day"]:
            m = df["cell_id"] == scenario["cell_id"]
            df.loc[m, "tilt_deg"] = (df.loc[m, "tilt_deg"] + scenario["params"]["tilt_delta"]).round(1)
            df.loc[m, "tx_power_dbm"] = (df.loc[m, "tx_power_dbm"] + scenario["params"]["power_delta"]).round(1)
        # 每天注入 1 条重复 CM 快照
        dup = df.iloc[[0]].copy()
        truth.append(_truth("duplicate", "CM", day, dup.iloc[0]["cell_id"], f"{day.isoformat()}T00:00:00Z", "row", "CM 快照重复记录", f"dt={day.isoformat()}/part.csv"))
        out = pd.concat([df, dup], ignore_index=True)
        out.to_csv(out_dir / "part.csv", index=False, lineterminator="\n")
    return truth


ALARM_TEXT = {
    "小区退服": "小区退服，业务中断，请核查传输与供电",
    "链路劣化": "链路劣化，误码/时延升高",
    "高负荷": "小区高负荷，资源利用率超过门限",
    "邻区异常": "邻区配置缺失或异常，切换失败升高",
    "干扰升高": "上行干扰电平升高，信号质量下降",
    "硬件故障": "基站硬件故障告警",
}


def _write_raw_rdc(raw_dir, cells: pd.DataFrame, start: date, days: int, seed: int) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    rng = random.Random(seed * 7919 + 3)
    specs: list[dict[str, Any]] = []
    truth: list[dict[str, str]] = []

    def add(ts: datetime, cell_id: str, alarm_type: str, severity: str = "major") -> None:
        specs.append({"ts_utc": ts.astimezone(UTC), "cell_id": cell_id, "alarm_type": alarm_type, "severity": severity,
                      "alarm_text": ALARM_TEXT[alarm_type]})

    for sc in SCENARIOS:
        s = datetime.combine(start + timedelta(days=int(sc["start_day"])), datetime.min.time(), tzinfo=UTC)
        e = start + timedelta(days=int(sc["end_day"]))
        t = s
        while t.date() <= e:
            cat = sc["category"]
            if cat == "outage":
                add(t.replace(hour=0, minute=10), sc["cell_id"], "小区退服", "critical")
                add(t.replace(hour=0, minute=15), sc["cell_id"], "链路劣化", "major")
            elif cat == "congestion":
                add(t.replace(hour=12, minute=5), sc["cell_id"], "高负荷", "major")
            elif cat == "interference":
                add(t.replace(hour=10, minute=5), sc["cell_id"], "干扰升高", "major")
            elif cat == "neighbor_issue":
                add(t.replace(hour=8, minute=5), sc["cell_id"], "邻区异常", "major")
            elif cat == "config_regression":
                add(t.replace(hour=8, minute=5), sc["cell_id"], "链路劣化", "minor")
            t += timedelta(days=1)
    cell_ids = cells["cell_id"].tolist()
    bg_types = ["链路劣化", "高负荷", "邻区异常", "硬件故障"]
    for d_idx in range(days):
        day = start + timedelta(days=d_idx)
        for _ in range(2):
            h, m = rng.randint(0, 23), rng.randint(0, 59)
            add(datetime(day.year, day.month, day.day, h, m, tzinfo=UTC), rng.choice(cell_ids), rng.choice(bg_types), rng.choice(["minor", "major"]))
    specs.sort(key=lambda a: (a["ts_utc"], a["cell_id"], a["alarm_type"]))
    for i, s in enumerate(specs, start=1):
        s["alarm_id"] = f"ALM-{i:06d}"
    by_day: dict[str, list[dict[str, Any]]] = {}
    for s in specs:
        out = {"alarm_id": s["alarm_id"], "ts_utc": s["ts_utc"].strftime("%Y-%m-%dT%H:%M:%SZ"), "cell_id": s["cell_id"],
               "tech": cells.loc[cells["cell_id"] == s["cell_id"], "tech"].iloc[0], "alarm_type": s["alarm_type"],
               "severity": s["severity"], "alarm_text": s["alarm_text"]}
        day_s = out["ts_utc"][:10]
        if day_s >= start.isoformat() and day_s <= (start + timedelta(days=days - 1)).isoformat():
            by_day.setdefault(day_s, []).append(out)
    for day_s, rows in sorted(by_day.items()):
        out_dir = raw_dir / "rdc" / f"dt={day_s}"
        out_dir.mkdir(parents=True, exist_ok=True)
        dup = dict(rows[0])
        rel = f"dt={day_s}/part.jsonl"
        truth.append(_truth("duplicate", "RDC", date.fromisoformat(day_s), dup["cell_id"], dup["ts_utc"], "alarm_id", f"重复告警 {dup['alarm_id']}", rel))
        rows_out = rows + [dup]
        with (out_dir / "part.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
            for row in rows_out:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return truth, specs


def generate_data(settings: Settings, seed: int = DEFAULT_SEED, start_date: str | date = DEFAULT_START_DATE, days: int = DEFAULT_DAYS) -> dict[str, Any]:
    settings.ensure_dirs()
    start = date.fromisoformat(start_date) if isinstance(start_date, str) else start_date
    # 清理旧 raw
    for sub in ("pm", "cm", "rdc"):
        d = settings.raw_dir / sub
        if d.exists():
            for child in sorted(d.iterdir(), reverse=True):
                if child.is_dir():
                    for f in child.iterdir():
                        f.unlink()
                    child.rmdir()
    cells = build_cells(seed)
    cells_dir = settings.raw_dir / "master"
    cells_dir.mkdir(parents=True, exist_ok=True)
    cells.to_csv(cells_dir / "cells.csv", index=False, lineterminator="\n")
    pm = simulate_pm(cells, start, days, seed)
    truth = _write_raw_pm(pm, settings.raw_dir, start, days, seed)
    truth += _write_raw_cm(cells, settings.raw_dir, start, days, seed)
    rdc_truth, _alarms = _write_raw_rdc(settings.raw_dir, cells, start, days, seed)
    truth += rdc_truth
    end = start + timedelta(days=days - 1)
    scenarios = []
    for sc in SCENARIOS:
        s = start + timedelta(days=int(sc["start_day"]))
        e = start + timedelta(days=int(sc["end_day"]))
        scenarios.append({**{k: v for k, v in sc.items() if k != "params"}, "start_date": s.isoformat(), "end_date": e.isoformat(), "params": sc["params"]})
    payload = {"seed": seed, "start_date": start.isoformat(), "end_date": end.isoformat(), "days": days, "scenarios": scenarios, "dq_injections": truth}
    (settings.ground_truth_dir / "truth.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = {
        "seed": seed, "start_date": start.isoformat(), "end_date": end.isoformat(), "days": days, "report_date": end.isoformat(),
        "cells": int(len(cells)), "tech_counts": {k: int(v) for k, v in cells["tech"].value_counts().sort_index().items()},
        "pm_hourly_rows_expected": int(len(cells) * days * 24),
    }
    settings.manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        **manifest, "dq_injection_count": len(truth), "dq_injection_types": sorted({t["issue_type"] for t in truth}),
        "scenario_count": len(scenarios), "scenario_categories": sorted({s["category"] for s in scenarios}),
    }
