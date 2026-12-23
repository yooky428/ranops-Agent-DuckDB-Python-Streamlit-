"""Copilot 评测独立 oracle：直接读取 Parquet / 隐藏真值独立计算，不导入被测 copilot 工具或分析器。

用途仅限评测：业务工具与工作流不导入本模块；oracle 不调用被测实现。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ranops.config import Settings

UTC = timezone.utc

RATIO = {
    "resource_utilization_rate": ("res_used", "res_available"),
    "availability_rate": ("avail_minutes", "total_minutes"),
    "access_success_rate": ("access_successes", "access_attempts"),
    "ho_success_rate": ("ho_successes", "ho_attempts"),
    "drop_rate": ("drop_abnormal", "drop_total"),
}
WEIGHTED = {"dl_thpt_kbps": "dl_traffic_mb", "ul_thpt_kbps": "ul_traffic_mb"}
SUM_METRICS = {"dl_traffic_mb", "ul_traffic_mb", "drop_count", "drop_attempt_count", "ho_success_count", "ho_attempt_count", "access_success_count", "access_attempt_count"}
MEAN_METRICS = {"active_users"}
MEDIAN_METRICS = {"coverage_dbm", "quality_db", "interference_dbm"}
ALL_TECH = {"GSM", "UMTS", "LTE", "NR"}
TECHS = {
    "resource_utilization_rate": ALL_TECH, "availability_rate": ALL_TECH, "access_success_rate": ALL_TECH,
    "ho_success_rate": ALL_TECH, "drop_rate": ALL_TECH, "dl_thpt_kbps": {"UMTS", "LTE", "NR"}, "ul_thpt_kbps": {"UMTS", "LTE", "NR"},
    "dl_traffic_mb": ALL_TECH, "ul_traffic_mb": ALL_TECH, "active_users": ALL_TECH, "coverage_dbm": ALL_TECH,
    "quality_db": ALL_TECH, "interference_dbm": ALL_TECH,
    "drop_count": ALL_TECH, "drop_attempt_count": ALL_TECH, "ho_success_count": ALL_TECH, "ho_attempt_count": ALL_TECH,
    "access_success_count": ALL_TECH, "access_attempt_count": ALL_TECH,
}
TOL = {
    "ratio": 0.001, "kbps": 5.0, "dBm": 0.05, "dB": 0.05, "MB": 1.0, "users": 0.5, "count": 0.5,
    "degree": 0.01, "minutes": 0.5, "percent": 0.1,
}
RULE_BY_CATEGORY = {
    "outage": "R-OUT-001", "congestion": "R-CONG-001", "interference": "R-INTF-001", "weak_coverage": "R-COV-001",
    "neighbor_issue": "R-NBR-001", "config_regression": "R-CFG-001",
}
UNIT_BY_METRIC = {
    "resource_utilization_rate": "ratio", "availability_rate": "ratio", "access_success_rate": "ratio",
    "ho_success_rate": "ratio", "drop_rate": "ratio", "dl_thpt_kbps": "kbps", "ul_thpt_kbps": "kbps",
    "dl_traffic_mb": "MB", "ul_traffic_mb": "MB", "active_users": "users", "coverage_dbm": "dBm", "quality_db": "dB",
    "interference_dbm": "dBm", "drop_count": "count", "drop_attempt_count": "count", "ho_success_count": "count",
    "ho_attempt_count": "count", "access_success_count": "count", "access_attempt_count": "count",
}


def _iso(s: str | datetime) -> str:
    if isinstance(s, str):
        return s.replace("+00:00", "Z")
    return s.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dt(s: str) -> datetime:
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)


def _read_dataset(base: Path) -> pd.DataFrame:
    files = sorted(base.glob("**/*.parquet"))
    if not files:
        return pd.DataFrame()
    return pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)


def _check(label: str, value: Any, unit: str = "", tol: float | None = None) -> dict[str, Any]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return {"label": label, "value": None, "tol": 0.0}
    return {"label": label, "value": round(v, 6), "tol": float(tol if tol is not None else TOL.get(unit, 0.001)), "unit": unit}


class IndependentOracle:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._cache: dict[str, pd.DataFrame] = {}

    # ---------- loaders ----------
    def _load(self, key: str) -> pd.DataFrame:
        if key in self._cache:
            return self._cache[key]
        g, s = self.settings.gold_dir, self.settings.silver_dir
        paths = {
            "cell_hourly": g / "cell_hourly", "anomaly": g / "anomaly_hourly", "dq": g / "dq_issues",
            "cm": s / "cm_config_history", "nb": s / "cm_neighbor_history", "alarms": s / "rdc_alarms",
        }
        self._cache[key] = _read_dataset(paths[key])
        return self._cache[key]

    def _truth(self) -> dict[str, Any]:
        return json.loads((self.settings.ground_truth_dir / "truth.json").read_text(encoding="utf-8"))

    def _cells(self) -> pd.DataFrame:
        return self._load("cell_hourly")[["cell_id", "tech", "band"]].drop_duplicates("cell_id").sort_values("cell_id").reset_index(drop=True)

    # ---------- independent KPI math ----------
    def _rows(self, cell_ids: list[str], start: datetime, end: datetime, metric: str) -> pd.DataFrame:
        df = self._load("cell_hourly")
        if df.empty or metric not in TECHS:
            return pd.DataFrame()
        d = df[df["cell_id"].isin(cell_ids) & df["tech"].isin(TECHS[metric])].copy()
        d["ts_dt"] = pd.to_datetime(d["ts_utc"], utc=True)
        d["date_s"] = d["date"].astype(str).str[:10]
        d = d[(d["ts_dt"] >= pd.Timestamp(start)) & (d["ts_dt"] < pd.Timestamp(end))]
        return d

    def _obs(self, df: pd.DataFrame, metric: str) -> pd.DataFrame:
        if df.empty:
            return df
        d = df.copy()
        imp_col = f"imputed_{metric}"
        if imp_col in d.columns:
            d = d[~d[imp_col].fillna(False).astype(bool)]
        if metric in RATIO:
            num, den = RATIO[metric]
            n = pd.to_numeric(d[num], errors="coerce")
            de = pd.to_numeric(d[den], errors="coerce")
            mask = n.notna() & de.notna() & (de > 0)
            d = d[mask].copy()
            d["_v"] = n[mask].to_numpy(float) / de[mask].to_numpy(float)
            d["_num"], d["_den"] = n[mask].to_numpy(float), de[mask].to_numpy(float)
        elif metric in WEIGHTED:
            w = pd.to_numeric(d[WEIGHTED[metric]], errors="coerce")
            v = pd.to_numeric(d[metric], errors="coerce")
            mask = v.notna() & w.notna() & (w > 0)
            d = d[mask].copy()
            d["_v"] = v[mask].to_numpy(float)
            d["_w"] = w[mask].to_numpy(float)
        else:
            v = pd.to_numeric(d[metric], errors="coerce")
            d = d[v.notna()].copy()
            d["_v"] = pd.to_numeric(d[metric], errors="coerce")[v.notna()].to_numpy(float)
        return d

    def _agg_obs(self, obs: pd.DataFrame, metric: str) -> float | None:
        if obs is None or obs.empty:
            return None
        if metric in RATIO:
            den = float(obs["_den"].sum())
            return float(obs["_num"].sum() / den) if den > 0 else None
        if metric in WEIGHTED:
            w = float(obs["_w"].sum())
            return float((obs["_v"] * obs["_w"]).sum() / w) if w > 0 else None
        vals = obs["_v"].dropna()
        if vals.empty:
            return None
        if metric in SUM_METRICS:
            return float(vals.sum())
        if metric in MEDIAN_METRICS:
            return float(vals.median())
        return float(vals.mean())

    def _window_value(self, cell_id: str, metric: str, start: datetime, end: datetime) -> tuple[float | None, int]:
        rows = self._rows([cell_id], start, end, metric)
        obs = self._obs(rows, metric)
        return self._agg_obs(obs, metric), int(len(obs))

    def _baseline_median(self, cell_id: str, metric: str, start: datetime, end: datetime, days: int = 14) -> tuple[float | None, int]:
        target = self._rows([cell_id], start, end, metric)
        if target.empty:
            return None, 0
        sd = start.date()
        lo, hi = (sd - timedelta(days=days)).isoformat(), (sd - timedelta(days=1)).isoformat()
        base = self._rows([cell_id], _dt(lo + "T00:00:00Z"), _dt((sd).isoformat() + "T00:00:00Z"), metric)
        local_hours = sorted({int(x) for x in target["local_hour"].dropna().tolist()})
        base = base[base["date_s"].between(lo, hi) & base["local_hour"].isin(local_hours)]
        obs = self._obs(base, metric)
        vals = obs["_v"].to_numpy(float) if not obs.empty else np.array([])
        if vals.size == 0:
            return None, 0
        return float(np.median(vals)), int(vals.size)

    def _daily(self, cell_id: str, metric: str, start: datetime, end: datetime) -> list[tuple[str, float]]:
        rows = self._rows([cell_id], start, end, metric)
        obs = self._obs(rows, metric)
        out: list[tuple[str, float]] = []
        if obs.empty:
            return out
        for d, grp in obs.groupby("date_s", sort=True):
            v = self._agg_obs(grp, metric)
            if v is not None:
                out.append((str(d), float(v)))
        return out

    # ---------- oracle types ----------
    def cell_kpi(self, spec: dict[str, Any]) -> dict[str, Any]:
        metric, cell = spec["metric"], spec["cell_id"]
        start, end = _dt(spec["start"]), _dt(spec["end"])
        if spec.get("daily"):
            daily = self._daily(cell, metric, start, end)
            vals = [v for _, v in daily]
            numbers = [_check("daily_mean", float(np.mean(vals)), UNIT_BY_METRIC.get(metric, ""))] if vals else []
            if daily:
                numbers += [
                    _check("first_day", daily[0][1], UNIT_BY_METRIC.get(metric, "")),
                    _check("last_day", daily[-1][1], UNIT_BY_METRIC.get(metric, "")),
                    _check("min_day", min(vals), UNIT_BY_METRIC.get(metric, "")),
                    _check("max_day", max(vals), UNIT_BY_METRIC.get(metric, "")),
                ]
            return {"expected_tool": "query_kpi", "expected_status": "answered", "required_cells": [cell], "numbers": numbers}
        value, n = self._window_value(cell, metric, start, end)
        numbers = [_check("value", value, UNIT_BY_METRIC.get(metric, ""))] if value is not None else []
        if spec.get("baseline", False):
            med, bn = self._baseline_median(cell, metric, start, end)
            if med is not None:
                numbers.append(_check("baseline_median", med, UNIT_BY_METRIC.get(metric, "")))
        return {"expected_tool": "query_kpi", "expected_status": "answered", "required_cells": [cell], "numbers": numbers}

    def rank_cells(self, spec: dict[str, Any]) -> dict[str, Any]:
        metric, tech = spec["metric"], spec.get("tech")
        start, end = _dt(spec["start"]), _dt(spec["end"])
        direction = spec.get("direction", "desc")
        limit = int(spec.get("limit", 3))
        cells = self._cells()
        cells = cells[cells["tech"].isin(TECHS[metric])]
        if tech:
            cells = cells[cells["tech"] == tech]
        req_hours = int((end - start).total_seconds() // 3600)
        vals = []
        for cid in cells["cell_id"].tolist():
            v, n = self._window_value(str(cid), metric, start, end)
            if v is not None and req_hours > 0 and (n / req_hours) >= 0.5:
                vals.append((str(cid), v))
        vals.sort(key=lambda x: ((-x[1]) if direction == "desc" else x[1], x[0]))
        top = vals[:limit]
        numbers = [_check(f"top{i+1}_{cid}", v, UNIT_BY_METRIC.get(metric, "")) for i, (cid, v) in enumerate(top)]
        return {"expected_tool": "rank_cells", "expected_status": "answered", "required_cells": [c for c, _ in top], "numbers": numbers, "ranking": [c for c, _ in top]}

    def anomaly_case(self, spec: dict[str, Any]) -> dict[str, Any]:
        cell = spec.get("cell_id")
        start, end = _dt(spec["start"]), _dt(spec["end"])
        df = self._load("anomaly")[["ts_utc", "cell_id", "tech", "is_anomaly", "anomaly_score"]].copy() if not self._load("anomaly").empty else pd.DataFrame()
        out: dict[str, Any] = {"expected_tool": "get_anomaly_cases", "expected_status": "answered", "required_cells": [cell] if cell else [], "numbers": []}
        if df.empty:
            out["expected_status"] = "insufficient_evidence"
            return out
        df["ts_dt"] = pd.to_datetime(df["ts_utc"], utc=True)
        d = df[df["is_anomaly"].fillna(False).astype(bool) & (df["ts_dt"] >= pd.Timestamp(start)) & (df["ts_dt"] < pd.Timestamp(end))]
        if cell:
            d = d[d["cell_id"] == cell]
        cases = []
        for cid, grp in d.groupby("cell_id", sort=True):
            ts = sorted(grp["ts_dt"].unique())
            if not ts:
                continue
            cur = [ts[0]]
            eps = []
            for t in ts[1:]:
                if t - cur[-1] <= pd.Timedelta(hours=3):
                    cur.append(t)
                else:
                    eps.append(cur)
                    cur = [t]
            eps.append(cur)
            for ep in eps:
                if len(ep) < 2:
                    continue
                end_t = ep[-1] + pd.Timedelta(hours=1)
                sub = grp[(grp["ts_dt"] >= ep[0]) & (grp["ts_dt"] < end_t)]
                cases.append({"cell_id": str(cid), "start": ep[0], "end": end_t, "duration": int((end_t - ep[0]).total_seconds() // 3600),
                              "anomaly_hours": len(ep), "peak": float(pd.to_numeric(sub["anomaly_score"], errors="coerce").fillna(0).max())})
        cases.sort(key=lambda c: (-c["peak"], c["start"], c["cell_id"]))
        if not cases:
            out["expected_status"] = "insufficient_evidence"
            return out
        top = cases[0]
        out["required_cells"] = [top["cell_id"]]
        out["numbers"] = [_check("duration_hours", top["duration"], "count"), _check("anomaly_hours", top["anomaly_hours"], "count"), _check("peak_abs_z", top["peak"], "count", 0.01)]
        return out

    def cm_change(self, spec: dict[str, Any]) -> dict[str, Any]:
        cell, start, end = spec["cell_id"], _dt(spec["start"]), _dt(spec["end"])
        df = self._load("cm").copy()
        df["valid_from_s"] = pd.to_datetime(df["valid_from"], utc=True)
        d = df[(df["cell_id"] == cell) & (df["valid_from_s"] >= pd.Timestamp(start)) & (df["valid_from_s"] <= pd.Timestamp(end))].sort_values("valid_from_s")
        hist = df[df["cell_id"] == cell].sort_values("valid_from_s").reset_index(drop=True)
        numbers: list[dict[str, Any]] = []
        subs: list[str] = []
        required_fields = spec.get("fields") or []
        for _, row in d.iterrows():
            pos = hist.index[hist["version_id"] == row["version_id"]]
            if len(pos) == 0 or pos[0] == 0:
                continue
            prev = hist.iloc[pos[0] - 1]
            for f in required_fields:
                a, b = prev.get(f), row.get(f)
                if f in ("pci", "tac"):
                    continue
                unit = "degree" if f in ("tilt_deg", "azimuth_deg", "antenna_height_m") else "dBm"
                numbers.extend([_check(f"{f}_from", a, unit), _check(f"{f}_to", b, unit), _check(f"{f}_delta", float(b) - float(a), unit)])
            if spec.get("snapshot_value_field") and required_fields:
                f = required_fields[0]
                numbers.append(_check(f"{f}_snapshot", row.get(f), "degree"))
            subs.append(_iso(row["valid_from"]))
        return {"expected_tool": "compare_cm", "expected_status": "answered", "required_cells": [cell], "numbers": numbers, "required_substrings": subs}

    def cm_neighbor(self, spec: dict[str, Any]) -> dict[str, Any]:
        cell, start, end = spec["cell_id"], _dt(spec["start"]), _dt(spec["end"])
        df = self._load("nb").copy()
        df["valid_from_s"] = pd.to_datetime(df["valid_from"], utc=True)
        hist = df[df["cell_id"] == cell].sort_values("valid_from_s").reset_index(drop=True)
        expected_removed: set[str] = set()
        expected_added: set[str] = set()
        subs: list[str] = []
        for i, row in hist.iterrows():
            if not (pd.Timestamp(start) <= row["valid_from_s"] <= pd.Timestamp(end)):
                continue
            prev = hist.iloc[i - 1] if i > 0 else None
            pset = {x for x in str(prev.get("neighbor_ids", "") if prev is not None else "").split(",") if x}
            cset = {x for x in str(row.get("neighbor_ids", "")).split(",") if x}
            if prev is not None and cset != pset:
                expected_removed |= (pset - cset)
                expected_added |= (cset - pset)
                subs.append(_iso(row["valid_from"]))
        subs.extend(sorted(expected_removed))
        return {"expected_tool": "compare_cm", "expected_status": "answered", "required_cells": [cell], "numbers": [], "required_substrings": subs,
                "expected_removed": sorted(expected_removed), "expected_added": sorted(expected_added)}

    def alerts(self, spec: dict[str, Any]) -> dict[str, Any]:
        start, end = _dt(spec["start"]), _dt(spec["end"])
        df = self._load("alarms").copy()
        st = pd.to_datetime(df["alarm_start_ts"], utc=True)
        en = pd.to_datetime(df["alarm_end_ts"], utc=True)
        mask = (st < pd.Timestamp(end)) & (en.isna() | (en > pd.Timestamp(start)))
        if spec.get("cell_id"):
            mask &= df["cell_id"] == spec["cell_id"]
        if spec.get("code"):
            mask &= df["alarm_code"] == spec["code"]
        if spec.get("category"):
            mask &= df["alarm_category"] == spec["category"]
        d = df[mask]
        numbers = [_check("total_matched", len(d), "count", 0.0)]
        for code in spec.get("codes") or []:
            numbers.append(_check(f"code_{code}", int((d["alarm_code"] == code).sum()), "count", 0.0))
        return {"expected_tool": "search_alerts", "expected_status": "answered" if len(d) else "insufficient_evidence", "required_cells": [spec["cell_id"]] if spec.get("cell_id") else [], "numbers": numbers}

    def dq(self, spec: dict[str, Any]) -> dict[str, Any]:
        day = spec["date"]
        df = self._load("dq").copy()
        df["date_s"] = df["date"].astype(str).str[:10]
        d = df[df["date_s"] == day]
        numbers = [_check("total_dq", len(d), "count", 0.0)]
        for it in spec.get("types") or []:
            numbers.append(_check(f"dq_{it}", int((d["issue_type"] == it).sum()), "count", 0.0))
        return {"expected_tool": "prepare_report_data", "expected_status": "data_quality_issue" if len(d) else "answered", "numbers": numbers}

    def report(self, spec: dict[str, Any]) -> dict[str, Any]:
        day = spec["date"]
        start = _dt(day + "T00:00:00Z")
        end = start + timedelta(days=1)
        cell_ids = spec.get("cell_ids") or []
        # KPI summary row count
        cells = self._cells()
        tech = spec.get("tech")
        if tech:
            cells = cells[cells["tech"] == tech]
        if cell_ids:
            cells = cells[cells["cell_id"].isin(cell_ids)]
        cell_list = cells["cell_id"].tolist()
        numbers = [_check("cells_in_scope", len(cell_list), "count", 0.0)]
        # DQ
        dq = self._load("dq").copy()
        dq["date_s"] = dq["date"].astype(str).str[:10]
        dd = dq[dq["date_s"] == day]
        if cell_ids:
            dd = dd[dd["cell_id"].isin(cell_ids)]
        numbers.append(_check("dq_total", len(dd), "count", 0.0))
        # anomaly cases within day (same episode definition)
        an = self._load("anomaly").copy()
        an["ts_dt"] = pd.to_datetime(an["ts_utc"], utc=True)
        a = an[an["is_anomaly"].fillna(False).astype(bool) & (an["ts_dt"] >= pd.Timestamp(start)) & (an["ts_dt"] < pd.Timestamp(end))]
        if cell_list:
            a = a[a["cell_id"].isin(cell_list)]
        n_cases = 0
        for _cid, grp in a.groupby("cell_id"):
            ts = sorted(grp["ts_dt"].unique())
            if not ts:
                continue
            run = 1
            best = 1
            for i in range(1, len(ts)):
                if ts[i] - ts[i - 1] <= pd.Timedelta(hours=3):
                    run += 1
                    best = max(best, run)
                else:
                    run = 1
            # count episodes of >=2 anomaly hours
            eps = 1
            cur = 1
            for i in range(1, len(ts)):
                if ts[i] - ts[i - 1] <= pd.Timedelta(hours=3):
                    cur += 1
                else:
                    if cur < 2:
                        eps -= 1
                    eps += 1
                    cur = 1
            if cur < 2:
                eps -= 1
            n_cases += max(0, eps)
        numbers.append(_check("anomaly_cases", n_cases, "count", 0.0))
        # alerts total (no cell filter only; alert counts with cell filter not asserted)
        if not cell_ids:
            al = self._load("alarms").copy()
            st = pd.to_datetime(al["alarm_start_ts"], utc=True)
            en = pd.to_datetime(al["alarm_end_ts"], utc=True)
            m = (st < pd.Timestamp(end)) & (en.isna() | (en > pd.Timestamp(start)))
            if tech:
                al_cells = set(self._cells().query("tech == @tech")["cell_id"])
                m &= al["cell_id"].isin(al_cells)
            numbers.append(_check("alerts_total", int(m.sum()), "count", 0.0))
        return {"expected_tool": "prepare_report_data", "expected_status": "answered", "numbers": numbers, "required_cells": cell_ids}

    def diagnosis(self, spec: dict[str, Any]) -> dict[str, Any]:
        truth = self._truth()
        sc = next(s for s in truth["scenarios"] if s["scenario_id"] == spec["scenario_id"])
        out: dict[str, Any] = {
            "expected_tool": spec.get("expected_tool", "get_case_evidence"), "expected_status": "answered",
            "required_cells": [sc["cell_id"]], "diagnosis_category": sc["category"], "diagnosis_rule_id": RULE_BY_CATEGORY.get(sc["category"]),
            "numbers": [],
        }
        if spec.get("case_start") and spec.get("case_end"):
            scan = self.anomaly_case({"cell_id": sc["cell_id"], "start": spec["case_start"], "end": spec["case_end"]})
            out["numbers"] = scan["numbers"]
            if scan.get("required_cells"):
                out["required_cells"] = scan["required_cells"]
        if spec.get("fields"):
            cm = self.cm_change({"cell_id": sc["cell_id"], "start": spec["cm_start"], "end": spec["cm_end"], "fields": spec["fields"]})
            out["numbers"].extend(cm["numbers"])
        return out

    def status_only(self, spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "expected_tool": spec.get("expected_tool"), "expected_status": spec.get("expected_status", "insufficient_evidence"),
            "required_cells": spec.get("required_cells") or [], "numbers": [], "required_substrings": spec.get("required_substrings") or [],
        }

    def evaluate(self, case_spec: dict[str, Any]) -> dict[str, Any]:
        o = case_spec["oracle"]
        t = o["type"]
        fn = {
            "cell_kpi": self.cell_kpi, "rank_cells": self.rank_cells, "anomaly_case": self.anomaly_case,
            "cm_change": self.cm_change, "cm_neighbor": self.cm_neighbor, "alerts": self.alerts, "dq": self.dq,
            "report": self.report, "diagnosis": self.diagnosis, "status_only": self.status_only,
        }[t]
        res = fn(o)
        res.setdefault("numbers", [])
        res.setdefault("required_cells", [])
        res.setdefault("required_substrings", [])
        res.setdefault("diagnosis_category", o.get("diagnosis_category"))
        res.setdefault("diagnosis_rule_id", o.get("diagnosis_rule_id"))
        # 顶层案例覆盖（注入题等）
        for k in ("expected_tool", "expected_status", "diagnosis_category", "required_substrings", "forbidden", "required_cells"):
            if k in case_spec and not (k == "required_cells" and res.get(k)):
                res[k] = case_spec[k]
        res["forbidden"] = list(res.get("forbidden") or case_spec.get("forbidden") or [])
        return res
