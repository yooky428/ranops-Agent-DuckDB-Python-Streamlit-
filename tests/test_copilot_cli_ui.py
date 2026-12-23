from __future__ import annotations

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from ranops import cli


def _set_env(monkeypatch, env) -> None:
    monkeypatch.setenv("RANOPS_DATA_DIR", str(env.settings.data_dir))
    monkeypatch.setenv("RANOPS_REPORTS_DIR", str(env.settings.reports_dir))
    monkeypatch.setenv("RANOPS_LOGS_DIR", str(env.settings.logs_dir))
    monkeypatch.setenv("RANOPS_TRUTH_DIR", str(env.settings.truth_dir))


def test_copilot_cli_ask_contracts_and_report(env, monkeypatch, capsys, tmp_path) -> None:
    _set_env(monkeypatch, env)
    assert cli.main(["copilot", "check-contracts"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["schema"] == "agentops"
    assert cli.main(["copilot", "ask", "LTE_011 在 2026-12-05 有什么配置变更？"]) == 0
    captured = capsys.readouterr()
    resp = json.loads(captured.out)
    assert set(resp.keys()) == {"summary", "status", "scope", "facts", "anomalies", "hypotheses", "recommendations", "limitations", "evidence_ids"}
    assert resp["status"] == "answered" and resp["facts"]
    assert "verifier_passed=True" in captured.err
    target = tmp_path / "copilot_daily.md"
    assert cli.main(["copilot", "report", "--date", "2026-12-10", "--output", str(target)]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["file_written_by_tool"] is False and info["evidence_id"].startswith("EVC-")
    text = target.read_text(encoding="utf-8")
    assert "AgentOps 日报数据报告 2026-12-10" in text and info["evidence_id"] in text
    # JSON 完整模式：含工作流与工具轨迹
    assert cli.main(["copilot", "ask", "2026-12-16 有哪些退服告警？", "--json"]) == 0
    full = json.loads(capsys.readouterr().out)
    assert [w["state"] for w in full["workflow"]] == ["scope", "plan", "validate_tool_call", "execute_tools", "build_evidence", "analyze", "verify", "respond"]
    assert full["response"]["status"] == "answered" and full["llm_used"] is False


def test_three_column_copilot_ui_renders_answer_evidence_and_trace(env, monkeypatch) -> None:
    _set_env(monkeypatch, env)
    app = Path(__file__).resolve().parents[1] / "dashboard" / "copilot_app.py"
    src = app.read_text(encoding="utf-8")
    assert "st.columns([1.15, 1.25, 0.95])" in src and "render_answer(ans)" in src and "render_evidence" in src and "render_trace(ans)" in src
    at = AppTest.from_file(str(app), default_timeout=60)
    at.run()
    assert not at.exception
    assert any("三栏工作台" in t.value for t in at.title)
    at.text_area[0].set_value("分析 LTE_011 在 2026-12-05 至 2026-12-08 覆盖下降的原因")
    at.button[0].click().run()
    assert not at.exception
    assert any("R-CFG-001" in (i.value or "") or "候选原因" in (i.value or "") for i in at.info) or len(at.info) >= 1
    # 右栏工作流状态表、证据选择器、证据 JSON 与数据表均存在
    assert any(s.label == "选择 evidence_id" for s in at.selectbox)
    assert len(at.dataframe) >= 3 and len(at.json) >= 5
    html_text = "\n".join(str(x.value) for x in at.markdown)
    assert "事实（带证据引用）" in html_text
    labels = [e.label for e in at.expander]
    assert any("R-CFG-001" in lab and "候选原因" in lab for lab in labels)
    assert any("支持证据" in lab or "反证" in lab for lab in labels) or any("支持证据" in str(x.value) for x in at.markdown)
