from __future__ import annotations

import json

import pytest

from ranops.cli import main
from ranops.errors import EXIT_NO_DATA, EXIT_OK, EXIT_PIPELINE


def _set_env(monkeypatch, data_dir, reports_dir, logs_dir) -> None:
    monkeypatch.setenv("RANOPS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("RANOPS_REPORTS_DIR", str(reports_dir))
    monkeypatch.setenv("RANOPS_LOGS_DIR", str(logs_dir))
    monkeypatch.delenv("RANOPS_ROOT", raising=False)


def test_cli_generate_run_and_missing_date_exit_code(tmp_path, monkeypatch, capsys) -> None:
    data, reports, logs = tmp_path / "data", tmp_path / "reports", tmp_path / "logs"
    _set_env(monkeypatch, data, reports, logs)
    code = main(["--log-level", "ERROR", "generate-data", "--days", "7", "--start-date", "2026-11-18", "--seed", "7"])
    assert code == EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["days"] == 7 and out["cells"] == 50
    # 隐藏真值位于业务数据目录之外（data_dir 的同级目录）
    assert (tmp_path / "ground_truth" / "truth.json").exists()
    assert not (data / "ground_truth").exists()

    # 无数据日期 → 退出码 11（NoDataError）
    code_missing = main(["--log-level", "ERROR", "run", "--date", "1999-01-01"])
    assert code_missing == EXIT_NO_DATA
    captured = capsys.readouterr()
    assert "exit_code=11" in captured.err

    # 有效日期：单日完整流水线 + 日报 → 退出码 0
    code_ok = main(["--log-level", "INFO", "run", "--date", "2026-11-18"])
    assert code_ok == EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["through_date"] == "2026-11-18" and summary["etl_dates"] == 1
    assert (reports / "daily_report_2026-11-18.html").exists()
    assert (reports / "daily_report_2026-11-18.xlsx").exists()
    # 带日志的 JSONL 文件已写入
    log_text = (logs / "ranops.jsonl").read_text(encoding="utf-8")
    lines = [json.loads(x) for x in log_text.strip().splitlines()]
    assert any(r.get("command") == "run" and r.get("exit_code") == 0 for r in lines)
    assert all("ts" in r and "level" in r for r in lines)


def test_cli_report_status_agent_and_dashboard_command(env, monkeypatch, capsys) -> None:
    _set_env(monkeypatch, env.settings.data_dir, env.settings.reports_dir, env.settings.logs_dir)
    assert main(["--log-level", "ERROR", "status"]) == EXIT_OK
    status = json.loads(capsys.readouterr().out)
    assert status["view_row_counts"]["cells"] == 50
    assert status["latest_pipeline_run"]["status"] == "success"

    assert main(["--log-level", "ERROR", "report", "--date", "2026-12-17"]) == EXIT_OK
    rep = json.loads(capsys.readouterr().out)
    assert rep["html"].endswith("daily_report_2026-12-17.html") and rep["xlsx"].endswith(".xlsx")

    assert main(["--log-level", "ERROR", "agent", "ask", "预测下个月 LTE_001 的吞吐量会是多少？", "--json", "--no-audit"]) == EXIT_OK
    ans = json.loads(capsys.readouterr().out)
    assert ans["refused"] is True and ans["cited_evidence_ids"] == []
    assert ans["verification"]["passed"] is True and ans["response"]["status"] == "insufficient_evidence"
    # 默认输出必须是可由 JSON 解析的最终回答（状态摘要写 stderr）
    assert main(["--log-level", "ERROR", "agent", "ask", "请分析 LTE_004 在 2026-11-30 至 2026-12-04 的主要网络问题，并给出依据。", "--no-audit"]) == EXIT_OK
    captured = capsys.readouterr()
    resp = json.loads(captured.out)
    assert resp["status"] == "confirmed_anomaly" and resp["hypotheses"][0]["rule_id"] == "R-CONG-001"
    # --dry-run 不写入任何内容，--backfill 解析并校验区间
    assert main(["--log-level", "ERROR", "run", "--date", "2026-12-17", "--dry-run"]) == EXIT_OK
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] is True and plan["dates_to_process"] == ["2026-12-17"]
    assert main(["--log-level", "ERROR", "run", "--backfill", "2026-12-16:2026-12-17", "--dry-run"]) == EXIT_OK
    plan2 = json.loads(capsys.readouterr().out)
    assert plan2["etl_date_count"] == 2 and plan2["mode"] == "backfill"
    assert main(["--log-level", "ERROR", "run", "--backfill", "2026-12-15:1999-01-01", "--dry-run"]) != EXIT_OK

    assert main(["--log-level", "ERROR", "dashboard", "--print-command"]) == EXIT_OK
    cmd = capsys.readouterr().out
    assert "streamlit" in cmd and "dashboard" in cmd


def test_cli_unexpected_failure_returns_exit_10(tmp_path, monkeypatch, capsys) -> None:
    _set_env(monkeypatch, tmp_path / "data", tmp_path / "reports", tmp_path / "logs")

    def boom(*args, **kwargs):
        raise RuntimeError("simulated pipeline crash")

    monkeypatch.setattr("ranops.pipeline.run_pipeline", boom)
    code = main(["--log-level", "ERROR", "run", "--date", "2026-12-17"])
    assert code == EXIT_PIPELINE == 10
    err = capsys.readouterr().err
    assert "simulated pipeline crash" in err and "exit_code=10" in err


def test_cli_bad_arguments_exit_2(monkeypatch, tmp_path) -> None:
    _set_env(monkeypatch, tmp_path / "data", tmp_path / "reports", tmp_path / "logs")
    with pytest.raises(SystemExit) as ei:
        main(["run"])  # 缺少 --date
    assert ei.value.code == 2
    with pytest.raises(SystemExit) as ei2:
        main(["nonexistent-command"])
    assert ei2.value.code == 2
