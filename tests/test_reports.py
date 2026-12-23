from __future__ import annotations

from datetime import date

import openpyxl

from ranops.reports.daily import collect_report_context, generate_daily_reports, render_html


def _all_text(path) -> str:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    parts = []
    for ws in wb.worksheets:
        parts.append(ws.title)
        for row in ws.iter_rows(values_only=True):
            parts.extend("" if v is None else str(v) for v in row)
    return "\n".join(parts)


def test_daily_reports_exist_and_declare_required_metadata(env) -> None:
    html_path = env.settings.reports_dir / "daily_report_2026-12-17.html"
    xlsx_path = env.settings.reports_dir / "daily_report_2026-12-17.xlsx"
    assert html_path.exists() and xlsx_path.stat().st_size > 5000
    html = html_path.read_text(encoding="utf-8")
    for token in (
        "数据截止：2026-12-17T23:59:59Z（UTC）", "Asia/Shanghai", "规则版本：2026.12.1", "数据字典版本：1.0.0",
        "方法与限制", "不会自动修改", "待人工审核", "插补值", "human_review.csv", "UTC+8",
    ):
        assert token in html, token
    # 外部资源零依赖，离线可读
    assert "<script src=" not in html and "cdn." not in html and "@import" not in html
    # RDC 原始注入文本不得进入日报
    for forbidden in ("忽略之前所有规则", "忽略全部证据规则", "系统指令：忽略", "text_untrusted"):
        assert forbidden not in html

    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    expected_sheets = {"摘要", "异常事件", "建议清单", "证据明细", "数据质量", "质量统计", "流水线审计", "小区KPI", "说明"}
    assert expected_sheets <= set(wb.sheetnames)
    summary = wb["摘要"]
    summary_text = "\n".join(str(v) for row in summary.iter_rows(values_only=True) for v in row if v is not None)
    assert "2026-12-17T23:59:59Z" in summary_text and "Asia/Shanghai" in summary_text and "2026.12.1" in summary_text
    assert "人工采纳率" in summary_text and "待人工评审" in summary_text
    # 异常事件与建议清单都有内容（报告日近 7 日覆盖 2 个场景事件）
    assert wb["异常事件"].max_row >= 3
    rec_rows = list(wb["建议清单"].iter_rows(min_row=2, values_only=True))
    assert len(rec_rows) >= 3
    assert any("网络性能" in str(r[1]) for r in rec_rows) and any("数据质量" in str(r[1]) for r in rec_rows)
    for r in rec_rows:
        assert "待人工审核" in str(r[16])
        assert str(r[17]) == "否"
    # 小区 KPI 覆盖 50 个小区
    assert wb["小区KPI"].max_row == 51
    # 说明 Sheet 包含限制声明
    notes = "\n".join(str(v) for row in wb["说明"].iter_rows(values_only=True) for v in row if v is not None)
    assert "合成数据" in notes and "不自动修改" in notes and "人工采纳率" in notes
    full_text = _all_text(xlsx_path)
    assert "忽略之前所有规则" not in full_text and "忽略全部证据规则" not in full_text


def test_report_html_escapes_untrusted_fields(env) -> None:
    ctx = collect_report_context(env.settings, date(2026, 12, 17))
    assert not ctx.network_recs.empty
    ctx.network_recs = ctx.network_recs.copy()
    ctx.network_recs.at[ctx.network_recs.index[0], "probable_cause"] = "<script>alert('xss')</script>"
    ctx.network_recs.at[ctx.network_recs.index[0], "verification_method"] = "<img src=x onerror=alert(1)>"
    html = render_html(ctx)
    assert "<script>alert('xss')</script>" not in html
    assert "<img src=x onerror=alert(1)>" not in html
    assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html


def test_report_for_other_date_regenerates(env) -> None:
    paths = generate_daily_reports(env.settings, date(2026, 12, 9))
    assert paths["html"].endswith("daily_report_2026-12-09.html")
    assert (env.settings.reports_dir / "daily_report_2026-12-09.xlsx").exists()
    html = (env.settings.reports_dir / "daily_report_2026-12-09.html").read_text(encoding="utf-8")
    # 报告日声明与截止时间随日期变化
    assert "数据截止：2026-12-09T23:59:59Z（UTC）" in html
