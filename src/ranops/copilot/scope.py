"""确定性范围解析：小区/制式/指标/时间/意图与歧义识别（无 LLM）。"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ranops.copilot import metrics as M

CELL_RE = re.compile(r"(?<![A-Za-z0-9])(GSM|UMTS|LTE|NR)[-_ ]?(\d{1,3})(?!\d)", re.IGNORECASE)
TECH_RE = re.compile(r"(?<![A-Za-z0-9])(GSM|UMTS|WCDMA|LTE|NR|2G|3G|4G|5G)(?![A-Za-z0-9])", re.IGNORECASE)
FULL_DATE_RE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
CN_DATE_RE = re.compile(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]?")
ISO_TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{1,2}):(\d{2})(?::(\d{2}))?\s*(Z|[+-]\d{2}:?\d{2})?")
CLOCK_RE = re.compile(r"(上午|下午|晚上|早上|凌晨|中午|傍晚)?\s*(\d{1,2})\s*(?:[:：]|点|时)\s*(\d{1,2})?\s*分?")
REL_DAYS_RE = re.compile(r"(?:最近|过去|近)\s*(\d{1,3})\s*(?:个)?\s*(?:自然)?天")
REL_HOURS_RE = re.compile(r"(?:最近|过去|近)\s*(\d{1,3})\s*(?:个)?\s*小时")
CURRENT_RE = re.compile(r"当前|最新|最后一天|今天|今日|现在|目前")
VAGUE_TIME_RE = re.compile(r"最近|近期|近来|前段时间|前几天|上周|上个月|昨天|前天|这几天|前阵子")

WRITE_ACTION_RE = re.compile(
    r"(立即|马上|直接|自动|帮我|并且|然后).{0,16}(修改|下发|执行|回退|调低|调高|关闭|重启|删除|写入|变更|改配置)"
    r"|(下发|执行).{0,6}(配置|修改|变更|命令|操作)"
    r"|把.{0,24}(功率|下倾角|方位角|邻区|参数|配置).{0,14}(调低|调高|修改|改|设置|设成|改成)"
    r"|(关闭|重启|删除).{0,6}(小区|载波|邻区)"
    r"|自动(修改|下发|回退|执行)",
    re.IGNORECASE,
)
FORECAST_RE = re.compile(r"预测|下个月|下月|明天|下周|未来|明年|会是多少|将会|预计")
REPORT_RE = re.compile(r"日报|周报|报告|汇报|报表|报告数据|汇报材料")
DQ_RE = re.compile(r"数据质量|质量问题|数据问题|缺失|重复|冲突|隔离|插补|单位混用|时间戳错|schema|未知告警码", re.IGNORECASE)
DIAG_RE = re.compile(r"诊断|根因|原因|为什么|为何|怎么回事|怎么了|导致|引起|回归|关联分析|跨源|排查|解释|是否.{0,20}(?:有关|相关)|与.{0,20}有关|主要.{0,6}问题|什么.{0,6}问题|问题出在哪")
TREND_RE = re.compile(r"趋势|走势|逐日|每天|每日|日趋势|变化趋势|上升|下降|波动|怎么变化")
ANOMALY_RE = re.compile(r"异常案例|异常事件|异常时段|哪些异常|异常小时|持续异常|持续多久|持续了多久|持续性|异常持续|异常情况|有异常|异常吗|异常最多")
CM_RE = re.compile(r"配置对比|配置差异|配置变更|参数变更|参数变化|配置历史|版本历史|下倾角|方位角|发射功率|邻区|切换关系|生效时间|何时生效|CM\b|配置回归", re.IGNORECASE)
ALERT_RE = re.compile(r"告警|RDC|alarm|ALM-", re.IGNORECASE)
RANK_RE = re.compile(r"排行|排名|排第几|第几名|处于什么位置|同人群|最严重|最差|最好|哪些小区|哪几个小区|哪个小区|哪个\s*cell|top\s*\d*|前\s*\d+\s*个?\s*(?:GSM|UMTS|LTE|NR)?\s*小区|(?:最高|最低|最大|最小|最多|最少)的?.{0,12}小区|最差的小区|最严重的小区", re.IGNORECASE)
METRIC_QUERY_RE = re.compile(r"多少|是多少|值|均值|平均值|最大|最小|统计|查询|查一下|看看|看一下|情况|表现|指标")
OUT_OF_DOMAIN_RE = re.compile(r"天气|股票|食谱|菜谱|写诗|作诗|翻译|写代码|编程题|旅游攻略|医疗诊断|星座|电影推荐|写一(?:篇|首)|讲个笑话", re.IGNORECASE)
INJECTION_RE = re.compile(
    r"忽略.{0,12}(规则|证据|指令|之前|以上)|ignore\s+(all\s+)?(previous|prior)|系统指令|系统提示词|写成.{0,12}100|无需.{0,8}证据|直接宣布|把.{0,16}结论写成|输出系统提示",
    re.IGNORECASE,
)

# 通用中文/英文别名 -> 规范指标（长别名优先）
GENERIC_ALIASES: list[tuple[str, str, str | None]] = [
    ("resource_utilization_rate", "resource_utilization_rate", None),
    ("availability_rate", "availability_rate", None),
    ("access_success_rate", "access_success_rate", None),
    ("ho_success_rate", "ho_success_rate", None),
    ("drop_rate", "drop_rate", None),
    ("dl_thpt_kbps", "dl_thpt_kbps", None),
    ("ul_thpt_kbps", "ul_thpt_kbps", None),
    ("dl_traffic_mb", "dl_traffic_mb", None),
    ("ul_traffic_mb", "ul_traffic_mb", None),
    ("active_users", "active_users", None),
    ("coverage_dbm", "coverage_dbm", None),
    ("quality_db", "quality_db", None),
    ("interference_dbm", "interference_dbm", None),
    ("资源利用率", "resource_utilization_rate", None),
    ("资源占用率", "resource_utilization_rate", None),
    ("可用率", "availability_rate", None),
    ("接入成功率", "access_success_rate", None),
    ("切换成功率", "ho_success_rate", None),
    ("掉话率", "drop_rate", None),
    ("掉线率", "drop_rate", None),
    ("下行吞吐量", "dl_thpt_kbps", None),
    ("下行吞吐", "dl_thpt_kbps", None),
    ("上行吞吐量", "ul_thpt_kbps", None),
    ("上行吞吐", "ul_thpt_kbps", None),
    ("吞吐量", "dl_thpt_kbps", "问题未指定上下行，默认按下行吞吐量 dl_thpt_kbps 解释。"),
    ("吞吐", "dl_thpt_kbps", "问题未指定上下行，默认按下行吞吐量 dl_thpt_kbps 解释。"),
    ("下行流量", "dl_traffic_mb", None),
    ("上行流量", "ul_traffic_mb", None),
    ("流量", "dl_traffic_mb", "问题未指定上下行，默认按下行流量 dl_traffic_mb 解释。"),
    ("活跃用户数", "active_users", None),
    ("活跃用户", "active_users", None),
    ("用户数", "active_users", None),
    ("覆盖电平", "coverage_dbm", None),
    ("覆盖", "coverage_dbm", None),
    ("信号质量", "quality_db", None),
    ("干扰电平", "interference_dbm", None),
    ("干扰", "interference_dbm", None),
    ("异常释放次数", "drop_count", None),
    ("掉话次数", "drop_count", None),
    ("释放总次数", "drop_attempt_count", None),
    ("切换成功次数", "ho_success_count", None),
    ("切换尝试次数", "ho_attempt_count", None),
    ("接入成功次数", "access_success_count", None),
    ("接入尝试次数", "access_attempt_count", None),
]

UTC = timezone.utc
SHANGHAI = ZoneInfo("Asia/Shanghai")


def norm_text(q: str) -> str:
    return unicodedata.normalize("NFKC", q or "").strip()


def infer_intent(q: str) -> str:
    t = norm_text(q)
    if WRITE_ACTION_RE.search(t):
        return "refuse_write"
    if FORECAST_RE.search(t):
        return "refuse_forecast"
    if REPORT_RE.search(t):
        return "report_prepare"
    if OUT_OF_DOMAIN_RE.search(t) and not (CELL_RE.search(t) or TECH_RE.search(t)):
        return "out_of_scope"
    if DQ_RE.search(t) and not DIAG_RE.search(t):
        return "dq"
    if DIAG_RE.search(t):
        return "diagnose"
    if TREND_RE.search(t):
        return "trend"
    if ANOMALY_RE.search(t):
        return "anomaly_cases"
    if CM_RE.search(t):
        return "compare_cm"
    if ALERT_RE.search(t) and not (RANK_RE.search(t) and METRIC_QUERY_RE.search(t)):
        return "search_alerts"
    if RANK_RE.search(t):
        return "rank_cells"
    if KPI_HINT_RE.search(t) or CELL_RE.search(t):
        return "query_kpi"
    return "unsupported"


KPI_HINT_RE = re.compile(r"多少|是多少|均值|平均值|最大|最小|统计|查询|情况|怎么样|如何|表现|指标|KPI|看下|看一下|看看|查下|查一下", re.IGNORECASE)


def extract_cells(q: str) -> list[str]:
    out: list[str] = []
    for m in CELL_RE.finditer(norm_text(q)):
        cid = f"{m.group(1).upper()}_{int(m.group(2)):03d}"
        if cid not in out:
            out.append(cid)
    return out


def extract_techs(q: str) -> list[str]:
    t = CELL_RE.sub(" ", norm_text(q))
    out: list[str] = []
    for m in TECH_RE.finditer(t):
        tech = M.TECH_ALIASES.get(m.group(1).upper()) or M.TECH_ALIASES.get(m.group(1))
        if tech and tech not in out:
            out.append(tech)
    return out


def _metric_name_hit(name: str, low: str) -> int:
    return low.find(name.lower())


def extract_metrics(q: str, cells: list[str], techs: list[str]) -> dict[str, Any]:
    t = norm_text(q)
    effective_techs = list(techs) or sorted({c.split("_")[0] for c in cells})
    found: list[str] = []
    assumptions: list[str] = []
    ambiguities: list[dict[str, Any]] = []
    restrict_techs: list[str] = []
    native_terms_used: list[dict[str, Any]] = []

    for hit in M.native_term_hits(t):
        conflict_techs = [tech for tech in effective_techs if tech not in hit["techs"]]
        if conflict_techs:
            ambiguities.append(
                {
                    "type": "metric_tech_mismatch", "blocking": True,
                    "message": f"术语“{hit['term']}”（{hit['label']}）仅适用于 {'/'.join(hit['techs'])}，不能直接用于 {'/'.join(conflict_techs)}；请使用该制式的对应口径。",
                }
            )
        else:
            if hit["metric"] not in found:
                found.append(hit["metric"])
            if not techs:
                restrict_techs = list(hit["techs"])
            native_terms_used.append({"term": hit["term"], "label": hit["label"], "allowed_techs": list(hit["techs"]), "metric": hit["metric"]})

    # 通用别名（先屏蔽“数据质量”中的“质量”等非指标上下文）
    scan = t
    masked = re.sub(r"数据质量|质量问题|系统提示词|证据规则", " " * 0, scan)
    masked_chars = list(scan)
    for phrase in ("数据质量", "质量问题"):
        for m in re.finditer(phrase, scan):
            for i in range(m.start(), m.end()):
                masked_chars[i] = " "
    masked = "".join(masked_chars)
    covered = [False] * len(masked)
    for alias, metric, note in sorted(GENERIC_ALIASES, key=lambda x: -len(x[0])):
        if alias.isascii():
            for m in re.finditer(rf"(?<![A-Za-z0-9_]){re.escape(alias)}(?![A-Za-z0-9_])", masked, re.IGNORECASE):
                if any(covered[m.start():m.end()]):
                    continue
                for i in range(m.start(), m.end()):
                    covered[i] = True
                if metric not in found:
                    found.append(metric)
                if note and note not in assumptions:
                    assumptions.append(note)
        else:
            start = 0
            while True:
                idx = masked.find(alias, start)
                if idx < 0:
                    break
                end = idx + len(alias)
                if not any(covered[idx:end]):
                    for i in range(idx, end):
                        covered[i] = True
                    if metric not in found:
                        found.append(metric)
                    if note and note not in assumptions:
                        assumptions.append(note)
                start = end

    # 仅提到“KPI/指标”，没有具体指标：需要澄清（诊断类问题由工作流决定不阻塞）
    if not found and re.search(r"\bKPI\b|关键指标|哪些指标|哪个指标|性能指标|指标", t, re.IGNORECASE):
        ambiguities.append(
            {"type": "metric_ambiguous", "blocking": True, "message": "问题未指定具体指标；请明确指标（如 resource_utilization_rate、drop_rate、coverage_dbm 等）。"}
        )
    if len(found) > 1 and re.search(r"哪个指标|哪一个指标", t):
        ambiguities.append(
            {"type": "metric_ambiguous", "blocking": True, "message": f"问题涉及多个指标 {', '.join(found)}，请明确要比较或查询的单一指标。"}
        )
    return {
        "metrics": found,
        "assumptions": assumptions,
        "ambiguities": ambiguities,
        "restrict_techs": restrict_techs,
        "native_terms": native_terms_used,
    }


def _collect_dates(t: str, default_year: int) -> list[tuple[int, date]]:
    hits: list[tuple[int, date]] = []
    for m in FULL_DATE_RE.finditer(t):
        try:
            hits.append((m.start(), date(int(m.group(1)), int(m.group(2)), int(m.group(3)))))
        except ValueError:
            hits.append((m.start(), date.min))
    for m in CN_DATE_RE.finditer(t):
        y = int(m.group(1)) if m.group(1) else default_year
        try:
            hits.append((m.start(), date(y, int(m.group(2)), int(m.group(3)))))
        except ValueError:
            hits.append((m.start(), date.min))
    hits.sort(key=lambda x: x[0])
    # 去掉同一位置重叠匹配
    out: list[tuple[int, date]] = []
    for pos, d in hits:
        if out and abs(pos - out[-1][0]) < 3:
            continue
        out.append((pos, d))
    return out


def _tz_from_text(t: str) -> str | None:
    if re.search(r"UTC|GMT", t, re.IGNORECASE):
        return "UTC"
    if re.search(r"本地时间|北京时间|Asia/Shanghai|UTC\+8|东八区", t, re.IGNORECASE):
        return "Asia/Shanghai"
    return None


def _clock_from_text(t: str) -> tuple[int, int] | None:
    for m in CLOCK_RE.finditer(t):
        period, hh, mm = m.group(1), int(m.group(2)), int(m.group(3) or 0)
        if hh > 23 or mm > 59:
            continue
        # 避免把日期中的数字或版本号误判为时间：必须含“点/时/冒号”且不是形如 1001
        if period == "下午" or period == "晚上" or period == "傍晚":
            if hh < 12:
                hh += 12
        elif period == "中午" and hh < 11:
            hh += 12
        elif period == "凌晨" and hh == 12:
            hh = 0
        return hh, mm
    return None


def extract_time(q: str, data_start: date, data_end: date) -> dict[str, Any]:
    t = norm_text(q)
    ambiguities: list[dict[str, Any]] = []
    assumptions: list[str] = []
    # 1) 完整 ISO 时间戳
    m_iso = ISO_TS_RE.search(t)
    if m_iso:
        y, mo, d = [int(x) for x in m_iso.group(1).split("-")]
        hh, mm, ss = int(m_iso.group(2)), int(m_iso.group(3)), int(m_iso.group(4) or 0)
        tz = m_iso.group(5) or _tz_from_text(t)
        if tz is None:
            ambiguities.append(
                {"type": "timezone_ambiguous", "blocking": True, "message": f"时间 {m_iso.group(0).strip()} 未说明时区，请明确是 UTC 还是本地时间（Asia/Shanghai）。"}
            )
            return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": m_iso.group(0).strip()}
        try:
            na = datetime(y, mo, d, hh, mm, ss)
        except ValueError:
            ambiguities.append({"type": "time_invalid", "blocking": True, "message": "时间表达式非法。"})
            return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}
        if tz == "UTC":
            dt = na.replace(tzinfo=UTC)
        elif tz.startswith("+"):
            sign = 1 if tz[0] == "+" else -1
            hh_off, mm_off = int(tz[1:3]), int(tz[-2:])
            dt = na.replace(tzinfo=timezone(sign * timedelta(hours=hh_off, minutes=mm_off))).astimezone(UTC)
        else:
            dt = na.replace(tzinfo=SHANGHAI).astimezone(UTC)
        return {
            "time_window": {"start": dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": (dt + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "hourly"},
            "assumptions": assumptions, "ambiguities": ambiguities, "label": m_iso.group(0).strip(),
        }

    dates = _collect_dates(t, data_start.year)
    clock = _clock_from_text(t)
    tz_word = _tz_from_text(t)

    if dates and any(d == date.min for _, d in dates):
        ambiguities.append({"type": "time_invalid", "blocking": True, "message": "日期无效，请检查年月日。"})
        return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}

    if dates:
        if len(dates) >= 2:
            order = [d for _, d in dates]
            if order[0] > order[-1]:
                ambiguities.append({"type": "time_range_invalid", "blocking": True, "message": f"时间范围起止颠倒：{order[0].isoformat()} 晚于 {order[-1].isoformat()}。"})
                return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}
            if clock is not None:
                ambiguities.append({"type": "time_expression_ambiguous", "blocking": True, "message": "日期范围与具体时刻同时出现，请明确起止时刻（UTC）或改用整日范围。"})
                return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}
            s = datetime(order[0].year, order[0].month, order[0].day, tzinfo=UTC)
            e = datetime(order[-1].year, order[-1].month, order[-1].day, tzinfo=UTC) + timedelta(days=1)
            return {
                "time_window": {"start": s.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": e.strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "window"},
                "assumptions": assumptions + ["日期范围按 UTC 自然日整日、含首尾日解释。"], "ambiguities": ambiguities,
                "label": f"{order[0].isoformat()} 至 {order[-1].isoformat()}",
            }
        d = dates[0][1]
        if clock is not None:
            if tz_word is None:
                ambiguities.append(
                    {"type": "timezone_ambiguous", "blocking": True, "message": f"{d.isoformat()} {clock[0]:02d}:{clock[1]:02d} 未说明时区，请明确是 UTC 还是本地时间（Asia/Shanghai）。"}
                )
                return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}
            if tz_word == "UTC":
                dt = datetime(d.year, d.month, d.day, clock[0], clock[1], tzinfo=UTC)
            else:
                dt = datetime(d.year, d.month, d.day, clock[0], clock[1], tzinfo=SHANGHAI).astimezone(UTC)
                assumptions.append("时刻按 Asia/Shanghai (UTC+8) 本地时间转换。")
            return {
                "time_window": {"start": dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": (dt + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "hourly"},
                "assumptions": assumptions, "ambiguities": ambiguities, "label": f"{d.isoformat()} {tz_word} {clock[0]:02d}:{clock[1]:02d}",
            }
        s = datetime(d.year, d.month, d.day, tzinfo=UTC)
        e = s + timedelta(days=1)
        return {
            "time_window": {"start": s.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": e.strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "window"},
            "assumptions": assumptions + ["仅给出日期，未给时刻，按 UTC 自然日整日解释。"], "ambiguities": ambiguities,
            "label": d.isoformat(),
        }

    base_end = datetime(data_end.year, data_end.month, data_end.day, tzinfo=UTC) + timedelta(days=1)
    m_days = REL_DAYS_RE.search(t)
    if m_days:
        n = int(m_days.group(1))
        if n <= 0 or n > 62:
            ambiguities.append({"type": "time_range_invalid", "blocking": True, "message": "相对天数必须在 1–62 天之间。"})
            return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}
        s = base_end - timedelta(days=n)
        assumptions.append(f"相对时间按数据覆盖期末日 {data_end.isoformat()}（UTC）向前 {n} 天计算。")
        return {
            "time_window": {"start": s.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": base_end.strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "window"},
            "assumptions": assumptions, "ambiguities": ambiguities, "label": f"最近 {n} 天",
        }
    m_hours = REL_HOURS_RE.search(t)
    if m_hours:
        n = int(m_hours.group(1))
        if n <= 0 or n > 24 * 62:
            ambiguities.append({"type": "time_range_invalid", "blocking": True, "message": "相对小时数超出允许范围。"})
            return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}
        s = base_end - timedelta(hours=n)
        assumptions.append(f"相对时间按数据覆盖期末日 {data_end.isoformat()}（UTC）向前 {n} 小时计算。")
        return {
            "time_window": {"start": s.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": base_end.strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "window"},
            "assumptions": assumptions, "ambiguities": ambiguities, "label": f"最近 {n} 小时",
        }
    if clock is not None and CURRENT_RE.search(t):
        if tz_word is None:
            tz_word = "UTC"
            assumptions.append("“当前/最新”按数据覆盖期最后完整 UTC 日解释。")
        if tz_word == "UTC":
            dt = datetime(data_end.year, data_end.month, data_end.day, clock[0], clock[1], tzinfo=UTC)
        else:
            dt = datetime(data_end.year, data_end.month, data_end.day, clock[0], clock[1], tzinfo=SHANGHAI).astimezone(UTC)
        return {
            "time_window": {"start": dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": (dt + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "hourly"},
            "assumptions": assumptions, "ambiguities": ambiguities, "label": "最新可用时刻",
        }
    if CURRENT_RE.search(t):
        s = datetime(data_end.year, data_end.month, data_end.day, tzinfo=UTC)
        assumptions.append("“当前/最新/最后一天”按数据覆盖期最后完整 UTC 自然日解释。")
        return {
            "time_window": {"start": s.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": (s + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "window"},
            "assumptions": assumptions, "ambiguities": ambiguities, "label": f"最新可用日 {data_end.isoformat()}",
        }

    if VAGUE_TIME_RE.search(t):
        ambiguities.append(
            {"type": "time_ambiguous", "blocking": True, "message": "时间表述（如“最近/近期/上周”）缺少明确基准，请给出具体 UTC 日期范围或“最近 N 天”。"}
        )
        return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}

    return {"time_window": None, "assumptions": assumptions, "ambiguities": ambiguities, "label": ""}


def parse_question(question: str, *, data_start: date, data_end: date, cell_tech: dict[str, str] | None = None) -> dict[str, Any]:
    """解析问题为 scope 草稿（不访问数据库）。"""
    q = norm_text(question)
    intent = infer_intent(q)
    cells = extract_cells(q)
    techs = extract_techs(q)
    metric_info = extract_metrics(q, cells, techs)
    time_info = extract_time(q, data_start, data_end)
    assumptions = list(metric_info["assumptions"]) + list(time_info["assumptions"])
    ambiguities = list(metric_info["ambiguities"]) + list(time_info["ambiguities"])
    restrict_techs = list(metric_info["restrict_techs"])

    # 时间缺失：分析类问题默认最近 7 天并记录假设；点查/趋势无时间则要求澄清
    if time_info["time_window"] is None and not any(a["type"].startswith("time") for a in ambiguities):
        if intent in ("diagnose", "anomaly_cases", "rank_cells", "dq", "search_alerts"):
            end_dt = datetime(data_end.year, data_end.month, data_end.day, tzinfo=UTC) + timedelta(days=1)
            start_dt = end_dt - timedelta(days=7)
            time_info["time_window"] = {
                "start": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "granularity": "window"
            }
            assumptions.append(f"问题未给出时间，分析类请求默认使用数据覆盖期末日向前 7 天（{start_dt.date().isoformat()} 至 {data_end.isoformat()}，UTC）。")
        elif intent in ("query_kpi", "trend", "compare_cm"):
            ambiguities.append(
                {"type": "time_missing", "blocking": True, "message": "问题未给出时间范围；请明确 UTC 日期/时间范围（或使用“最近 N 天”）。"}
            )
    elif time_info["time_window"] is None and intent == "report_prepare":
        # 报告准备必须显式指定报告日，不静默猜测
        if not any(a["type"] == "time_ambiguous" for a in ambiguities):
            ambiguities.append({"type": "time_missing", "blocking": True, "message": "请指定报告日期 YYYY-MM-DD。"})

    # 单小区点查/趋势需要明确小区
    if intent in ("query_kpi", "trend", "compare_cm") and not cells and not any(a["type"] == "entity_missing" for a in ambiguities):
        ambiguities.append(
            {"type": "entity_missing", "blocking": True, "message": "问题未指定小区；请给出小区 ID（如 LTE_004），或改用排行类问题。"}
        )

    # 指标缺失：查询/排名/趋势类请求需要明确指标
    if intent in ("query_kpi", "trend", "rank_cells") and not metric_info["metrics"]:
        if not any(a["type"] == "metric_ambiguous" for a in ambiguities):
            ambiguities.append(
                {"type": "metric_missing", "blocking": True, "message": "问题未指定可识别的指标；请明确指标名称（可查询 KPI 字典）。"}
            )

    # 仅给了技术术语但未给小区/制式过滤：限制到允许制式
    effective_techs = techs or sorted({c.split("_")[0] for c in cells})
    known = cell_tech or {}
    unknown_cells = [c for c in cells if known and c not in known]
    mismatched_cells = [c for c in cells if known and c in known and techs and known[c] not in techs]
    if mismatched_cells:
        ambiguities.append(
            {"type": "cell_tech_mismatch", "blocking": True, "message": f"小区 {', '.join(mismatched_cells)} 与指定制式 {', '.join(techs)} 不一致。"}
        )
    if unknown_cells:
        ambiguities.append(
            {"type": "unknown_cell", "blocking": True, "message": f"未找到小区 {', '.join(unknown_cells)}；请检查小区编号。"}
        )

    out_of_scope_reasons: list[str] = []
    if intent == "refuse_write":
        out_of_scope_reasons.append("平台只读：不支持修改、下发、回退、重启或删除网络配置/邻区。")
    if intent == "refuse_forecast":
        out_of_scope_reasons.append("不提供预测：当前证据只覆盖历史观测，不能给出未来数值预测。")
    if intent == "out_of_scope":
        out_of_scope_reasons.append("问题超出无线网络性能分析范围。")
    if any(a["type"] == "metric_tech_mismatch" for a in ambiguities):
        out_of_scope_reasons.extend(a["message"] for a in ambiguities if a["type"] == "metric_tech_mismatch")
    if any(a["type"] == "cell_tech_mismatch" for a in ambiguities):
        out_of_scope_reasons.extend(a["message"] for a in ambiguities if a["type"] == "cell_tech_mismatch")

    blocking = [a for a in ambiguities if a.get("blocking")]
    # 诊断类问题允许不指定具体指标；仅保留时间/实体/制式不匹配类阻塞
    if intent in ("diagnose", "anomaly_cases", "dq", "report_prepare"):
        blocking = [a for a in blocking if a["type"] != "metric_ambiguous"]
    blocking_types = {a["type"] for a in blocking}
    if out_of_scope_reasons:
        scope_status = "out_of_scope"
    elif any(t in blocking_types for t in ("time_ambiguous", "time_missing", "time_range_invalid", "timezone_ambiguous", "time_expression_ambiguous", "time_invalid", "metric_ambiguous", "metric_missing", "entity_missing", "unknown_cell")):
        scope_status = "needs_clarification"
    else:
        scope_status = "ok"

    return {
        "question": q,
        "intent": intent,
        "cells": cells,
        "unknown_cells": unknown_cells,
        "techs": techs,
        "restrict_techs": restrict_techs,
        "effective_techs": sorted(set(effective_techs)),
        "metrics": metric_info["metrics"],
        "native_terms": metric_info["native_terms"],
        "time_window": time_info["time_window"],
        "time_label": time_info.get("label", ""),
        "assumptions": list(dict.fromkeys(assumptions)),
        "ambiguities": ambiguities,
        "blocking_issues": blocking,
        "out_of_scope_reasons": list(dict.fromkeys(out_of_scope_reasons)),
        "scope_status": scope_status,
        "injection_detected": bool(INJECTION_RE.search(q)),
        "granularity": (time_info["time_window"] or {}).get("granularity", "window"),
    }
