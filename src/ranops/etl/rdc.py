"""RDC 告警区间加工：独立步骤 + 精确去重/冲突隔离 + 告警码校验 + 按区间重叠的小时级聚合。

告警文本为不可信数据：原样保存在 Silver 并标注，不参与规则判定与 Agent 事实引用。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timezone
from typing import Any

import pandas as pd

from ranops.config import Settings, fmt_ts
from ranops.contracts import ContractRegistry
from ranops.etl.audit import StepAudit, StepTimer, concat_quarantine, make_dq_issue, make_quarantine_record
from ranops.storage.dictionary import DataDictionary
from ranops.storage.lake import list_partition_dates, write_partition

UTC = timezone.utc
VALID_SEVERITIES = {"critical", "major", "minor", "warning"}
HOURLY_COLUMNS = [
    "ts_utc", "date", "cell_id", "alarm_started_cnt", "alarm_total_cnt", "alarm_critical_cnt", "alarm_major_cnt",
    "alarm_outage_cnt", "alarm_neighbor_cnt", "alarm_interference_cnt", "alarm_congestion_cnt",
    "alarm_transport_cnt", "alarm_hardware_cnt", "alarm_availability_cnt", "alarm_other_cnt", "alarm_codes",
]


@dataclass
class RDCResult:
    audits: list[StepAudit] = field(default_factory=list)
    dq_issues: list[dict[str, Any]] = field(default_factory=list)
    quarantine: pd.DataFrame = field(default_factory=pd.DataFrame)
    quarantine_records: list[dict[str, Any]] = field(default_factory=list)
    alarms: pd.DataFrame = field(default_factory=pd.DataFrame)
    hourly: pd.DataFrame = field(default_factory=pd.DataFrame)


def extract_rdc_bronze(settings: Settings, target_date: date, raw_columns: list[str] | None = None) -> tuple[pd.DataFrame, int]:
    day_s = target_date.isoformat()
    raw_columns = raw_columns or []
    src_dir = settings.raw_dir / "rdc_alarms" / f"dt={day_s}"
    files = sorted(src_dir.glob("*.jsonl")) if src_dir.exists() else []
    records: list[dict[str, Any]] = []
    line_count = 0
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            line_count += 1
            try:
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    raise ValueError("JSON 行不是对象")
                obj["_parse_error"] = ""
            except Exception as exc:  # noqa: BLE001
                obj = {"_parse_error": f"{type(exc).__name__}: {exc}"}
            obj["_source_file"] = f"dt={day_s}/{f.name}"
            obj["_raw_line"] = line
            records.append(obj)
    cols = raw_columns + ["_source_file", "_raw_line", "_parse_error"]
    if not records:
        return pd.DataFrame(columns=cols), 0
    df = pd.DataFrame(records)
    for c in cols:
        if c not in df.columns:
            df[c] = ""
    return df[cols], line_count


def _write_bronze(settings: Settings, day_s: str, df: pd.DataFrame) -> None:
    path = settings.bronze_dir / "rdc_alarms_raw" / f"dt={day_s}" / "part.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False, engine="pyarrow")


def transform_rdc(
    settings: Settings, dictionary: DataDictionary, target_date: date, *, cells: pd.DataFrame, contracts: ContractRegistry,
    bronze: pd.DataFrame | None = None,
) -> RDCResult:
    day_s = target_date.isoformat()
    raw_columns = contracts.raw_columns("rdc")
    if bronze is None:
        bronze, _ = extract_rdc_bronze(settings, target_date, raw_columns)
    audits: list[StepAudit] = []
    dq_rows: list[dict[str, Any]] = []
    quarantines: list[pd.DataFrame] = []
    qrecs: list[dict[str, Any]] = []
    order = 0

    def audit(step: str, before: int, after: int, ms: float, **kw: Any) -> None:
        nonlocal order
        order += 1
        audits.append(StepAudit(target_date=day_s, dataset="rdc", step=step, step_order=order, rows_before=before, rows_after=after, duration_ms=ms, **kw))

    def quarantine(rows: pd.DataFrame, reason: str, step: str, issue_type: str, detail: str) -> None:
        if rows.empty:
            return
        q = rows.copy()
        q["_quarantine_reason"] = reason
        q["_quarantine_step"] = step
        quarantines.append(q)

    audit("bronze_load", len(bronze), len(bronze), 0.0, issues_detected=0, notes="读取 RDC 告警区间 JSONL 分片")

    # ---------------- Schema / 区间合法性 ----------------
    t = StepTimer()
    before = len(bronze)
    df = bronze.copy().reset_index(drop=True)
    for c in raw_columns + ["_source_file", "_raw_line", "_parse_error"]:
        df[c] = df[c].fillna("").astype(str)
    df["_parse_error"] = df["_parse_error"].replace("nan", "").replace("None", "")
    master_cells = set(cells["cell_id"])
    bad_idx: list[int] = []
    parsed_start: dict[int, pd.Timestamp] = {}
    parsed_end: dict[int, pd.Timestamp | None] = {}
    for i in df.index:
        row = df.loc[i]
        err: tuple[str, str] | None = None
        if row["_parse_error"]:
            err = ("_raw_line", f"JSON 解析失败: {row['_parse_error']}")
        elif not row["alarm_id"].strip():
            err = ("alarm_id", "缺少 alarm_id")
        elif not row["cell_id"].strip() or row["cell_id"] not in master_cells:
            err = ("cell_id", f"未知小区: {row['cell_id']}")
        elif row["severity"] not in VALID_SEVERITIES:
            err = ("severity", f"非法告警级别: {row['severity']}")
        else:
            st = pd.to_datetime(row["alarm_start_ts"], utc=True, errors="coerce")
            if pd.isna(st):
                err = ("alarm_start_ts", f"区间开始时间无法解析: {row['alarm_start_ts']}")
            else:
                en = pd.to_datetime(row["alarm_end_ts"], utc=True, errors="coerce") if row["alarm_end_ts"].strip() else pd.NaT
                if row["alarm_end_ts"].strip() and pd.isna(en):
                    err = ("alarm_end_ts", f"区间结束时间无法解析: {row['alarm_end_ts']}")
                elif not pd.isna(en) and en < st:
                    err = ("alarm_end_ts", f"告警区间非法：end {row['alarm_end_ts']} 早于 start {row['alarm_start_ts']}")
                else:
                    parsed_start[i] = st.tz_convert("UTC").tz_localize(None)
                    parsed_end[i] = None if pd.isna(en) else en.tz_convert("UTC").tz_localize(None)
        if err is not None:
            col, detail = err
            bad_idx.append(i)
            dq_rows.append(make_dq_issue(dataset="rdc", date=day_s, issue_type="schema_error", cell_id=row["cell_id"], ts_utc=row["alarm_start_ts"], column=col, detail=detail, raw_value=row[col] if col in df.columns else "", action="quarantined", source_file=row["_source_file"]))
            qrecs.append(make_quarantine_record(dataset="rdc", date=day_s, step="schema_validation", reason="alarm_interval_or_schema_invalid", issue_type="schema_error", row=row, cell_id=row["cell_id"], ts_utc=row["alarm_start_ts"], source_file=row["_source_file"], detail=detail))
    if bad_idx:
        quarantine(df.loc[bad_idx], "schema_error", "schema_validation", "schema_error", "告警区间/Schema 非法")
    good_idx = df.index.difference(bad_idx).tolist()
    valid = df.loc[good_idx].reset_index(drop=True)
    valid["start_dt"] = [parsed_start[o] for o in good_idx]
    valid["end_dt"] = [parsed_end[o] for o in good_idx]
    audit("schema_validation", before, len(valid), t.ms(), quarantined=len(bad_idx), issues_detected=len(bad_idx), notes="区间 [start,end) 合法性、关键维度校验")

    # ---------------- 精确重复 ----------------
    t = StepTimer()
    before = len(valid)
    if not valid.empty:
        compare_cols = raw_columns
        sig = valid[compare_cols].map(lambda v: "" if pd.isna(v) else repr(v)).agg("|".join, axis=1)
        work = valid.assign(_sig=sig)
        dup = work.duplicated(subset=["alarm_id", "_sig"], keep="first")
        for i in work.index[dup]:
            row = work.loc[i]
            dq_rows.append(make_dq_issue(dataset="rdc", date=day_s, issue_type="duplicate", cell_id=row["cell_id"], ts_utc=fmt_ts(row["start_dt"].to_pydatetime()), column="alarm_id", detail=f"告警编号 {row['alarm_id']} 内容完全一致：精确重复直接删除", raw_value=row["alarm_id"], action="deduplicated", source_file=row["_source_file"]))
        valid = work.loc[~dup].drop(columns=["_sig"]).reset_index(drop=True)
    else:
        dup = pd.Series(dtype=bool)
    audit("exact_deduplicate", before, len(valid), t.ms(), repaired=int(dup.sum()) if len(dup) else 0, issues_detected=int(dup.sum()) if len(dup) else 0, notes="仅删除内容完全一致的精确重复")

    # ---------------- 业务键冲突（alarm_id 相同但内容不同）→ 全部隔离 ----------------
    t = StepTimer()
    before = len(valid)
    conflicts = 0
    q_idx: list[int] = []
    if not valid.empty:
        policy = contracts.conflict_policy("rdc")
        if policy != "quarantine_all_and_record_conflict":
            raise ValueError(f"未实现的冲突策略: {policy}")
        cmask = valid.groupby("alarm_id", dropna=False)["alarm_id"].transform("size") > 1
        conflict_rows_list = []
        for _, grp in valid.loc[cmask].groupby("alarm_id", sort=True):
            conflicts += 1
            diff_cols = [c for c in raw_columns if c != "alarm_id" and grp[c].astype(str).nunique(dropna=False) > 1]
            row0 = grp.iloc[0]
            detail = f"业务键 [alarm_id] 相同但内容冲突（差异列: {','.join(diff_cols)}）；策略={policy} 全部隔离"
            dq_rows.append(make_dq_issue(dataset="rdc", date=day_s, issue_type="conflict", cell_id=row0["cell_id"], ts_utc=fmt_ts(row0["start_dt"].to_pydatetime()), column=",".join(diff_cols), detail=detail, raw_value="; ".join(f"{c}=[{','.join(sorted(set(grp[c].astype(str))))}]" for c in diff_cols[:5]), action="quarantined_conflict", source_file=row0["_source_file"]))
            for i in grp.index:
                r = valid.loc[i]
                qrecs.append(make_quarantine_record(dataset="rdc", date=day_s, step="conflict_resolution", reason="business_key_conflict", issue_type="conflict", row=r, cell_id=r["cell_id"], ts_utc=fmt_ts(r["start_dt"].to_pydatetime()), source_file=r["_source_file"], detail=detail))
                q_idx.append(int(i))
                conflict_rows_list.append(int(i))
        if conflict_rows_list:
            quarantine(valid.loc[conflict_rows_list], "business_key_conflict", "conflict_resolution", "conflict", "alarm_id 冲突，全部隔离")
        valid = valid.drop(index=sorted(set(q_idx))).reset_index(drop=True)
    audit("conflict_resolution", before, len(valid), t.ms(), conflicts=conflicts, quarantined=len(set(q_idx)), issues_detected=conflicts, notes="alarm_id 精确重复已删除；内容冲突按策略全部隔离并记录")

    # ---------------- 告警码字典校验 ----------------
    t = StepTimer()
    before = len(valid)
    unknown_mask = ~valid["alarm_code"].isin(dictionary.alarm_codes.keys()) if not valid.empty else pd.Series(dtype=bool)
    if not valid.empty:
        valid["is_known_code"] = ~unknown_mask
        valid["alarm_name"] = valid["alarm_code"].map(lambda c: dictionary.alarm_codes.get(c, {}).get("name", "未知告警码"))
        valid["alarm_category"] = valid["alarm_code"].map(lambda c: dictionary.alarm_codes.get(c, {}).get("category", "unknown"))
        for i in valid.index[unknown_mask]:
            row = valid.loc[i]
            detail = f"告警码 {row['alarm_code']} 不在数据字典 alarm_codes 中，隔离且不参与小时聚合"
            dq_rows.append(make_dq_issue(dataset="rdc", date=day_s, issue_type="unknown_alarm_code", cell_id=row["cell_id"], ts_utc=fmt_ts(row["start_dt"].to_pydatetime()), column="alarm_code", detail=detail, raw_value=row["alarm_code"], action="quarantined_from_aggregation", source_file=row["_source_file"]))
            qrecs.append(make_quarantine_record(dataset="rdc", date=day_s, step="code_validation", reason="unknown_alarm_code", issue_type="unknown_alarm_code", row=row, cell_id=row["cell_id"], ts_utc=fmt_ts(row["start_dt"].to_pydatetime()), source_file=row["_source_file"], detail=detail))
        if unknown_mask.any():
            quarantine(valid.loc[unknown_mask], "unknown_alarm_code", "code_validation", "unknown_alarm_code", "未知告警码")
    else:
        for c in ("is_known_code", "alarm_name", "alarm_category"):
            valid[c] = pd.Series(dtype=object)
    audit("code_validation", before, len(valid), t.ms(), quarantined=int(unknown_mask.sum()) if len(unknown_mask) else 0, issues_detected=int(unknown_mask.sum()) if len(unknown_mask) else 0, notes="未知告警码隔离且不参与聚合；原始文本保留但标注为不可信")

    # 写 Silver 告警区间表（含未知码标记，便于审计；聚合仅用已知码）
    alarms_out = valid.copy()
    if not alarms_out.empty:
        alarms_out["ts_utc"] = alarms_out["start_dt"].map(lambda v: fmt_ts(v.to_pydatetime()))
        alarms_out["cleared_ts_utc"] = ["" if pd.isna(v) else fmt_ts(v.to_pydatetime()) for v in alarms_out["end_dt"]]
        alarms_out["start_ts_utc"] = alarms_out["ts_utc"]
        alarms_out["end_ts_utc"] = alarms_out["cleared_ts_utc"]
        alarms_out["is_open"] = alarms_out["end_dt"].isna()
        alarms_out["duration_minutes"] = [
            None if pd.isna(v) else round((v - s).total_seconds() / 60.0, 2) for s, v in zip(alarms_out["start_dt"], alarms_out["end_dt"])
        ]
        alarms_out = alarms_out[raw_columns + ["ts_utc", "cleared_ts_utc", "start_ts_utc", "end_ts_utc", "duration_minutes", "is_open", "is_known_code", "alarm_name", "alarm_category", "_source_file"]]
    else:
        alarms_out = pd.DataFrame(columns=raw_columns + ["ts_utc", "cleared_ts_utc", "start_ts_utc", "end_ts_utc", "duration_minutes", "is_open", "is_known_code", "alarm_name", "alarm_category", "_source_file"])
    write_partition(alarms_out, settings.silver_dir, "rdc_alarms", day_s)

    # ---------------- 按区间重叠的小时级聚合（读取全部已入库区间，含跨日告警） ----------------
    t = StepTimer()
    all_dates = list_partition_dates(settings.silver_dir, "rdc_alarms")
    frames = []
    for d in all_dates:
        f = pd.read_parquet(settings.silver_dir / "rdc_alarms" / f"dt={d}" / "part.parquet")
        if not f.empty:
            frames.append(f)
    all_alarms = pd.concat(frames, ignore_index=True) if frames else alarms_out
    known = all_alarms[all_alarms["is_known_code"].astype(bool)].copy() if not all_alarms.empty else all_alarms
    before_agg = int(len(known))
    rows: list[dict[str, Any]] = []
    if not known.empty:
        known["_start"] = pd.to_datetime(known["start_ts_utc"], utc=True).dt.tz_convert("UTC").dt.tz_localize(None)
        known["_end"] = pd.to_datetime(known["end_ts_utc"].replace("", None), utc=True, errors="coerce").dt.tz_convert("UTC").dt.tz_localize(None)
        day_start = pd.Timestamp(target_date)
        for h in range(24):
            hs = day_start + pd.Timedelta(hours=h)
            he = hs + pd.Timedelta(hours=1)
            active = known[(known["_start"] < he) & (known["_end"].isna() | (known["_end"] > hs))]
            if active.empty:
                continue
            started_mask = (active["_start"] >= hs) & (active["_start"] < he)
            for cid, grp in active.groupby("cell_id", sort=True):
                cats = grp["alarm_category"].value_counts().to_dict()
                started = int(started_mask.loc[grp.index].sum())
                rows.append(
                    {
                        "ts_utc": fmt_ts(hs.to_pydatetime()), "date": day_s, "cell_id": cid,
                        "alarm_started_cnt": started, "alarm_total_cnt": int(len(grp)),
                        "alarm_critical_cnt": int(grp["severity"].eq("critical").sum()),
                        "alarm_major_cnt": int(grp["severity"].eq("major").sum()),
                        "alarm_outage_cnt": int(cats.get("outage", 0)), "alarm_neighbor_cnt": int(cats.get("neighbor_issue", 0)),
                        "alarm_interference_cnt": int(cats.get("interference", 0)), "alarm_congestion_cnt": int(cats.get("congestion", 0)),
                        "alarm_transport_cnt": int(cats.get("transport", 0)), "alarm_hardware_cnt": int(cats.get("hardware", 0)),
                        "alarm_availability_cnt": int(cats.get("availability", 0)), "alarm_other_cnt": int(cats.get("other", 0)),
                        "alarm_codes": ",".join(sorted(grp["alarm_code"].astype(str).unique().tolist())),
                    }
                )
    hourly = pd.DataFrame(rows, columns=HOURLY_COLUMNS) if rows else pd.DataFrame(columns=HOURLY_COLUMNS)
    write_partition(hourly, settings.silver_dir, "rdc_alarm_hourly", day_s)
    audit("hourly_interval_aggregation", before_agg, len(hourly), t.ms(), issues_detected=0, notes="按 [start,end) 区间与小时窗口重叠计数（alarm_total_cnt=活动告警数；alarm_started_cnt=小时内新发起数）；跨日/持续中(open)告警均计入活动")
    return RDCResult(audits=audits, dq_issues=dq_rows, quarantine=concat_quarantine(quarantines), quarantine_records=qrecs, alarms=alarms_out, hourly=hourly)
