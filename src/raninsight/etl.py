"""Python + pandas ETL：schema 校验 → 去重 → 时间戳对齐 → 单位统一 → 范围校验 → 时间轴对齐 → 缺失插补 → 标记可疑 KPI。"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from raninsight.config import LOCAL_OFFSET_HOURS, PM_METRICS, Settings
from raninsight.logging_utils import get_logger

PM_RAW_REQUIRED = [
    "ts", "cell_id", "tech", "throughput", "throughput_unit", "prb_utilization", "rsrp_dbm", "sinr_db",
    "drop_rate", "ho_success_rate", "users", "traffic_mb",
]
PM_NUMERIC_RAW = ["throughput", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate", "ho_success_rate", "users", "traffic_mb"]
CM_REQUIRED = ["snapshot_date", "cell_id", "tech", "tx_power_dbm", "tilt_deg", "neighbors", "band"]
RDC_REQUIRED = ["alarm_id", "ts_utc", "cell_id", "tech", "alarm_type", "severity", "alarm_text"]
RDC_TYPES = {"小区退服", "链路劣化", "高负荷", "邻区异常", "干扰升高", "硬件故障"}
RDC_SEVERITIES = {"critical", "major", "minor"}
BANDS_BY_TECH = {"LTE": {"B3", "B41"}, "NR": {"n41", "n78"}, "GSM": {"900", "1800"}}
AUDIT_COLUMNS = [
    "dataset", "step", "step_order", "rows_before", "rows_after", "repaired", "quarantined", "added",
    "issues_detected", "issue_ratio", "duration_ms",
]
DQ_COLUMNS = ["dq_id", "dataset", "date", "issue_type", "cell_id", "ts_utc", "column", "detail", "action", "source_file"]


def _norm_ts(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    try:
        ts = pd.Timestamp(text)
        if pd.isna(ts):
            return text
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)
        return ts.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return text


class AuditCollector:
    def __init__(self, dataset: str) -> None:
        self.dataset = dataset
        self.rows: list[dict[str, Any]] = []
        self.order = 0

    def add(self, step: str, before: int, after: int, *, repaired: int = 0, quarantined: int = 0, added: int = 0, issues: int = 0, ms: float = 0.0) -> None:
        self.order += 1
        self.rows.append(
            {
                "dataset": self.dataset, "step": step, "step_order": self.order, "rows_before": int(before), "rows_after": int(after),
                "repaired": int(repaired), "quarantined": int(quarantined), "added": int(added), "issues_detected": int(issues),
                "issue_ratio": round(float(issues) / max(int(before), 1), 6), "duration_ms": round(float(ms), 3),
            }
        )

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=AUDIT_COLUMNS)


class DQCollector:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self._seen: set[str] = set()

    def add(self, dataset: str, day_s: str, issue_type: str, cell_id: Any, ts_utc: Any, column: str, detail: str, action: str, source_file: str = "") -> None:
        cell = "" if cell_id is None or (isinstance(cell_id, float) and pd.isna(cell_id)) else str(cell_id)
        ts = _norm_ts(ts_utc)
        key = "|".join([dataset, day_s, issue_type, cell, ts, column, detail, source_file])
        dq_id = "DQ-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10].upper()
        if dq_id in self._seen:
            return
        self._seen.add(dq_id)
        self.rows.append(
            {"dq_id": dq_id, "dataset": dataset, "date": day_s, "issue_type": issue_type, "cell_id": cell, "ts_utc": ts,
             "column": column, "detail": detail, "action": action, "source_file": source_file}
        )

    def frame(self) -> pd.DataFrame:
        if not self.rows:
            return pd.DataFrame(columns=DQ_COLUMNS)
        return pd.DataFrame(self.rows, columns=DQ_COLUMNS).sort_values(["date", "issue_type", "cell_id", "ts_utc"]).reset_index(drop=True)


def _read_raw_csv_dir(src_root: Path, dataset: str) -> pd.DataFrame:
    files = sorted(src_root.glob("dt=*/part.csv"))
    frames = []
    for f in files:
        part = f.parent.name[3:]
        df = pd.read_csv(f, dtype=str, keep_default_na=False, na_values=[])
        df["_source_file"] = f"dt={part}/{f.name}"
        df["_partition_date"] = part
        frames.append(df)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _read_raw_rdc(src_root: Path) -> pd.DataFrame:
    files = sorted(src_root.glob("dt=*/part.jsonl"))
    rows = []
    for f in files:
        part = f.parent.name[3:]
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                obj = {"_parse_error": "invalid json", "raw": line}
            obj["_source_file"] = f"dt={part}/{f.name}"
            obj["_partition_date"] = part
            rows.append(obj)
    return pd.DataFrame(rows)


def convert_to_kbps(values: pd.Series, units: pd.Series) -> pd.Series:
    """将吞吐量统一换算为 kbps：Mbps × 1000，kbps 保持不变。"""
    out = pd.to_numeric(values, errors="coerce").astype(float)
    mbps = units.astype(str).str.strip().str.lower() == "mbps"
    out.loc[mbps] = out.loc[mbps] * 1000.0
    return out


# ---------------------------------------------------------------------------
# PM ETL
# ---------------------------------------------------------------------------
def etl_pm(settings: Settings, cells: pd.DataFrame, manifest: dict[str, Any]) -> dict[str, Any]:
    log = get_logger()
    t_all = time.perf_counter()
    audit = AuditCollector("PM")
    dq = DQCollector()
    quarantine_frames: list[pd.DataFrame] = []
    master_tech = dict(zip(cells["cell_id"], cells["tech"], strict=False))

    # 0) 读取 raw
    raw = _read_raw_csv_dir(settings.raw_dir / "pm", "PM")
    raw_rows = len(raw)
    settings.bronze_dir.mkdir(parents=True, exist_ok=True)
    raw.to_parquet(settings.bronze_dir / "pm_raw.parquet", index=False)
    audit.add("extract", raw_rows, raw_rows, ms=(time.perf_counter() - t_all) * 1000)

    # 1) schema 校验
    t = time.perf_counter()
    before = len(raw)
    missing_cols = [c for c in PM_RAW_REQUIRED if c not in raw.columns]
    if missing_cols:
        raise ValueError(f"PM 原始数据缺少必需列: {missing_cols}")
    df = raw.copy()
    for c in ("ts", "cell_id", "tech", "throughput", "throughput_unit"):
        df[c] = df[c].fillna("").astype(str)
    for c in PM_NUMERIC_RAW:
        df[c] = df[c].fillna("").astype(str)

    bad_reason: dict[int, tuple[str, str]] = {}
    valid_cell = df["cell_id"].isin(master_tech)
    for i in df.index[~valid_cell]:
        bad_reason[int(i)] = ("cell_id", f"未知小区 {df.at[i, 'cell_id']}")
    for i in df.index[valid_cell]:
        row = df.loc[i]
        if row["tech"] not in {"LTE", "NR", "GSM"} or master_tech.get(row["cell_id"]) != row["tech"]:
            bad_reason[int(i)] = ("tech", f"未知制式或与主数据不一致: {row['tech']} (cell={row['cell_id']})")
        elif row["throughput_unit"] not in {"kbps", "Mbps"}:
            bad_reason[int(i)] = ("throughput_unit", f"未知吞吐量单位: {row['throughput_unit']}")
    for c in PM_NUMERIC_RAW:
        coerced = pd.to_numeric(df[c].replace("", np.nan), errors="coerce")
        nonempty = df[c].str.strip().ne("")
        bad = nonempty & coerced.isna()
        for i in df.index[bad]:
            bad_reason.setdefault(int(i), (c, f"{c} 非数值: {df.at[i, c]}"))
        df[c] = coerced
    bad_idx = sorted(bad_reason)
    for i in bad_idx:
        r = df.loc[i]
        col, detail = bad_reason[i]
        dq.add("PM", r["_partition_date"], "schema_error", r["cell_id"], r["ts"], col, detail, "quarantined", r["_source_file"])
    if bad_idx:
        q = df.loc[bad_idx].copy()
        q["_quarantine_reason"] = "schema_error"
        quarantine_frames.append(q)
    valid = df.drop(index=bad_idx).reset_index(drop=True)
    audit.add("schema_check", before, len(valid), quarantined=len(bad_idx), issues=len(bad_idx), ms=(time.perf_counter() - t) * 1000)

    # 2) 去重（全部业务列完全一致视为重复）
    t = time.perf_counter()
    before = len(valid)
    compare_cols = PM_RAW_REQUIRED
    dup_mask = valid.duplicated(subset=compare_cols, keep="first")
    for i in valid.index[dup_mask]:
        r = valid.loc[i]
        dq.add("PM", r["_partition_date"], "duplicate", r["cell_id"], r["ts"], "row", "完全重复记录，保留首条", "deduplicated", r["_source_file"])
    valid = valid.loc[~dup_mask].reset_index(drop=True)
    audit.add("deduplicate", before, len(valid), repaired=int(dup_mask.sum()), issues=int(dup_mask.sum()), ms=(time.perf_counter() - t) * 1000)

    # 3) 时间戳对齐：分区内 ±8h 修复，非整点/越界隔离
    t = time.perf_counter()
    before = len(valid)
    parsed = pd.to_datetime(valid["ts"], utc=True, errors="coerce")
    parsed_naive = parsed.dt.tz_convert("UTC").dt.tz_localize(None)
    keep_idx: list[int] = []
    new_ts: dict[int, pd.Timestamp] = {}
    q_idx: list[int] = []
    repaired = 0
    for i in valid.index:
        r = valid.loc[i]
        p = parsed_naive.loc[i]
        part = pd.Timestamp(r["_partition_date"])
        if pd.isna(p) or pd.Timestamp(p).minute != 0 or pd.Timestamp(p).second != 0:
            dq.add("PM", r["_partition_date"], "timestamp_invalid", r["cell_id"], r["ts"], "ts", f"时间戳非法或非整点: {r['ts']}", "quarantined", r["_source_file"])
            q_idx.append(int(i))
            continue
        p = pd.Timestamp(p)
        if p.date() == part.date():
            keep_idx.append(int(i))
            new_ts[int(i)] = p
            continue
        fixed = None
        for cand in (p - pd.Timedelta(hours=8), p + pd.Timedelta(hours=8)):
            if cand.date() == part.date():
                fixed = cand
                break
        if fixed is not None:
            keep_idx.append(int(i))
            new_ts[int(i)] = fixed
            repaired += 1
            dq.add("PM", r["_partition_date"], "timestamp_shift", r["cell_id"], fixed.strftime("%Y-%m-%dT%H:%M:%SZ"), "ts",
                   f"时间戳与分区日错位 8 小时（原始 {r['ts']}），已回退 8 小时", "repaired", r["_source_file"])
        else:
            dq.add("PM", r["_partition_date"], "timestamp_invalid", r["cell_id"], r["ts"], "ts", "时间戳超出分区日且无法按 ±8h 修复", "quarantined", r["_source_file"])
            q_idx.append(int(i))
    if q_idx:
        q = valid.loc[q_idx].copy()
        q["_quarantine_reason"] = "timestamp_invalid"
        quarantine_frames.append(q)
    valid = valid.loc[keep_idx].reset_index(drop=True)
    valid["ts_utc"] = [new_ts[i] for i in keep_idx]
    audit.add("timestamp_align", before, len(valid), repaired=repaired, quarantined=len(q_idx), issues=repaired + len(q_idx), ms=(time.perf_counter() - t) * 1000)

    # 4) 统一单位：Mbps → kbps
    t = time.perf_counter()
    before = len(valid)
    needs = (valid["throughput_unit"] == "Mbps") & valid["throughput"].notna()
    valid["throughput"] = convert_to_kbps(valid["throughput"], valid["throughput_unit"])
    for day_s, cnt in valid.loc[needs].groupby("_partition_date").size().items():
        dq.add("PM", day_s, "unit_mixed", "", f"{day_s}T00:00:00Z", "throughput,throughput_unit", f"{int(cnt)} 行吞吐量单位为 Mbps，已换算为 kbps（×1000）", "unified_to_kbps", "")
    valid["throughput_unit"] = "kbps"
    valid = valid.rename(columns={"throughput": "throughput_kbps"})
    audit.add("unit_unify", before, len(valid), repaired=int(needs.sum()), issues=int(needs.sum()), ms=(time.perf_counter() - t) * 1000)

    # 5) 合法范围校验：rate >100% 或负值、越界值隔离
    t = time.perf_counter()
    before = len(valid)
    rate_cols = ["prb_utilization", "drop_rate", "ho_success_rate"]
    bounds = {
        "throughput_kbps": (0.0, 1_000_000.0), "rsrp_dbm": (-140.0, -30.0), "sinr_db": (-30.0, 40.0),
        "users": (0.0, 5000.0), "traffic_mb": (0.0, 500000.0),
    }
    bad_cols: dict[int, list[str]] = {}
    bad_has_rate: dict[int, bool] = {}
    for c in rate_cols:
        v = valid[c]
        bad = v.notna() & ((v < 0) | (v > 1))
        for i in valid.index[bad]:
            bad_cols.setdefault(int(i), []).append(f"{c}={v.loc[i]}")
            bad_has_rate[int(i)] = True
    for c, (lo, hi) in bounds.items():
        v = valid[c]
        bad = v.notna() & ((v < lo) | (v > hi))
        for i in valid.index[bad]:
            bad_cols.setdefault(int(i), []).append(f"{c}={v.loc[i]}")
            bad_has_rate.setdefault(int(i), False)
    q_idx = sorted(bad_cols)
    for i in q_idx:
        r = valid.loc[i]
        itype = "illegal_rate" if bad_has_rate.get(i, False) else "out_of_range"
        detail = ("非法比率（合法范围 0~1）: " if itype == "illegal_rate" else "指标超出合法范围: ") + "; ".join(bad_cols[i])
        dq.add("PM", r["_partition_date"], itype, r["cell_id"], r["ts_utc"].strftime("%Y-%m-%dT%H:%M:%SZ"), ",".join(x.split("=")[0] for x in bad_cols[i]), detail, "quarantined", r["_source_file"])
    if q_idx:
        q = valid.loc[q_idx].copy()
        q["_quarantine_reason"] = "illegal_value"
        quarantine_frames.append(q)
    valid = valid.drop(index=q_idx).reset_index(drop=True)
    audit.add("range_validate", before, len(valid), quarantined=len(q_idx), issues=len(q_idx), ms=(time.perf_counter() - t) * 1000)

    # 6) 对齐时间轴：补齐 50 小区 × 30 天 × 24 小时网格
    t = time.perf_counter()
    before = len(valid)
    start = date.fromisoformat(manifest["start_date"])
    all_dates = [start + timedelta(days=i) for i in range(int(manifest["days"]))]
    times = [pd.Timestamp(d) + pd.Timedelta(hours=h) for d in all_dates for h in range(24)]
    grid_idx = pd.MultiIndex.from_product([cells["cell_id"].tolist(), times], names=["cell_id", "ts_utc"]).to_frame(index=False)
    grid = grid_idx.merge(cells[["cell_id", "tech"]], on="cell_id", how="left")
    payload_cols = ["cell_id", "ts_utc", "throughput_kbps", "prb_utilization", "rsrp_dbm", "sinr_db", "drop_rate", "ho_success_rate", "users", "traffic_mb", "_source_file"]
    grid = grid.merge(valid[payload_cols], on=["cell_id", "ts_utc"], how="left", indicator=True)
    grid["is_added_row"] = grid["_merge"] == "left_only"
    added_mask = grid["is_added_row"].to_numpy()
    for i in np.where(added_mask)[0]:
        r = grid.iloc[i]
        dq.add("PM", r["ts_utc"].strftime("%Y-%m-%d"), "missing_row", r["cell_id"], r["ts_utc"].strftime("%Y-%m-%dT%H:%M:%SZ"), "row", "原始数据缺少该小区小时记录，已在时间轴对齐时补齐并插补", "imputed", "")
    grid = grid.drop(columns=["_merge"]).sort_values(["cell_id", "ts_utc"]).reset_index(drop=True)
    audit.add("time_axis_align", before, len(grid), added=int(added_mask.sum()), issues=int(added_mask.sum()), ms=(time.perf_counter() - t) * 1000)

    # 7) 缺失值处理：按小区线性插补（最多 2 小时），剩余用小区中位数，全部标记
    t = time.perf_counter()
    before = len(grid)
    added_col = grid["is_added_row"].to_numpy()
    imputed_flags = np.zeros((len(grid), len(PM_METRICS)), dtype=bool)
    missing_value_issues = 0
    for mi, m in enumerate(PM_METRICS):
        orig_missing = grid[m].isna().to_numpy()
        filled_values = []
        for _, grp in grid.groupby("cell_id", sort=False):
            pos = grp.index.to_numpy()
            s = grp[m].astype(float)
            med = float(s.median()) if s.notna().any() else 0.0
            interp = s.interpolate(method="linear", limit=2, limit_area="inside").fillna(med)
            filled_values.append(pd.Series(interp.to_numpy(), index=pos))
        col = pd.concat(filled_values).sort_index().to_numpy()
        grid[m] = col
        flag = orig_missing & (~np.isnan(col))
        imputed_flags[:, mi] = flag
        grid[f"imputed_{m}"] = flag
        # 仅对“原始存在的行中的单指标缺失”记录 DQ；整行缺失由 missing_row 记录
        for pos in np.where(orig_missing & (~added_col))[0]:
            r = grid.iloc[pos]
            dq.add("PM", r["ts_utc"].strftime("%Y-%m-%d"), "missing_value", r["cell_id"], r["ts_utc"].strftime("%Y-%m-%dT%H:%M:%SZ"), m,
                   f"单指标缺失（{m}），已用{'线性插补' if flag[pos] else '缺失'}填充并标记", "imputed", r["_source_file"] if isinstance(r["_source_file"], str) else "")
            missing_value_issues += 1
    grid["is_imputed"] = imputed_flags.any(axis=1)
    metrics_arr = np.array(PM_METRICS)
    grid["imputed_metrics"] = [";".join(metrics_arr[row]) for row in imputed_flags]
    audit.add("missing_impute", before, len(grid), repaired=int(imputed_flags.sum()), issues=int(grid["is_imputed"].sum()), ms=(time.perf_counter() - t) * 1000)

    # 8) 业务规则标记可疑 KPI（统计异常在分析阶段做）
    t = time.perf_counter()
    before = len(grid)
    valid_obs = ~grid["imputed_throughput_kbps"].astype(bool)
    med_thpt = grid.loc[valid_obs].groupby("cell_id")["throughput_kbps"].median()
    thpt_med = grid["cell_id"].map(med_thpt).fillna(1.0)
    conds = [
        ((grid["prb_utilization"] > 0.95) & ~grid["imputed_prb_utilization"]).to_numpy(),
        ((grid["rsrp_dbm"] < -115) & ~grid["imputed_rsrp_dbm"]).to_numpy(),
        ((grid["sinr_db"] < 0) & ~grid["imputed_sinr_db"]).to_numpy(),
        ((grid["drop_rate"] > 0.15) & ~grid["imputed_drop_rate"]).to_numpy(),
        ((grid["ho_success_rate"] < 0.85) & ~grid["imputed_ho_success_rate"]).to_numpy(),
        ((grid["throughput_kbps"] < 0.05 * thpt_med) & ~grid["imputed_throughput_kbps"]).to_numpy(),
    ]
    labels = ["PRB利用率>95%", "RSRP<-115dBm", "SINR<0dB", "掉话率>15%", "切换成功率<85%", "吞吐量<小区中位数5%"]
    reasons: list[str] = []
    any_flag = np.zeros(len(grid), dtype=bool)
    for idx in range(len(grid)):
        rlist = [labels[k] for k in range(len(labels)) if conds[k][idx]]
        if rlist:
            any_flag[idx] = True
        reasons.append("；".join(rlist))
    grid["suspicious_flag"] = any_flag
    grid["suspicious_reason"] = reasons
    audit.add("flag_suspicious_kpi", before, len(grid), issues=int(any_flag.sum()), ms=(time.perf_counter() - t) * 1000)

    # 整理输出列
    grid["date"] = grid["ts_utc"].dt.strftime("%Y-%m-%d")
    grid["hour"] = grid["ts_utc"].dt.hour.astype(int)
    grid["local_hour"] = ((grid["hour"] + LOCAL_OFFSET_HOURS) % 24).astype(int)
    keep = (
        ["ts_utc", "date", "hour", "local_hour", "cell_id", "tech"] + PM_METRICS
        + [f"imputed_{m}" for m in PM_METRICS] + ["is_imputed", "imputed_metrics", "is_added_row", "suspicious_flag", "suspicious_reason", "_source_file"]
    )
    pm = grid[keep].copy()
    quarantine = pd.concat(quarantine_frames, ignore_index=True) if quarantine_frames else pd.DataFrame()
    log.info("PM ETL 完成：原始 %d 行，输出 %d 行，隔离 %d 行，耗时 %.1f ms", raw_rows, len(pm), len(quarantine), (time.perf_counter() - t_all) * 1000)
    return {"pm": pm, "audit": audit.frame(), "dq": dq.frame(), "quarantine": quarantine}


# ---------------------------------------------------------------------------
# CM ETL
# ---------------------------------------------------------------------------
def etl_cm(settings: Settings, cells: pd.DataFrame) -> dict[str, Any]:
    log = get_logger()
    t_all = time.perf_counter()
    audit = AuditCollector("CM")
    dq = DQCollector()
    quarantine_frames: list[pd.DataFrame] = []
    master_tech = dict(zip(cells["cell_id"], cells["tech"], strict=False))
    raw = _read_raw_csv_dir(settings.raw_dir / "cm", "CM")
    raw_rows = len(raw)
    settings.bronze_dir.mkdir(parents=True, exist_ok=True)
    raw.to_parquet(settings.bronze_dir / "cm_raw.parquet", index=False)
    audit.add("extract", raw_rows, raw_rows, ms=(time.perf_counter() - t_all) * 1000)

    # schema 校验
    t = time.perf_counter()
    before = len(raw)
    missing_cols = [c for c in CM_REQUIRED if c not in raw.columns]
    if missing_cols:
        raise ValueError(f"CM 原始数据缺少必需列: {missing_cols}")
    df = raw.copy()
    for c in CM_REQUIRED:
        df[c] = df[c].fillna("").astype(object)
    bad: dict[int, tuple[str, str]] = {}
    for i in df.index:
        r = df.loc[i]
        day = pd.to_datetime(r["snapshot_date"], errors="coerce")
        power = pd.to_numeric(r["tx_power_dbm"], errors="coerce")
        tilt = pd.to_numeric(r["tilt_deg"], errors="coerce")
        nids = [x.strip() for x in r["neighbors"].split(";") if x.strip()]
        if pd.isna(day):
            bad[int(i)] = ("snapshot_date", f"日期非法: {r['snapshot_date']}")
        elif r["cell_id"] not in master_tech:
            bad[int(i)] = ("cell_id", f"未知小区: {r['cell_id']}")
        elif master_tech.get(r["cell_id"]) != r["tech"]:
            bad[int(i)] = ("tech", f"制式与主数据不一致: {r['tech']}")
        elif pd.isna(power) or not 20 <= power <= 60:
            bad[int(i)] = ("tx_power_dbm", f"发射功率非法: {r['tx_power_dbm']}（合法 20~60 dBm）")
        elif pd.isna(tilt) or not 0 <= tilt <= 15:
            bad[int(i)] = ("tilt_deg", f"天线倾角非法: {r['tilt_deg']}（合法 0~15°）")
        elif r["band"] not in BANDS_BY_TECH.get(r["tech"], set()):
            bad[int(i)] = ("band", f"频段 {r['band']} 与制式 {r['tech']} 不匹配")
        elif any(n not in master_tech or master_tech.get(n) != r["tech"] for n in nids):
            bad[int(i)] = ("neighbors", f"邻区表含未知或跨制式小区: {r['neighbors']}")
        else:
            df.at[i, "snapshot_date"] = day.strftime("%Y-%m-%d")
            df.at[i, "tx_power_dbm"] = float(power)
            df.at[i, "tilt_deg"] = float(tilt)
    for i, (col, detail) in sorted(bad.items()):
        r = df.loc[i]
        dq.add("CM", r["_partition_date"] or r["snapshot_date"], "schema_error", r["cell_id"], f"{r['snapshot_date']}T00:00:00Z", col, detail, "quarantined", r["_source_file"])
    if bad:
        q = df.loc[sorted(bad)].copy()
        q["_quarantine_reason"] = "schema_error"
        quarantine_frames.append(q)
    valid = df.drop(index=sorted(bad)).reset_index(drop=True)
    audit.add("schema_check", before, len(valid), quarantined=len(bad), issues=len(bad), ms=(time.perf_counter() - t) * 1000)

    # 去重：(snapshot_date, cell_id) 保留首条
    t = time.perf_counter()
    before = len(valid)
    dup = valid.duplicated(subset=["snapshot_date", "cell_id"], keep="first")
    for i in valid.index[dup]:
        r = valid.loc[i]
        dq.add("CM", r["snapshot_date"], "duplicate", r["cell_id"], f"{r['snapshot_date']}T00:00:00Z", "cell_id", "CM 快照 (snapshot_date, cell_id) 重复，保留首条", "deduplicated", r["_source_file"])
    valid = valid.loc[~dup].reset_index(drop=True)
    audit.add("deduplicate", before, len(valid), repaired=int(dup.sum()), issues=int(dup.sum()), ms=(time.perf_counter() - t) * 1000)

    cm = valid[["snapshot_date", "cell_id", "tech", "tx_power_dbm", "tilt_deg", "neighbors", "band"]].copy().sort_values(["snapshot_date", "cell_id"]).reset_index(drop=True)
    log.info("CM ETL 完成：原始 %d 行，输出 %d 行", raw_rows, len(cm))
    quarantine = pd.concat(quarantine_frames, ignore_index=True) if quarantine_frames else pd.DataFrame()
    return {"cm": cm, "audit": audit.frame(), "dq": dq.frame(), "quarantine": quarantine}


# ---------------------------------------------------------------------------
# RDC ETL
# ---------------------------------------------------------------------------
def etl_rdc(settings: Settings, cells: pd.DataFrame) -> dict[str, Any]:
    log = get_logger()
    t_all = time.perf_counter()
    audit = AuditCollector("RDC")
    dq = DQCollector()
    quarantine_frames: list[pd.DataFrame] = []
    master_tech = dict(zip(cells["cell_id"], cells["tech"], strict=False))
    raw = _read_raw_rdc(settings.raw_dir / "rdc")
    raw_rows = len(raw)
    settings.bronze_dir.mkdir(parents=True, exist_ok=True)
    raw.to_parquet(settings.bronze_dir / "rdc_raw.parquet", index=False)
    audit.add("extract", raw_rows, raw_rows, ms=(time.perf_counter() - t_all) * 1000)

    t = time.perf_counter()
    before = len(raw)
    df = raw.copy()
    for c in RDC_REQUIRED + ["_partition_date"]:
        if c not in df.columns:
            df[c] = ""
        df[c] = df[c].fillna("").astype(str)
    bad: dict[int, tuple[str, str]] = {}
    ts_values: dict[int, str] = {}
    for i in df.index:
        r = df.loc[i]
        ts = pd.to_datetime(r["ts_utc"], utc=True, errors="coerce")
        if r.get("_parse_error", "") or pd.isna(ts):
            bad[int(i)] = ("ts_utc", f"时间戳非法: {r['ts_utc']}")
        elif r["cell_id"] not in master_tech:
            bad[int(i)] = ("cell_id", f"未知小区: {r['cell_id']}")
        elif master_tech.get(r["cell_id"]) != r["tech"]:
            bad[int(i)] = ("tech", f"制式与主数据不一致: {r['tech']}")
        elif r["alarm_type"] not in RDC_TYPES:
            bad[int(i)] = ("alarm_type", f"未知告警类型: {r['alarm_type']}")
        elif r["severity"] not in RDC_SEVERITIES:
            bad[int(i)] = ("severity", f"非法告警级别: {r['severity']}")
        else:
            ts_values[int(i)] = ts.tz_convert("UTC").tz_localize(None).strftime("%Y-%m-%dT%H:%M:%SZ")
    for i, (col, detail) in sorted(bad.items()):
        r = df.loc[i]
        dq.add("RDC", r["_partition_date"], "schema_error", r["cell_id"], r["ts_utc"], col, detail, "quarantined", r["_source_file"])
    if bad:
        q = df.loc[sorted(bad)].copy()
        q["_quarantine_reason"] = "schema_error"
        quarantine_frames.append(q)
    valid = df.drop(index=sorted(bad)).reset_index(drop=True)
    valid["ts_utc"] = [ts_values[o] for o in df.index.difference(sorted(bad))]
    audit.add("schema_check", before, len(valid), quarantined=len(bad), issues=len(bad), ms=(time.perf_counter() - t) * 1000)

    t = time.perf_counter()
    before = len(valid)
    dup = valid.duplicated(subset=["alarm_id"], keep="first")
    for i in valid.index[dup]:
        r = valid.loc[i]
        dq.add("RDC", r["ts_utc"][:10], "duplicate", r["cell_id"], r["ts_utc"], "alarm_id", f"告警编号 {r['alarm_id']} 重复，保留首条", "deduplicated", r["_source_file"])
    valid = valid.loc[~dup].reset_index(drop=True)
    audit.add("deduplicate", before, len(valid), repaired=int(dup.sum()), issues=int(dup.sum()), ms=(time.perf_counter() - t) * 1000)
    valid["date"] = valid["ts_utc"].str.slice(0, 10)
    rdc = valid[["alarm_id", "ts_utc", "date", "cell_id", "tech", "alarm_type", "severity", "alarm_text"]].sort_values(["ts_utc", "alarm_id"]).reset_index(drop=True)
    log.info("RDC ETL 完成：原始 %d 行，输出 %d 行", raw_rows, len(rdc))
    quarantine = pd.concat(quarantine_frames, ignore_index=True) if quarantine_frames else pd.DataFrame()
    return {"rdc": rdc, "audit": audit.frame(), "dq": dq.frame(), "quarantine": quarantine}


def enrich_pm_with_cm(pm: pd.DataFrame, cm: pd.DataFrame, audit: AuditCollector | None = None) -> pd.DataFrame:
    """按 (date, cell_id) 将 CM 日快照关联到 PM 小时表，并记录 join 审计。"""
    t = time.perf_counter()
    before = len(pm)
    cfg = cm.rename(columns={"snapshot_date": "date"})[["date", "cell_id", "tx_power_dbm", "tilt_deg", "neighbors", "band"]]
    merged = pm.merge(cfg, on=["date", "cell_id"], how="left", validate="many_to_one")
    unmatched = int(merged["tx_power_dbm"].isna().sum())
    if audit is not None:
        audit.add("join_cm", before, len(merged), issues=unmatched, ms=(time.perf_counter() - t) * 1000)
    return merged
