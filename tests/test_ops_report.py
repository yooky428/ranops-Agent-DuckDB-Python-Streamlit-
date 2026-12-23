from __future__ import annotations

from datetime import date

import pytest

from ranops.errors import ReportError
from ranops.reports.ops_daily import generate_ops_daily_report


def test_ops_daily_report_sections_timezone_and_wording(env) -> None:
    info = generate_ops_daily_report(env.settings, date(2026, 12, 17), tz_name="Asia/Shanghai")
    md = open(info["markdown"], encoding="utf-8").read()
    assert "Asia/Shanghai" in md and "2026-12-17T23:59:59Z" in md and "2026-12-18 07:59:59 Asia/Shanghai" in md
    for sec in ("## 1. 运营摘要", "## 2. 数据覆盖率与质量状态", "## 3. 影响最大的异常案例", "## 4. 分制式 KPI 趋势与异常变化",
                "## 5. 当日 CM 关键变更及异常关联", "## 6. 人工待办清单与仍需补充的数据", "## 7. 方法、单位、规则版本和免责声明"):
        assert sec in md, sec
    # 摘要不超过三句（以中文句号计数，排除英文缩写句点）
    import re
    summary = md.split("## 1. 运营摘要", 1)[1].split("## 2.", 1)[0]
    sentences = [s for s in re.split(r"。(?:\s|$)", summary.strip()) if s.strip()]
    assert len(sentences) <= 3
    # 禁用无阈值/对比依据的夸大表达
    for banned in ("恶化严重", "效果显著", "保证提升", "一定提升", "必然改善"):
        assert banned not in md
    # 三个重点案例均按“事实—证据—可能原因—建议—验证”组织，并引用 evidence_id
    for label in ("**事实**", "**证据**", "**可能原因**", "**建议（待人工审核）**", "**验证**"):
        assert md.count(label) >= 3
    for cell in ("NR_007", "GSM_009", "NR_008"):
        assert cell in md
    assert "EV-BB4D9C7DACCE" in md and "不构成因果" in md
    assert "保留为空 3 条" in md and "当日隔离记录 8 条" in md
    # HTML 同步生成
    assert info["html"].endswith(".html") and "<h1>" in open(info["html"], encoding="utf-8").read()


def test_ops_daily_report_respects_other_timezone_and_rejects_invalid(env) -> None:
    info = generate_ops_daily_report(env.settings, "2026-12-17", tz_name="UTC")
    assert info["timezone"] == "UTC" and info["cutoff_local"] == "2026-12-17 23:59:59 UTC"
    assert info["markdown"].endswith("_UTC.md") and "UTC" in open(info["markdown"], encoding="utf-8").read()
    with pytest.raises(ReportError):
        generate_ops_daily_report(env.settings, "2026-12-17", tz_name="Not/AZone")
