"""PM 性能事实加工：每个变换为独立步骤，输出 etl_step_metrics / dq_issues / quarantine_records / mapping_lineage。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ranops.config import Settings, fmt_ts
from ranops.contracts import ContractRegistry
from ranops.etl.audit import (
    StepAudit,
    StepTimer,
    concat_quarantine,
    make_dq_issue,
    make_quarantine_record,
)
from ranops.storage.dictionary import DataDictionary

BRONZE_EXTRA_COLS = ["_source_file", "_file_missing_cols", "_file_extra_cols"]
LINEAGE_COLUMNS = [
    "lineage_id", "date", "dataset", "mapping_type", "raw_field", "canonical_field", "source_system",
    "source_value", "target_value", "source_unit", "canonical_unit", "time_zone", "formula", "detail",
    "records_affected",
]


@dataclass
class PMResult:
    silver: pd.DataFrame
    audits: list[StepAudit] = field(default_factory=list)
    dq_issues: list[dict[str, Any]] = field(default_factory=list)
    quarantine: pd.DataFrame = field(default_factory=pd.DataFrame)
    quarantine_records: list[dict[str, Any]] = field(default_factory=list)
    lineage: list[dict[str, Any]] = field(default_factory=list)
    bronze_rows: int = 0
    raw_rows: int = 0


@dataclass
class PMState:
    settings: Settings
    contracts: ContractRegistry
    dictionary: DataDictionary
    target_date: date
    cells: pd.DataFrame
    bronze: pd.DataFrame
    raw_rows: int
    audits: list[StepAudit] = field(default_factory=list)
    step_order: int = 0
    df: pd.DataFrame = field(default_factory=pd.DataFrame)
    dq_rows: list[dict[str, Any]] = field(default_factory=list)
    quarantines: list[pd.DataFrame] = field(default_factory=list)
    quarantine_records: list[dict[str, Any]] = field(default_factory=list)
    lineage: list[dict[str, Any]] = field(default_factory=list)
    excluded_keys: set[tuple[str, pd.Timestamp]] = field(default_factory=set)
    added_keys: list[tuple[str, pd.Timestamp]] = field(default_factory=list)

    @property
    def day_s(self) -> str:
        return self.target_date.isoformat()

    def audit(self, dataset: str, step: str, before: int, after: int, ms: float, **kw: Any) -> None:
        self.step_order += 1
        self.audits.append(
            StepAudit(target_date=self.day_s, dataset=dataset, step=step, step_order=self.step_order, rows_before=before, rows_after=after, duration_ms=ms, **kw)
        )

    def quarantine(self, rows: pd.DataFrame, reason: str, step: str, issue_type: str, detail: str) -> None:
        if rows.empty:
            return
        q = rows.copy()
        q["_quarantine_reason"] = reason
        q["_quarantine_step"] = step
        self.quarantines.append(q)

    def add_lineage(
        self, mapping_type: str, raw_field: str, canonical_field: str, *, source_system: str = "OSS-PM",
        source_value: str = "", target_value: str = "", source_unit: str = "", canonical_unit: str = "",
        time_zone: str = "", formula: str = "", detail: str = "", records_affected: int = 0,
    ) -> None:
        key = "|".join([self.day_s, mapping_type, raw_field, canonical_field, source_value, target_value, source_unit, canonical_unit, formula, detail])
        lid = "LN-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12].upper()
        self.lineage.append(
            {
                "lineage_id": lid, "date": self.day_s, "dataset": "pm", "mapping_type": mapping_type,
                "raw_field": raw_field, "canonical_field": canonical_field, "source_system": source_system,
                "source_value": source_value, "target_value": target_value, "source_unit": source_unit,
                "canonical_unit": canonical_unit, "time_zone": time_zone, "formula": formula,
                "detail": detail, "records_affected": int(records_affected),
            }
        )


def extract_pm_bronze(settings: Settings, target_date: date, raw_columns: list[str] | None = None) -> tuple[pd.DataFrame, int, int]:
    """读取当日全部原始 CSV 分片（含列结构损坏分片）。"""
    day = target_date.isoformat()
    src_dir = settings.raw_dir / "pm" / f"dt={day}"
    files = sorted(src_dir.glob("*.csv")) if src_dir.exists() else []
    raw_columns = raw_columns or []
    frames: list[pd.DataFrame] = []
    for f in files:
        raw = pd.read_csv(f, dtype=str, keep_default_na=False, na_values=[])
        cols = list(raw.columns)
        missing = [c for c in raw_columns if c not in cols]
        extra = [c for c in cols if c not in raw_columns]
        for c in raw_columns:
            if c not in raw.columns:
                raw[c] = ""
        out = raw[raw_columns].copy()
        out["_source_file"] = f"dt={day}/{f.name}"
        out["_file_missing_cols"] = ",".join(missing)
        out["_file_extra_cols"] = ",".join(extra)
        frames.append(out)
    if frames:
        bronze = pd.concat(frames, ignore_index=True)
    else:
        bronze = pd.DataFrame(columns=raw_columns + BRONZE_EXTRA_COLS)
    return bronze, len(bronze), len(files)


def _write_bronze(settings: Settings, target_date: date, bronze: pd.DataFrame) -> Path:
    path = settings.bronze_dir / "pm_raw" / f"dt={target_date.isoformat()}" / "part.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    bronze.to_parquet(tmp, index=False, engine="pyarrow")
    tmp.replace(path)
    return path


# ---------------------------------------------------------------------------
# 独立步骤 1：Schema 与关键维度校验
# ---------------------------------------------------------------------------
def step_pm_schema_validation(state: PMState) -> None:
    t = StepTimer()
    before = len(state.bronze)
    df = state.bronze.copy().reset_index(drop=True)
    contract_cols = state.contracts.raw_columns("pm")
    for c in contract_cols + BRONZE_EXTRA_COLS:
        if c not in df.columns:
            df[c] = ""
        df[c] = df[c].fillna("").astype(str)
    df["_file_missing_cols"] = df["_file_missing_cols"].replace("nan", "")
    df["_file_extra_cols"] = df["_file_extra_cols"].replace("nan", "")
    master_tech = dict(zip(state.cells["cell_id"], state.cells["tech"]))
    master_band = dict(zip(state.cells["cell_id"], state.cells["band"]))
    valid_techs = set(master_tech.values())
    factors = state.contracts.throughput_factors()

    file_bad = df["_file_missing_cols"].str.len() > 0
    valid_cell = df["cell_id"].isin(master_tech.keys())
    tech_ok = pd.Series([r["tech"] in valid_techs and master_tech.get(r["cell_id"]) == r["tech"] for _, r in df.iterrows()], index=df.index)
    band_ok = pd.Series([bool(r["band"]) and master_band.get(r["cell_id"]) == r["band"] for _, r in df.iterrows()], index=df.index)
    unit_ok = df["thpt_unit"].isin(factors.keys())

    numeric_cols: dict[str, pd.Series] = {}
    non_numeric_bad = pd.Series(False, index=df.index)
    non_numeric_cols: dict[int, list[str]] = {}
    numeric_raw_cols = [c for c in contract_cols if c not in ("ts", "cell_id", "tech", "band", "thpt_unit")]
    for raw_col in numeric_raw_cols:
        coerced = pd.to_numeric(df[raw_col].replace("", np.nan), errors="coerce")
        numeric_cols[raw_col] = coerced
        bad = df[raw_col].str.strip().ne("") & coerced.isna()
        if bad.any():
            non_numeric_bad |= bad
            for i in df.index[bad]:
                non_numeric_cols.setdefault(int(i), []).append(raw_col)

    invalid_mask = file_bad | (~valid_cell) | (~tech_ok) | (~band_ok) | (~unit_ok) | non_numeric_bad
    q_indices: list[int] = []
    for i in df.index[invalid_mask]:
        row = df.loc[i]
        if bool(file_bad[i]):
            col, detail, raw_val = "schema_file", f"分片列结构非法：缺少必需列 [{row['_file_missing_cols']}]", row["_source_file"]
        elif not bool(valid_cell[i]):
            col, detail, raw_val = "cell_id", f"未知小区 {row['cell_id']}，不存在于主数据", row["cell_id"]
        elif not bool(tech_ok[i]):
            col, detail, raw_val = "tech", f"未知制式或与主数据不一致: {row['tech']} (cell={row['cell_id']})", row["tech"]
        elif not bool(band_ok[i]):
            col, detail, raw_val = "band", f"频段与主数据不一致或缺失: {row['band']} (cell={row['cell_id']})", row["band"]
        elif not bool(unit_ok[i]):
            col, detail, raw_val = "thpt_unit", f"未知吞吐量单位: {row['thpt_unit']}", row["thpt_unit"]
        else:
            cols = non_numeric_cols.get(int(i), [])
            col, detail, raw_val = ",".join(cols), f"字段非数值: {','.join(cols)}", ",".join(str(row[c]) for c in cols)
        state.dq_rows.append(
            make_dq_issue(dataset="pm", date=state.day_s, issue_type="schema_error", cell_id=row["cell_id"], ts_utc=row["ts"], column=col, detail=detail, raw_value=raw_val, action="quarantined", source_file=row["_source_file"])
        )
        state.quarantine_records.append(
            make_quarantine_record(dataset="pm", date=state.day_s, step="schema_validation", reason="critical_dimension_or_schema_invalid", issue_type="schema_error", row=row, cell_id=row["cell_id"], ts_utc=row["ts"], source_file=row["_source_file"], detail=detail)
        )
        q_indices.append(int(i))
        if row["cell_id"] in master_tech and str(row["ts"]).strip():
            try:
                pts = pd.Timestamp(row["ts"])
                if pts.tzinfo is not None:
                    pts = pts.tz_convert("UTC").tz_localize(None)
                if not pd.isna(pts) and pts.minute == 0 and pts.second == 0:
                    state.excluded_keys.add((row["cell_id"], pts.floor("h")))
            except Exception:
                pass
    if q_indices:
        state.quarantine(df.loc[q_indices], "schema_error", "schema_validation", "schema_error", "关键维度或 Schema 非法")
    valid = df.loc[~invalid_mask].reset_index(drop=True)
    for c in numeric_raw_cols:
        valid[c] = numeric_cols[c].loc[~invalid_mask].to_numpy()
    state.df = valid
    state.audit("pm", "schema_validation", before, len(valid), t.ms(), quarantined=int(invalid_mask.sum()), issues_detected=int(invalid_mask.sum()), notes="关键维度(cell_id/tech/band/thpt_unit/Schema)非法整行隔离")
    n = len(valid)
    state.add_lineage("dimension_enrichment", "cell_id", "band", source_value="cells.band", target_value="band", formula="band = cells_master[cell_id].band（校验 raw.band 一致）", detail="频段映射来自小区主数据并与原始 band 校验一致", records_affected=n)
    state.add_lineage("dimension_enrichment", "cell_id", "tech", source_value="cells.tech", target_value="tech", formula="tech = cells_master[cell_id].tech", detail="制式来自小区主数据并与原始 tech 校验一致", records_affected=n)


# ---------------------------------------------------------------------------
# 独立步骤 2：时间对齐（分区上下文内 ±8h 修复 / 非整点隔离）
# ---------------------------------------------------------------------------
def step_pm_timestamp_alignment(state: PMState) -> None:
    t = StepTimer()
    valid = state.df
    before = len(valid)
    parsed = pd.to_datetime(valid["ts"], utc=True, errors="coerce")
    parsed_naive = parsed.dt.tz_convert("UTC").dt.tz_localize(None)
    day_start = pd.Timestamp(state.target_date)
    day_end = day_start + pd.Timedelta(days=1)
    keep_idx: list[int] = []
    ts_values: dict[int, pd.Timestamp] = {}
    q_idx: list[int] = []
    repaired = 0
    for i in valid.index:
        row = valid.loc[i]
        raw_ts = row["ts"]
        p = parsed_naive.loc[i]
        if pd.isna(p):
            state.dq_rows.append(make_dq_issue(dataset="pm", date=state.day_s, issue_type="timestamp_invalid", cell_id=row["cell_id"], ts_utc=raw_ts, column="ts", detail="时间戳无法解析", raw_value=raw_ts, action="quarantined", source_file=row["_source_file"]))
            state.quarantine_records.append(make_quarantine_record(dataset="pm", date=state.day_s, step="timestamp_alignment", reason="timestamp_invalid", issue_type="timestamp_invalid", row=row, cell_id=row["cell_id"], ts_utc=raw_ts, source_file=row["_source_file"], detail="时间戳无法解析"))
            q_idx.append(int(i))
            continue
        p = pd.Timestamp(p)
        if p.minute != 0 or p.second != 0 or p.microsecond != 0:
            state.dq_rows.append(make_dq_issue(dataset="pm", date=state.day_s, issue_type="timestamp_invalid", cell_id=row["cell_id"], ts_utc=fmt_ts(p.to_pydatetime()), column="ts", detail="时间戳不是整点小时（分钟/秒非 0）", raw_value=raw_ts, action="quarantined", source_file=row["_source_file"]))
            state.quarantine_records.append(make_quarantine_record(dataset="pm", date=state.day_s, step="timestamp_alignment", reason="timestamp_non_hour", issue_type="timestamp_invalid", row=row, cell_id=row["cell_id"], ts_utc=fmt_ts(p.to_pydatetime()), source_file=row["_source_file"], detail="时间戳不是整点小时"))
            state.excluded_keys.add((row["cell_id"], p.floor("h")))
            q_idx.append(int(i))
            continue
        if day_start <= p < day_end:
            keep_idx.append(int(i))
            ts_values[int(i)] = p
            continue
        fixed: pd.Timestamp | None = None
        for candidate in (p - pd.Timedelta(hours=8), p + pd.Timedelta(hours=8)):
            if day_start <= candidate < day_end:
                fixed = candidate
                break
        if fixed is not None:
            keep_idx.append(int(i))
            ts_values[int(i)] = fixed
            repaired += 1
            state.dq_rows.append(make_dq_issue(dataset="pm", date=state.day_s, issue_type="timestamp_misaligned", cell_id=row["cell_id"], ts_utc=fmt_ts(fixed.to_pydatetime()), column="ts", detail="时间戳与分区错位 8 小时（疑似双重时区偏移），按分区边界回退 8 小时修复", raw_value=raw_ts, action="repaired", source_file=row["_source_file"]))
        else:
            state.dq_rows.append(make_dq_issue(dataset="pm", date=state.day_s, issue_type="timestamp_invalid", cell_id=row["cell_id"], ts_utc=fmt_ts(p.to_pydatetime()), column="ts", detail="时间戳超出当前分区且无法按 ±8 小时修复", raw_value=raw_ts, action="quarantined", source_file=row["_source_file"]))
            state.quarantine_records.append(make_quarantine_record(dataset="pm", date=state.day_s, step="timestamp_alignment", reason="timestamp_out_of_partition", issue_type="timestamp_invalid", row=row, cell_id=row["cell_id"], ts_utc=fmt_ts(p.to_pydatetime()), source_file=row["_source_file"], detail="时间戳越界且不可按 ±8h 修复"))
            q_idx.append(int(i))
    if q_idx:
        state.quarantine(valid.loc[q_idx], "timestamp_invalid", "timestamp_alignment", "timestamp_invalid", "时间戳非法")
    out = valid.loc[keep_idx].reset_index(drop=True)
    out["ts_utc"] = [ts_values[i] for i in keep_idx]
    state.df = out
    state.audit("pm", "timestamp_alignment", before, len(out), t.ms(), repaired=repaired, quarantined=len(q_idx), issues_detected=repaired + len(q_idx), notes="UTC 小时粒度；±8h 修复与隔离均显式记录")
    state.add_lineage("time_alignment", "ts", "ts_utc", time_zone="UTC", source_value="ISO-8601 string", target_value="UTC hour start", formula="ts_utc = floor_hour(parse(ts) in UTC)；分区错位 ±8h 修复，非整点隔离", detail=f"对齐后 {len(out)} 行；修复 {repaired} 行；隔离 {len(q_idx)} 行", records_affected=len(out))


# ---------------------------------------------------------------------------
# 独立步骤 3：完全相同重复直接删除
# ---------------------------------------------------------------------------
def step_pm_exact_deduplicate(state: PMState) -> None:
    t = StepTimer()
    df = state.df
    before = len(df)
    raw_cols = state.contracts.raw_columns("pm")
    compare_cols = ["ts_utc"] + [c for c in raw_cols if c not in ("ts", "cell_id")]
    sig = df[compare_cols].map(lambda v: "" if pd.isna(v) else repr(v)).agg("|".join, axis=1)
    key_cols = state.contracts.business_key("pm")
    work = df.assign(_payload_sig=sig)
    dup_mask = work.duplicated(subset=key_cols + ["_payload_sig"], keep="first")
    removed = 0
    for i in work.index[dup_mask]:
        row = work.loc[i]
        state.dq_rows.append(make_dq_issue(dataset="pm", date=state.day_s, issue_type="duplicate", cell_id=row["cell_id"], ts_utc=fmt_ts(row["ts_utc"].to_pydatetime()), column="row", detail="业务键相同且全部观测列完全一致：精确重复直接删除（保留首条）", raw_value="exact_duplicate", action="deduplicated", source_file=row["_source_file"]))
        removed += 1
    state.df = work.loc[~dup_mask].drop(columns=["_payload_sig"]).reset_index(drop=True)
    state.audit("pm", "exact_deduplicate", before, len(state.df), t.ms(), repaired=removed, issues_detected=removed, notes="仅删除观测列完全一致的精确重复（keep first）")


# ---------------------------------------------------------------------------
# 独立步骤 4：业务键相同但内容冲突 → 记录冲突并全部隔离（显式策略）
# ---------------------------------------------------------------------------
def step_pm_conflict_resolution(state: PMState) -> None:
    t = StepTimer()
    df = state.df
    before = len(df)
    key_cols = state.contracts.business_key("pm")
    policy = state.contracts.conflict_policy("pm")
    if policy != "quarantine_all_and_record_conflict":
        raise ValueError(f"未实现的冲突策略: {policy}")
    raw_cols = state.contracts.raw_columns("pm")
    value_cols = ["ts_utc"] + [c for c in raw_cols if c not in ("ts", "cell_id")]
    conflict_mask = df.groupby(key_cols, dropna=False)["cell_id"].transform("size") > 1
    conflict_groups = 0
    q_idx: list[int] = []
    if conflict_mask.any():
        for _, grp in df.loc[conflict_mask].groupby(key_cols, sort=True):
            conflict_groups += 1
            diff_cols = [c for c in value_cols if c != "ts_utc" and grp[c].astype(str).nunique(dropna=False) > 1]
            row0 = grp.iloc[0]
            vals = "; ".join(f"{c}=[{','.join(sorted(set(grp[c].astype(str))))}]" for c in diff_cols[:6])
            detail = f"业务键 {key_cols} 相同但内容冲突（差异列: {','.join(diff_cols)}）；按策略 {policy} 全部隔离，不静默择一"
            state.dq_rows.append(
                make_dq_issue(dataset="pm", date=state.day_s, issue_type="conflict", cell_id=row0["cell_id"], ts_utc=fmt_ts(row0["ts_utc"].to_pydatetime()), column=",".join(diff_cols), detail=detail, raw_value=vals or "conflicting_payload", action="quarantined_conflict", source_file=row0["_source_file"])
            )
            for i in grp.index:
                r = df.loc[i]
                state.quarantine_records.append(
                    make_quarantine_record(dataset="pm", date=state.day_s, step="conflict_resolution", reason="business_key_conflict", issue_type="conflict", row=r, cell_id=r["cell_id"], ts_utc=fmt_ts(r["ts_utc"].to_pydatetime()), source_file=r["_source_file"], detail=detail)
                )
                q_idx.append(int(i))
            state.excluded_keys.add((row0["cell_id"], row0["ts_utc"]))
    if q_idx:
        state.quarantine(df.loc[q_idx], "business_key_conflict", "conflict_resolution", "conflict", "业务键冲突，按策略全部隔离")
    out = df.drop(index=q_idx).reset_index(drop=True)
    state.df = out
    state.audit("pm", "conflict_resolution", before, len(out), t.ms(), conflicts=conflict_groups, quarantined=len(q_idx), issues_detected=conflict_groups, notes=f"策略={policy}（冲突组 {conflict_groups}，隔离 {len(q_idx)} 行）")


# ---------------------------------------------------------------------------
# 独立步骤 5：吞吐量单位统一并记录换算血缘
# ---------------------------------------------------------------------------
def step_pm_unit_normalization(state: PMState) -> None:
    t = StepTimer()
    df = state.df
    before = len(df)
    factors = state.contracts.throughput_factors()
    tcfg = state.contracts.throughput_config()
    raw_unit_col = tcfg.get("raw_unit_column", "thpt_unit")
    target_cols = tcfg.get("canonical_columns", ["dl_thpt_kbps", "ul_thpt_kbps"])
    has_thpt = df["dl_thpt"].notna() | df["ul_thpt"].notna()
    needs = has_thpt & (df[raw_unit_col] != tcfg.get("canonical", "Kbps"))
    repaired = 0
    for i in df.index[needs]:
        row = df.loc[i]
        unit = row[raw_unit_col]
        factor = float(factors[unit])
        if pd.notna(row["dl_thpt"]):
            df.at[i, "dl_thpt"] = float(row["dl_thpt"]) * factor
        if pd.notna(row["ul_thpt"]):
            df.at[i, "ul_thpt"] = float(row["ul_thpt"]) * factor
        repaired += 1
        state.dq_rows.append(make_dq_issue(dataset="pm", date=state.day_s, issue_type="unit_mixed", cell_id=row["cell_id"], ts_utc=fmt_ts(row["ts_utc"].to_pydatetime()), column="dl_thpt,ul_thpt", detail=f"吞吐量原始单位为 {unit}，按系数 {factor} 换算为 Kbps", raw_value=unit, action="repaired", source_file=row["_source_file"]))
        state.add_lineage("unit_conversion", "dl_thpt,ul_thpt", ",".join(target_cols), source_value="per-row", target_value="Kbps", source_unit=str(unit), canonical_unit="Kbps", formula=tcfg.get("formula", ""), detail=f"1 {unit} = {factor} Kbps；本步骤换算 {repaired} 行", records_affected=1)
    for unit, cnt in df[raw_unit_col].value_counts().to_dict().items():
        if unit in factors:
            state.add_lineage("unit_conversion", "dl_thpt,ul_thpt", ",".join(target_cols), source_value="all", target_value="Kbps", source_unit=str(unit), canonical_unit="Kbps", formula=tcfg.get("formula", ""), detail=f"输入行数 {int(cnt)}，系数 {factors[unit]}", records_affected=int(cnt))
    df = df.rename(columns={"dl_thpt": "dl_thpt_kbps", "ul_thpt": "ul_thpt_kbps"})
    if raw_unit_col in df.columns:
        df = df.drop(columns=[raw_unit_col])
    state.df = df
    state.audit("pm", "unit_normalization", before, len(df), t.ms(), repaired=repaired, issues_detected=repaired, notes="吞吐量统一 Kbps；每次换算记录 DQ 与 mapping_lineage")


# ---------------------------------------------------------------------------
# 独立步骤 6：合法范围 / 计数器一致性校验，并由分子分母重算比率
# ---------------------------------------------------------------------------
def step_pm_range_validation(state: PMState) -> None:
    t = StepTimer()
    df = state.df
    before = len(df)
    ratio_kpis = state.contracts.ratio_kpis
    all_kpis = state.contracts.kpi_names
    reported_cols = [state.contracts.kpi(k).get("reported_column") for k in ratio_kpis]
    techs_for = {k: set(state.contracts.kpi(k).get("techs", [])) for k in all_kpis}
    bounds = {k: (float(state.contracts.kpi(k)["valid_min"]), float(state.contracts.kpi(k)["valid_max"])) for k in all_kpis}
    invalid: dict[int, tuple[list[str], list[str], bool]] = {}

    # 6.1 报告比率合法范围（单指标缺失允许为空，不在此处判非法）
    for kpi, col in zip(ratio_kpis, reported_cols):
        vals = pd.to_numeric(df[col], errors="coerce")
        lo, hi = bounds[kpi]
        out = vals.notna() & ((vals < lo) | (vals > hi))
        for i in df.index[out]:
            cols, vals_s, has_ratio = invalid.get(int(i), ([], [], False))
            cols.append(col)
            vals_s.append(f"{col}={vals.loc[i]} (超出 [{lo},{hi}])")
            invalid[int(i)] = (cols, vals_s, True)

    # 6.2 计数器范围与适用制式
    for cname, spec in state.contracts.counters().items():
        vals = pd.to_numeric(df[cname], errors="coerce")
        lo, hi = float(spec["valid_min"]), float(spec["valid_max"])
        missing_bad = vals.isna()
        out = (~missing_bad) & ((vals < lo) | (vals > hi))
        tech_bad = vals.notna() & (~df["tech"].isin(spec.get("techs", [])))
        for i in df.index[missing_bad | out | tech_bad]:
            cols, vals_s, has_ratio = invalid.get(int(i), ([], [], False))
            reason = "缺失" if bool(missing_bad.loc[i]) else ("不适用制式" if bool(tech_bad.loc[i]) else f"超出 [{lo},{hi}]")
            cols.append(cname)
            vals_s.append(f"{cname}={vals.loc[i]} ({reason})")
            invalid[int(i)] = (cols, vals_s, has_ratio)
    for chk in state.contracts.counter_checks():
        num, den = chk["numerator"], chk["denominator"]
        nv, dv = pd.to_numeric(df[num], errors="coerce"), pd.to_numeric(df[den], errors="coerce")
        bad = nv.notna() & dv.notna() & ((nv < 0) | (dv <= 0) | (nv > dv))
        for i in df.index[bad]:
            cols, vals_s, has_ratio = invalid.get(int(i), ([], [], False))
            cols.append(f"{num}/{den}")
            vals_s.append(f"{num}={nv.loc[i]} > {den}={dv.loc[i]} 或分母<=0")
            invalid[int(i)] = (cols, vals_s, has_ratio)

    # 6.3 其他 KPI（转换后的吞吐量等）范围与制式
    for kpi in all_kpis:
        if kpi in ratio_kpis or kpi not in df.columns:
            continue
        vals = pd.to_numeric(df[kpi], errors="coerce")
        lo, hi = bounds[kpi]
        out = vals.notna() & ((vals < lo) | (vals > hi))
        tech_bad = vals.notna() & (~df["tech"].isin(techs_for[kpi]))
        for i in df.index[out | tech_bad]:
            cols, vals_s, has_ratio = invalid.get(int(i), ([], [], False))
            reason = "不适用制式" if bool(tech_bad.loc[i]) else f"超出 [{lo},{hi}]"
            cols.append(kpi)
            vals_s.append(f"{kpi}={vals.loc[i]} ({reason})")
            invalid[int(i)] = (cols, vals_s, has_ratio)

    q_idx = sorted(invalid.keys())
    for i in q_idx:
        row = df.loc[i]
        cols, vals_s, has_ratio = invalid[i]
        issue_type = "illegal_ratio" if has_ratio else "illegal_value"
        detail = "字段非法（字典合法范围/计数器一致性/制式适用性）: " + "; ".join(vals_s)
        state.dq_rows.append(make_dq_issue(dataset="pm", date=state.day_s, issue_type=issue_type, cell_id=row["cell_id"], ts_utc=fmt_ts(row["ts_utc"].to_pydatetime()), column=",".join(cols), detail=detail, raw_value="; ".join(vals_s), action="quarantined", source_file=row["_source_file"]))
        state.quarantine_records.append(make_quarantine_record(dataset="pm", date=state.day_s, step="range_validation", reason="invalid_metric_or_counter", issue_type=issue_type, row=row, cell_id=row["cell_id"], ts_utc=fmt_ts(row["ts_utc"].to_pydatetime()), source_file=row["_source_file"], detail=detail))
        state.excluded_keys.add((row["cell_id"], row["ts_utc"]))
    if q_idx:
        state.quarantine(df.loc[q_idx], "illegal_value", "range_validation", "illegal_ratio", "指标/计数器非法")
    out = df.drop(index=q_idx).reset_index(drop=True)
    # 6.4 规范比率 = 分子 / 分母 重算（不使用报告比率）
    for kpi in ratio_kpis:
        spec = state.contracts.kpi(kpi)
        num, den = spec["numerator"], spec["denominator"]
        nv = pd.to_numeric(out[num], errors="coerce").to_numpy(dtype=float)
        dv = pd.to_numeric(out[den], errors="coerce").to_numpy(dtype=float)
        with np.errstate(divide="ignore", invalid="ignore"):
            out[kpi] = np.where(dv > 0, nv / dv, np.nan)
        state.add_lineage("kpi_formula", f"{num}/{den}", kpi, source_value=f"reported:{spec.get('reported_column', kpi)}", target_value="recomputed", source_unit="ratio", canonical_unit="ratio", formula=spec["formula"], detail=f"规范比率由计数器重算，不使用报告比率均值；有效行 {len(out)}", records_affected=len(out))
    for kpi in all_kpis:
        if kpi in ratio_kpis:
            continue
        spec = state.contracts.kpi(kpi)
        state.add_lineage("kpi_formula", spec.get("raw_column", kpi), kpi, source_value="raw/unit-normalized", target_value=spec["aggregation"], source_unit=spec.get("unit", ""), canonical_unit=spec.get("canonical_unit", ""), formula=spec["formula"], detail=f"聚合方式={spec['aggregation']}，权重={spec.get('weight') or '无'}；有效行 {len(out)}", records_affected=len(out))
    state.df = out
    state.audit("pm", "range_validation", before, len(out), t.ms(), quarantined=len(q_idx), issues_detected=len(q_idx), notes="比率由分子/分母重算；非法值/计数器/关键指标缺失(计数器)整行隔离")


# ---------------------------------------------------------------------------
# 独立步骤 7：时间轴对齐（补齐小区×小时网格）
# ---------------------------------------------------------------------------
def step_pm_time_axis_alignment(state: PMState) -> None:
    t = StepTimer()
    df = state.df
    before = len(df)
    day_start = pd.Timestamp(state.target_date)
    times = pd.date_range(day_start, periods=24, freq="h")
    cells_small = state.cells[["cell_id", "tech", "band"]].drop_duplicates("cell_id").sort_values("cell_id")
    grid = pd.MultiIndex.from_product([cells_small["cell_id"].tolist(), times], names=["cell_id", "ts_utc"]).to_frame(index=False)
    grid = grid.merge(cells_small, on="cell_id", how="left")
    keep_cols = ["cell_id", "ts_utc"] + [k for k in state.contracts.kpi_names if k in df.columns] + [c for c in state.contracts.counter_names() if c in df.columns]
    grid = grid.merge(df[keep_cols], on=["cell_id", "ts_utc"], how="left", indicator=True)
    grid["is_added_row"] = grid["_merge"] == "left_only"
    grid = grid.drop(columns=["_merge"]).sort_values(["cell_id", "ts_utc"]).reset_index(drop=True)
    state.added_keys = [(r["cell_id"], r["ts_utc"]) for _, r in grid.loc[grid["is_added_row"]].iterrows()]
    state.df = grid
    state.audit("pm", "time_axis_alignment", before, len(grid), t.ms(), added=int(grid["is_added_row"].sum()), issues_detected=0, notes="补齐 50 小区 × 24 小时网格；新增行均为缺失网格行")


# ---------------------------------------------------------------------------
# 独立步骤 8：单指标缺失保留行打标 + 缺失/插补（<=2h 且两侧有观测）
# ---------------------------------------------------------------------------
def step_pm_metric_missing_handling(state: PMState) -> None:
    t = StepTimer()
    grid = state.df
    before = len(grid)
    kpis = state.contracts.kpi_names
    day_s = state.day_s
    for k in kpis:
        grid[k] = pd.to_numeric(grid[k], errors="coerce").astype(float)
    added = grid["is_added_row"].astype(bool).to_numpy()
    imputed_flags = {k: np.zeros(len(grid), dtype=bool) for k in kpis}
    metric_missing_flags = {k: np.zeros(len(grid), dtype=bool) for k in kpis}
    orig_blank_present: dict[str, np.ndarray] = {}
    for k in kpis:
        techs = set(state.contracts.kpi(k).get("techs", []))
        applicable = grid["tech"].isin(techs).to_numpy()
        vals = grid[k].to_numpy(dtype=float, copy=True)
        is_nan = np.isnan(vals) & applicable
        metric_missing_flags[k] = is_nan
        orig_blank_present[k] = (~added) & is_nan
        flags = imputed_flags[k]
        for _, grp in grid.groupby("cell_id", sort=False):
            pos = grp.index.to_numpy()
            seg = vals[pos].copy()
            length = len(seg)
            i = 0
            while i < length:
                if not np.isnan(seg[i]):
                    i += 1
                    continue
                start = i
                while i < length and np.isnan(seg[i]):
                    i += 1
                end = i
                run_len = end - start
                if start > 0 and end < length and run_len <= 2:
                    left, right = seg[start - 1], seg[end]
                    if not np.isnan(left) and not np.isnan(right):
                        for kk in range(1, run_len + 1):
                            seg[start + kk - 1] = left + (right - left) * kk / (run_len + 1)
                            flags[pos[start + kk - 1]] = True
            vals[pos] = seg
        grid[k] = vals
        grid[f"imputed_{k}"] = flags
        grid[f"metric_missing_{k}"] = metric_missing_flags[k]
        state.add_lineage("missing_policy", k, f"imputed_{k},metric_missing_{k}", formula="保留行；逐指标标记缺失；连续缺口<=2h且两侧有观测时线性插值并标记 imputed", detail=f"缺失标记 {int(metric_missing_flags[k].sum())} 个；插补 {int(flags.sum())} 个", records_affected=int(flags.sum()))
    imputed_cols = [f"imputed_{k}" for k in kpis]
    missing_cols = [f"metric_missing_{k}" for k in kpis]
    grid["is_imputed_any"] = grid[imputed_cols].any(axis=1)
    any_unfilled_metric = (grid[missing_cols].to_numpy() & ~grid[imputed_cols].to_numpy()).any(axis=1)
    grid["has_unfilled_metric"] = any_unfilled_metric
    grid["has_unfilled_gap"] = grid["is_added_row"] & (~grid["is_imputed_any"])
    filled_values_total = int(grid[imputed_cols].to_numpy().sum())

    missing_dq = 0
    metric_missing_dq = 0
    for i in grid.index[grid["is_added_row"]]:
        row = grid.loc[i]
        key = (row["cell_id"], row["ts_utc"])
        if key in state.excluded_keys:
            continue
        any_imp = bool(row["is_imputed_any"])
        action = "imputed_flagged" if any_imp else "left_null"
        detail = "PM 小时记录缺失；对连续缺口 <=2 小时且两侧有观测的指标线性插补并标记（不参与异常判定）；长缺口保留为空" if any_imp else "PM 小时记录缺失；缺口超过 2 小时或位于日边界，保留为空并逐指标标记"
        state.dq_rows.append(make_dq_issue(dataset="pm", date=day_s, issue_type="missing", cell_id=row["cell_id"], ts_utc=fmt_ts(row["ts_utc"].to_pydatetime()), column="row", detail=detail, raw_value="", action=action, source_file=f"dt={day_s}/part_00.csv"))
        missing_dq += 1
    for k in kpis:
        spec = state.contracts.kpi(k)
        raw_col_name = spec.get("reported_column") or spec.get("raw_column") or k
        blank_idx = np.where(orig_blank_present[k])[0]
        for i in blank_idx:
            row = grid.iloc[i]
            imp = bool(imputed_flags[k][i])
            action = "imputed_flagged" if imp else "left_null"
            detail = f"单指标缺失（{raw_col_name}）：保留整行并标记 metric_missing_{k}；" + ("连续缺口<=2h，已线性插补并标记，不参与异常判定" if imp else "无足够观测端点或缺口>2h，保留为空并继续打标")
            state.dq_rows.append(make_dq_issue(dataset="pm", date=day_s, issue_type="metric_missing", cell_id=row["cell_id"], ts_utc=fmt_ts(row["ts_utc"].to_pydatetime()), column=raw_col_name, detail=detail, raw_value="", action=action, source_file=f"dt={day_s}/part_00.csv"))
            metric_missing_dq += 1
    state.df = grid
    state.audit("pm", "metric_missing_handling", before, len(grid), t.ms(), repaired=filled_values_total, issues_detected=missing_dq + metric_missing_dq, notes=f"单指标缺失保留行 {metric_missing_dq} 条；整行缺失 {missing_dq} 条；插补值 {filled_values_total} 个均带 imputed 标记")
    state.add_lineage("missing_policy", "row", "is_imputed_any,has_unfilled_gap", formula="整行缺失：补网格并按 <=2h 两侧有观测插补；否则保留为空", detail=f"整行缺失 {missing_dq} 行；单指标缺失 {metric_missing_dq} 条；插补值 {filled_values_total} 个", records_affected=missing_dq + metric_missing_dq)


def transform_pm(
    settings: Settings, dictionary: DataDictionary, target_date: date, *, cells: pd.DataFrame, contracts: ContractRegistry,
    bronze: pd.DataFrame | None = None, raw_rows: int | None = None,
) -> PMResult:
    if bronze is None:
        bronze, raw_rows, _ = extract_pm_bronze(settings, target_date, contracts.raw_columns("pm"))
    if raw_rows is None:
        raw_rows = len(bronze)
    state = PMState(settings=settings, contracts=contracts, dictionary=dictionary, target_date=target_date, cells=cells, bronze=bronze, raw_rows=raw_rows)
    state.audit("pm", "bronze_load", raw_rows, len(bronze), 0.0, issues_detected=0, notes="原始 CSV 分片（含列结构损坏分片）加载到 Bronze 输入")
    for fn in (
        step_pm_schema_validation,
        step_pm_timestamp_alignment,
        step_pm_exact_deduplicate,
        step_pm_conflict_resolution,
        step_pm_unit_normalization,
        step_pm_range_validation,
        step_pm_time_axis_alignment,
        step_pm_metric_missing_handling,
    ):
        fn(state)
    grid = state.df
    grid["local_hour"] = ((grid["ts_utc"].dt.hour + 8) % 24).astype(int)
    grid["date"] = state.day_s
    kpis = state.contracts.kpi_names
    counters = state.contracts.counter_names()
    ordered = (
        ["ts_utc", "date", "local_hour", "cell_id", "tech", "band"]
        + kpis
        + [c for c in counters if c in grid.columns]
        + [f"metric_missing_{k}" for k in kpis]
        + [f"imputed_{k}" for k in kpis]
        + ["is_added_row", "is_imputed_any", "has_unfilled_gap", "has_unfilled_metric"]
    )
    silver = grid[ordered].sort_values(["cell_id", "ts_utc"]).reset_index(drop=True)
    return PMResult(
        silver=silver, audits=state.audits, dq_issues=state.dq_rows,
        quarantine=concat_quarantine(state.quarantines), quarantine_records=state.quarantine_records,
        lineage=state.lineage, bronze_rows=len(bronze), raw_rows=raw_rows,
    )
