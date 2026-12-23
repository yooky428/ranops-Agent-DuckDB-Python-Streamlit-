"""CM 配置与邻区有效期历史加工：独立步骤 + 业务键冲突/区间重叠隔离 + 过期 CM 判定 + as-of 历史重建。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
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
from ranops.storage.lake import list_partition_dates, write_partition

CM_CONFIG_FIELDS = ["tilt_deg", "azimuth_deg", "tx_power_dbm", "antenna_height_m", "pci", "tac", "site_id"]
CM_NUMERIC_FIELDS = ["tilt_deg", "azimuth_deg", "tx_power_dbm", "antenna_height_m", "pci", "tac"]
HISTORY_LINEAGE_COLUMNS = [
    "lineage_id", "date", "dataset", "mapping_type", "raw_field", "canonical_field", "source_system",
    "source_value", "target_value", "source_unit", "canonical_unit", "time_zone", "formula", "detail", "records_affected",
]


@dataclass
class CMResult:
    audits: list[StepAudit] = field(default_factory=list)
    dq_issues: list[dict[str, Any]] = field(default_factory=list)
    quarantine: pd.DataFrame = field(default_factory=pd.DataFrame)
    quarantine_records: list[dict[str, Any]] = field(default_factory=list)
    lineage: list[dict[str, Any]] = field(default_factory=list)
    config_history: pd.DataFrame = field(default_factory=pd.DataFrame)
    neighbor_history: pd.DataFrame = field(default_factory=pd.DataFrame)
    config_versions_today: pd.DataFrame = field(default_factory=pd.DataFrame)
    neighbor_versions_today: pd.DataFrame = field(default_factory=pd.DataFrame)


def _read_raw_csv(src_dir, raw_columns: list[str], day_s: str) -> tuple[pd.DataFrame, int]:
    files = sorted(src_dir.glob("*.csv")) if src_dir.exists() else []
    frames = []
    for f in files:
        raw = pd.read_csv(f, dtype=str, keep_default_na=False, na_values=[])
        for c in raw_columns:
            if c not in raw.columns:
                raw[c] = ""
        out = raw[raw_columns].copy()
        out["_source_file"] = f"dt={day_s}/{f.name}"
        frames.append(out)
    if frames:
        return pd.concat(frames, ignore_index=True), len(frames)
    return pd.DataFrame(columns=raw_columns + ["_source_file"]), 0


def _write_bronze(settings: Settings, dataset: str, day_s: str, df: pd.DataFrame) -> None:
    path = settings.bronze_dir / dataset / f"dt={day_s}" / "part.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False, engine="pyarrow")


def _payload_sig(df: pd.DataFrame, cols: list[str]) -> pd.Series:
    return df[cols].map(lambda v: "" if pd.isna(v) else repr(v)).agg("|".join, axis=1)


def _lineage_row(day_s: str, dataset: str, mapping_type: str, raw_field: str, canonical_field: str, *, source_value: str = "", target_value: str = "", source_unit: str = "", canonical_unit: str = "", time_zone: str = "UTC", formula: str = "", detail: str = "", records_affected: int = 0) -> dict[str, Any]:
    key = "|".join([day_s, dataset, mapping_type, raw_field, canonical_field, source_value, target_value, source_unit, canonical_unit, formula, detail])
    return {
        "lineage_id": "LN-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12].upper(), "date": day_s, "dataset": dataset,
        "mapping_type": mapping_type, "raw_field": raw_field, "canonical_field": canonical_field, "source_system": "CM",
        "source_value": source_value, "target_value": target_value, "source_unit": source_unit, "canonical_unit": canonical_unit,
        "time_zone": time_zone, "formula": formula, "detail": detail, "records_affected": int(records_affected),
    }


def _parse_ts(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series.replace("", np.nan), utc=True, errors="coerce").dt.tz_convert("UTC").dt.tz_localize(None)


def _history_hash(row: pd.Series, fields: list[str]) -> str:
    payload = []
    for f in fields:
        v = row[f]
        if isinstance(v, (float, np.floating)):
            v = int(v) if float(v).is_integer() else round(float(v), 6)
        payload.append(v)
    return hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# 通用有效期历史处理（cm_config / cm_neighbors）
# ---------------------------------------------------------------------------
def _process_history(
    settings: Settings, contracts: ContractRegistry, dictionary: DataDictionary, target_date: date, cells: pd.DataFrame,
    source: str, *, dataset_label: str, is_config: bool, step_offset: int,
) -> tuple[list[StepAudit], list[dict[str, Any]], pd.DataFrame, list[dict[str, Any]], list[dict[str, Any]], pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    day_s = target_date.isoformat()
    day_ts = pd.Timestamp(target_date)
    spec = contracts.source(source)
    raw_columns = contracts.raw_columns(source)
    key_cols = contracts.business_key(source)
    policy = contracts.conflict_policy(source)
    max_age = float(spec.get("staleness", {}).get("max_age_hours", 48))
    audits: list[StepAudit] = []
    dq_rows: list[dict[str, Any]] = []
    quarantines: list[pd.DataFrame] = []
    qrecs: list[dict[str, Any]] = []
    lineage: list[dict[str, Any]] = []
    order = step_offset

    def audit(step: str, before: int, after: int, ms: float, **kw: Any) -> None:
        nonlocal order
        order += 1
        audits.append(StepAudit(target_date=day_s, dataset=dataset_label, step=step, step_order=order, rows_before=before, rows_after=after, duration_ms=ms, **kw))

    def quarantine(rows: pd.DataFrame, reason: str, step: str, issue_type: str, detail: str) -> None:
        if rows.empty:
            return
        q = rows.copy()
        q["_quarantine_reason"] = reason
        q["_quarantine_step"] = step
        quarantines.append(q)

    bronze, file_count = _read_raw_csv(settings.raw_dir / source / f"dt={day_s}", raw_columns, day_s)
    _write_bronze(settings, f"{source}_raw", day_s, bronze)
    audit("bronze_load", len(bronze), len(bronze), 0.0, issues_detected=0, notes=f"读取 {file_count} 个有效期历史文件（无新版本时为空）")

    # ---------------- Schema / 关键维度校验 ----------------
    t = StepTimer()
    before = len(bronze)
    df = bronze.copy().reset_index(drop=True)
    for c in raw_columns + ["_source_file"]:
        df[c] = df[c].fillna("").astype(str)
    master_tech = dict(zip(cells["cell_id"], cells["tech"]))
    master_band = dict(zip(cells["cell_id"], cells["band"]))
    valid_cells = set(master_tech)
    bad_idx: list[int] = []
    parsed: dict[str, dict[int, Any]] = {"valid_from": {}, "valid_to": {}, "exported_at": {}, "ingested_at": {}}
    for i in df.index:
        row = df.loc[i]
        err: tuple[str, str] | None = None
        cid = row["cell_id"]
        vf = pd.to_datetime(row["valid_from"], utc=True, errors="coerce") if row["valid_from"].strip() else pd.NaT
        vt = pd.to_datetime(row["valid_to"], utc=True, errors="coerce") if row["valid_to"].strip() else pd.NaT
        exp = pd.to_datetime(row["exported_at"], utc=True, errors="coerce")
        ing = pd.to_datetime(row["ingested_at"], utc=True, errors="coerce")
        if not row["version_id"].strip():
            err = ("version_id", "缺少 version_id")
        elif cid not in valid_cells:
            err = ("cell_id", f"未知小区 {cid}")
        elif row["tech"] != master_tech.get(cid):
            err = ("tech", f"制式与主数据不一致: {row['tech']} vs {master_tech.get(cid)}")
        elif row["band"] != master_band.get(cid):
            err = ("band", f"频段与主数据不一致: {row['band']} vs {master_band.get(cid)}")
        elif pd.isna(vf):
            err = ("valid_from", f"valid_from 无法解析或为空: {row['valid_from']}")
        elif pd.isna(exp) or pd.isna(ing):
            err = ("exported_at/ingested_at", f"导出或入库时间无法解析: exported_at={row['exported_at']}, ingested_at={row['ingested_at']}")
        elif row["valid_to"].strip() and (pd.isna(vt) or vt <= vf):
            err = ("valid_to", f"有效区间非法：valid_to={row['valid_to']} 必须晚于 valid_from={row['valid_from']} 或为空")
        if err is None and is_config:
            for f in CM_NUMERIC_FIELDS:
                val = pd.to_numeric(row[f], errors="coerce")
                fspec = dictionary.datasets["cm_config"]["fields"].get(f, {})
                lo, hi = fspec.get("valid_min"), fspec.get("valid_max")
                if pd.isna(val):
                    err = (f, f"{f} 非数值: {row[f]}")
                    break
                if (lo is not None and float(val) < float(lo)) or (hi is not None and float(val) > float(hi)):
                    err = (f, f"{f}={val} 超出合法范围 [{lo}, {hi}]")
                    break
        if err is None and not is_config:
            nids = [x.strip() for x in row["neighbor_ids"].split(",") if x.strip()]
            if any(n not in valid_cells or master_tech.get(n) != row["tech"] for n in nids):
                err = ("neighbor_ids", f"邻区列表包含未知小区或跨制式邻区: {row['neighbor_ids']}")
            elif any(n == cid for n in nids):
                err = ("neighbor_ids", "邻区列表包含自身")
        if err is not None:
            col, detail = err
            bad_idx.append(i)
            dq_rows.append(make_dq_issue(dataset="cm", date=day_s, issue_type="schema_error", cell_id=cid, ts_utc=row["valid_from"], column=col, detail=detail, raw_value=row[col] if col in df.columns else "", action="quarantined", source_file=row["_source_file"]))
            qrecs.append(make_quarantine_record(dataset=dataset_label, date=day_s, step="schema_validation", reason="critical_dimension_or_interval_invalid", issue_type="schema_error", row=row, cell_id=cid, ts_utc=row["valid_from"], source_file=row["_source_file"], detail=detail))
            continue
        def _naive(v):
            return v.tz_convert("UTC").tz_localize(None) if not pd.isna(v) else pd.NaT
        parsed["valid_from"][i] = _naive(vf)
        parsed["valid_to"][i] = _naive(vt)
        parsed["exported_at"][i] = _naive(exp)
        parsed["ingested_at"][i] = _naive(ing)
    if bad_idx:
        quarantine(df.loc[bad_idx], "schema_error", "schema_validation", "schema_error", "关键维度/有效期非法")
    good_idx = df.index.difference(bad_idx).tolist()
    valid = df.loc[good_idx].reset_index(drop=True)
    valid["valid_from_dt"] = [parsed["valid_from"][o] for o in good_idx]
    valid["valid_to_dt"] = [parsed["valid_to"][o] for o in good_idx]
    valid["exported_at_dt"] = [parsed["exported_at"][o] for o in good_idx]
    valid["ingested_at_dt"] = [parsed["ingested_at"][o] for o in good_idx]
    if is_config and not valid.empty:
        for f in CM_NUMERIC_FIELDS:
            valid[f] = pd.to_numeric(valid[f], errors="coerce")
    audit("schema_validation", before, len(valid), t.ms(), quarantined=len(bad_idx), issues_detected=len(bad_idx), notes="有效期/关键维度/Schema 校验；非法整行隔离")

    # ---------------- 精确重复 ----------------
    t = StepTimer()
    before = len(valid)
    if not valid.empty:
        vcols = [c for c in raw_columns if c not in ("version_id", "cell_id", "valid_from")]
        sig = _payload_sig(valid, ["valid_from"] + vcols)
        work = valid.assign(_sig=sig)
        dup = work.duplicated(subset=key_cols + ["_sig"], keep="first")
        for i in work.index[dup]:
            row = work.loc[i]
            dq_rows.append(make_dq_issue(dataset="cm", date=day_s, issue_type="duplicate", cell_id=row["cell_id"], ts_utc=fmt_ts(row["valid_from_dt"].to_pydatetime()), column="cell_id,valid_from", detail="业务键相同且内容完全一致：精确重复直接删除", raw_value="exact_duplicate", action="deduplicated", source_file=row["_source_file"]))
        valid = work.loc[~dup].drop(columns=["_sig"]).reset_index(drop=True)
    else:
        dup = pd.Series(dtype=bool)
    audit("exact_deduplicate", before, len(valid), t.ms(), repaired=int(dup.sum()) if len(dup) else 0, issues_detected=int(dup.sum()) if len(dup) else 0, notes="仅删除完全一致的精确重复")

    # ---------------- 业务键冲突 + 有效期重叠（显式策略：全部隔离并记录冲突） ----------------
    t = StepTimer()
    before = len(valid)
    conflicts = 0
    q_idx: list[int] = []
    if not valid.empty:
        if policy != "quarantine_all_and_record_conflict":
            raise ValueError(f"未实现的冲突策略: {policy}")
        payload_cols = ["valid_from"] + [c for c in raw_columns if c not in ("version_id", "cell_id", "valid_from")]
        cmask = valid.groupby(key_cols, dropna=False)["cell_id"].transform("size") > 1
        for _, grp in valid.loc[cmask].groupby(key_cols, sort=True):
            conflicts += 1
            diff_cols = [c for c in payload_cols if c != "valid_from" and grp[c].astype(str).nunique(dropna=False) > 1]
            row0 = grp.iloc[0]
            detail = f"业务键 {key_cols} 相同但内容冲突（差异列: {','.join(diff_cols)}）；策略={policy} 全部隔离"
            dq_rows.append(make_dq_issue(dataset="cm", date=day_s, issue_type="conflict", cell_id=row0["cell_id"], ts_utc=fmt_ts(row0["valid_from_dt"].to_pydatetime()), column=",".join(diff_cols), detail=detail, raw_value="; ".join(f"{c}=[{','.join(sorted(set(grp[c].astype(str))))}]" for c in diff_cols[:5]), action="quarantined_conflict", source_file=row0["_source_file"]))
            for i in grp.index:
                r = valid.loc[i]
                qrecs.append(make_quarantine_record(dataset=dataset_label, date=day_s, step="conflict_resolution", reason="business_key_conflict", issue_type="conflict", row=r, cell_id=r["cell_id"], ts_utc=fmt_ts(r["valid_from_dt"].to_pydatetime()), source_file=r["_source_file"], detail=detail))
                q_idx.append(int(i))
        remaining = valid.drop(index=sorted(set(q_idx))).sort_values(["cell_id", "valid_from_dt"]).reset_index(drop=True)
        # 同小区有效期区间重叠
        overlap_idx: set[int] = set()
        for cid, grp in remaining.groupby("cell_id", sort=True):
            rows = grp.sort_values("valid_from_dt")
            prev_open_idx: int | None = None
            prev_to: pd.Timestamp | None = None
            for idx, r in rows.iterrows():
                vf = r["valid_from_dt"]
                if prev_open_idx is not None and (prev_to is None or vf < prev_to):
                    overlap_idx.add(int(idx))
                    overlap_idx.add(int(prev_open_idx))
                    conflicts += 1
                    detail = f"同小区有效期区间重叠：{cid} 的版本起始 {fmt_ts(r['valid_from_dt'].to_pydatetime())} 早于上一版本 valid_to"
                    dq_rows.append(make_dq_issue(dataset="cm", date=day_s, issue_type="conflict", cell_id=cid, ts_utc=fmt_ts(r["valid_from_dt"].to_pydatetime()), column="valid_from,valid_to", detail=detail, raw_value=detail, action="quarantined_conflict", source_file=r["_source_file"]))
                prev_open_idx = int(idx)
                prev_to = None if pd.isna(r["valid_to_dt"]) else r["valid_to_dt"]
        for i in sorted(overlap_idx):
            r = remaining.loc[i]
            qrecs.append(make_quarantine_record(dataset=dataset_label, date=day_s, step="conflict_resolution", reason="validity_interval_overlap", issue_type="conflict", row=r, cell_id=r["cell_id"], ts_utc=fmt_ts(r["valid_from_dt"].to_pydatetime()), source_file=r["_source_file"], detail="同小区有效期区间重叠；策略=全部隔离"))
        q_idx.extend(int(i) for i in overlap_idx)
        valid = remaining.drop(index=sorted(overlap_idx)).reset_index(drop=True)
    if q_idx:
        # 隔离框架需要原始有效列子集，已在 qrecs 中逐行保留
        quarantine(valid.iloc[0:0].copy(), "noop", "conflict_resolution", "conflict", "")
    audit("conflict_resolution", before, len(valid), t.ms(), conflicts=conflicts, quarantined=len(set(q_idx)), issues_detected=conflicts, notes=f"策略={policy}；业务键冲突 + 有效期重叠均隔离并记录")

    # ---------------- 过期 CM 检查 ----------------
    t = StepTimer()
    before = len(valid)
    if not valid.empty:
        age_h = (valid["ingested_at_dt"] - valid["exported_at_dt"]).dt.total_seconds() / 3600.0
        valid["age_hours"] = age_h.round(3)
        valid["is_stale"] = (age_h > max_age) | (age_h < 0)
    else:
        valid["age_hours"] = pd.Series(dtype=float)
        valid["is_stale"] = pd.Series(dtype=bool)
    stale_rows = valid[valid["is_stale"]].copy() if not valid.empty else valid.iloc[0:0].copy()
    for i in stale_rows.index:
        r = stale_rows.loc[i]
        if is_config:
            vf, vt = r["valid_from_dt"], r["valid_to_dt"]
            covers_day = vf <= day_ts and (pd.isna(vt) or day_ts < vt)
            if covers_day:
                detail = f"CM 版本 exported_at={fmt_ts(r['exported_at_dt'].to_pydatetime())} / ingested_at={fmt_ts(r['ingested_at_dt'].to_pydatetime())}，入库时已过期 {r['age_hours']:.1f} 小时（>{max_age:.0f}h），不进入可信配置历史"
                dq_rows.append(make_dq_issue(dataset="cm", date=day_s, issue_type="stale_cm", cell_id=r["cell_id"], ts_utc=f"{day_s}T00:00:00Z", column="exported_at", detail=detail, raw_value=r["exported_at"], action="quarantined_from_history", source_file=r["_source_file"]))
            qrecs.append(make_quarantine_record(dataset=dataset_label, date=day_s, step="staleness_check", reason="stale_cm", issue_type="stale_cm", row=r, cell_id=r["cell_id"], ts_utc=fmt_ts(r["valid_from_dt"].to_pydatetime()), source_file=r["_source_file"], detail=f"ingested_at - exported_at = {r['age_hours']:.1f}h > {max_age:.0f}h；版本不进入可信历史"))
        else:
            qrecs.append(make_quarantine_record(dataset=dataset_label, date=day_s, step="staleness_check", reason="stale_cm", issue_type="stale_cm", row=r, cell_id=r["cell_id"], ts_utc=fmt_ts(r["valid_from_dt"].to_pydatetime()), source_file=r["_source_file"], detail=f"邻区历史版本过期（{r['age_hours']:.1f}h > {max_age:.0f}h），不进入可信历史；stale_cm DQ 在配置侧按业务日记录"))
    if not stale_rows.empty:
        quarantine(stale_rows, "stale_cm", "staleness_check", "stale_cm", "过期版本不进入可信历史")
    stale_dq_count = len(stale_rows) if is_config else 0
    # 当日历史中已存在的过期版本（来源于此前分区）：按业务日逐日记录 stale_cm
    if is_config:
        all_dates_known = list_partition_dates(settings.silver_dir, "cm_config_versions_all")
        prior_stale = 0
        for d in all_dates_known:
            frame = pd.read_parquet(settings.silver_dir / "cm_config_versions_all" / f"dt={d}" / "part.parquet")
            if frame.empty or "is_stale" not in frame.columns:
                continue
            for _, r in frame[frame["is_stale"].astype(bool)].iterrows():
                vf = pd.to_datetime(r["valid_from"], utc=True).tz_convert("UTC").tz_localize(None)
                _vt_raw = str(r.get("valid_to", ""))
                vt = pd.to_datetime(_vt_raw, utc=True).tz_convert("UTC").tz_localize(None) if _vt_raw not in ("", "None", "nan", "NaT") else None
                if vf <= day_ts and (vt is None or day_ts < vt):
                    if not (vf.strftime("%Y-%m-%d") == day_s):
                        prior_stale += 1
                        dq_rows.append(make_dq_issue(dataset="cm", date=day_s, issue_type="stale_cm", cell_id=r["cell_id"], ts_utc=f"{day_s}T00:00:00Z", column="exported_at", detail=f"业务日 {day_s} 落在过期 CM 版本有效区间内（该版本已于 {vf.strftime('%Y-%m-%d')} 入库时判定过期），当日无新鲜配置，不进入可信配置历史", raw_value=str(r.get("exported_at", "")), action="quarantined_from_history", source_file=f"dt={vf.strftime('%Y-%m-%d')}/part.parquet"))
        stale_dq_count += prior_stale
    audit("staleness_check", before, int((~valid["is_stale"]).sum()) if not valid.empty else 0, t.ms(), quarantined=int(valid["is_stale"].sum()) if not valid.empty else 0, issues_detected=stale_dq_count, notes=f"过期阈值={max_age:.0f}h（ingested_at - exported_at）；单调递增目标日逐日记录 stale_cm")

    # 写 all 版本分区（含 is_stale，便于后续按日记录与审计）
    persist_cols = ["version_id", "cell_id", "tech", "band", "valid_from", "valid_to", "exported_at", "ingested_at", "age_hours", "is_stale"] + (CM_CONFIG_FIELDS if is_config else ["neighbor_ids"]) + ["_source_file"]
    out = valid.copy()
    for c in ("valid_from", "valid_to", "exported_at", "ingested_at"):
        out[c] = ["" if pd.isna(v) else fmt_ts(v.to_pydatetime()) for v in out[f"{c}_dt"]]
    out = out[persist_cols]
    out_path = write_partition(out, settings.silver_dir, f"{source}_versions_all", day_s)

    # ---------------- 重建可信历史（as-of 有效期历史） ----------------
    t = StepTimer()
    all_dates = list_partition_dates(settings.silver_dir, f"{source}_versions_all")
    frames = [pd.read_parquet(settings.silver_dir / f"{source}_versions_all" / f"dt={d}" / "part.parquet") for d in all_dates]
    allv = pd.concat(frames, ignore_index=True) if frames else out.copy()
    if not allv.empty and "is_stale" in allv.columns:
        allv = allv[~allv["is_stale"].astype(bool)].copy()
    hist_rows: list[dict[str, Any]] = []
    if is_config:
        allv["_hash"] = allv.apply(lambda r: _history_hash(r, CM_CONFIG_FIELDS), axis=1)
        for cid, grp in allv.sort_values(["cell_id", "valid_from"]).groupby("cell_id", sort=True):
            rows = grp.reset_index(drop=True)
            prev_hash = ""
            prev_vid = ""
            for k in range(len(rows)):
                r = rows.loc[k]
                hist_rows.append(
                    {
                        "cm_version_id": r["version_id"], "version_id": r["version_id"], "cell_id": cid, "tech": r["tech"], "band": r["band"],
                        "valid_from": r["valid_from"], "valid_to": r["valid_to"], "effective_from": r["valid_from"], "effective_to": r["valid_to"] or None,
                        "exported_at": r["exported_at"], "ingested_at": r["ingested_at"], "last_exported_at": r["exported_at"],
                        "tilt_deg": float(r["tilt_deg"]), "azimuth_deg": float(r["azimuth_deg"]), "tx_power_dbm": float(r["tx_power_dbm"]),
                        "antenna_height_m": float(r["antenna_height_m"]), "pci": int(float(r["pci"])), "tac": int(float(r["tac"])), "site_id": r["site_id"],
                        "config_hash": r["_hash"], "prev_config_hash": prev_hash, "prev_version_id": prev_vid,
                    }
                )
                prev_hash, prev_vid = r["_hash"], str(r["version_id"])
        history = pd.DataFrame(hist_rows)
    else:
        def norm_ids(s: Any) -> list[str]:
            return sorted({x.strip() for x in str(s or "").split(",") if x.strip()})

        def nhash(ids: list[str]) -> str:
            return hashlib.sha1("|".join(ids).encode("utf-8")).hexdigest()[:12]

        for cid, grp in allv.sort_values(["cell_id", "valid_from"]).groupby("cell_id", sort=True):
            rows = grp.reset_index(drop=True)
            prev_ids: list[str] = []
            for k in range(len(rows)):
                r = rows.loc[k]
                ids = norm_ids(r["neighbor_ids"])
                hist_rows.append(
                    {
                        "neighbor_version_id": r["version_id"], "version_id": r["version_id"], "cell_id": cid, "tech": r["tech"], "band": r["band"],
                        "valid_from": r["valid_from"], "valid_to": r["valid_to"], "effective_from": r["valid_from"], "effective_to": r["valid_to"] or None,
                        "exported_at": r["exported_at"], "ingested_at": r["ingested_at"], "last_exported_at": r["exported_at"],
                        "neighbor_ids": ",".join(ids), "neighbor_count": len(ids), "neighbor_hash": nhash(ids),
                        "added_neighbors": ",".join(sorted(set(ids) - set(prev_ids))) if k > 0 else "",
                        "removed_neighbors": ",".join(sorted(set(prev_ids) - set(ids))) if k > 0 else "",
                    }
                )
                prev_ids = ids
        history = pd.DataFrame(hist_rows)
    history_name = "cm_config_history" if is_config else "cm_neighbor_history"
    hpath = settings.silver_dir / history_name / "part.parquet"
    hpath.parent.mkdir(parents=True, exist_ok=True)
    history.to_parquet(hpath, index=False, engine="pyarrow")
    audit("history_build", len(valid), len(history), t.ms(), added=max(len(history) - len(allv), 0), issues_detected=0, notes="重建可信有效期历史（子数据集合并版本，保留 valid_from/valid_to/effective_from/effective_to）；过期版本已排除")
    lineage.append(_lineage_row(day_s, dataset_label, "time_validity", "valid_from,valid_to", "effective_from,effective_to", time_zone="UTC", formula="valid_from 含、valid_to 不含；valid_to 为空表示持续有效", detail=f"入库版本 {len(valid)}，过期 {int(valid['is_stale'].sum()) if not valid.empty else 0}，可信历史版本 {len(history)}", records_affected=len(history)))
    lineage.append(_lineage_row(day_s, dataset_label, "freshness", "ingested_at - exported_at", "is_stale", formula="stale if (ingested_at - exported_at) > max_age_hours or < 0", detail=f"max_age_hours={max_age:.0f}", records_affected=int(valid["is_stale"].sum()) if not valid.empty else 0))
    qdf = concat_quarantine(quarantines)
    return audits, dq_rows, qdf, qrecs, lineage, history, out, out_path


def transform_cm(
    settings: Settings, dictionary: DataDictionary, target_date: date, cells: pd.DataFrame, contracts: ContractRegistry
) -> CMResult:
    cfg = _process_history(settings, contracts, dictionary, target_date, cells, "cm_config", dataset_label="cm_config", is_config=True, step_offset=0)
    nb = _process_history(settings, contracts, dictionary, target_date, cells, "cm_neighbors", dataset_label="cm_neighbors", is_config=False, step_offset=len(cfg[0]))
    audits = cfg[0] + nb[0]
    return CMResult(
        audits=audits, dq_issues=cfg[1] + nb[1],
        quarantine=concat_quarantine([cfg[2], nb[2]]), quarantine_records=cfg[3] + nb[3],
        lineage=cfg[4] + nb[4], config_history=cfg[5], neighbor_history=nb[5],
        config_versions_today=cfg[6], neighbor_versions_today=nb[6],
    )
