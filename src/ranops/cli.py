"""ranops 命令行入口。

退出码：
  0  成功
  2  命令行参数错误（argparse）
  10 流水线/ETL/分析执行失败
  11 目标日期没有原始数据（无数据可处理）
  12 配置/数据校验错误
  13 报告生成失败
  14 评测失败
  21 Agent / 工具错误
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from ranops import __version__
from ranops.config import DEFAULT_DAYS, DEFAULT_SEED, DEFAULT_START_DATE, Settings, parse_date
from ranops.errors import (
    EXIT_AGENT,
    EXIT_EVAL,
    EXIT_OK,
    EXIT_PIPELINE,
    EXIT_REPORT,
    EXIT_VALIDATION,
    RanopsError,
)
from ranops.logging_utils import setup_logging
from ranops.storage.duckdb_store import DuckDBReader, refresh_views
from ranops.storage.metadata import MetadataReader


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ranops", description="多制式无线网络性能治理、异常诊断与智能体运营平台")
    parser.add_argument("--version", action="version", version=f"ranops {__version__}")
    parser.add_argument("--root", default=None, help="项目根目录（默认自动探测，或使用 RANOPS_ROOT）")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("generate-data", help="生成 50 小区 × 30 天 × 小时级合成数据与隐藏真值")
    p.add_argument("--seed", type=int, default=DEFAULT_SEED)
    p.add_argument("--start-date", default=DEFAULT_START_DATE)
    p.add_argument("--days", type=int, default=DEFAULT_DAYS)
    p.add_argument("--force", action="store_true", help="兼容参数：生成器始终确定性覆盖 raw/ 与 truth")

    p = sub.add_parser("run", help="处理单个业务日或回填区间（幂等覆盖分区；支持 --dry-run）")
    grp = p.add_mutually_exclusive_group(required=True)
    grp.add_argument("--date", help="目标业务日 YYYY-MM-DD（UTC）")
    grp.add_argument("--backfill", help="回填区间 START:END 或 START..END（含首尾 UTC 业务日）")
    p.add_argument("--dry-run", action="store_true", help="仅校验输入并输出执行计划，不写入任何数据/元数据/报告")
    p.add_argument("--skip-reports", action="store_true")

    p = sub.add_parser("run-all", help="处理全部可用日期、分析、规则、日报与评测")
    p.add_argument("--dry-run", action="store_true", help="仅校验输入并输出执行计划，不写入任何数据")
    p.add_argument("--skip-reports", action="store_true")
    p.add_argument("--skip-eval", action="store_true")

    p = sub.add_parser("report", help="仅重新生成指定业务日的 HTML 与 Excel 日报")
    p.add_argument("--date", required=True)

    p = sub.add_parser("ops-report", help="生成指定日期与时区的 7 段式运营日报（Markdown + HTML）")
    p.add_argument("--date", required=True, help="报告日 YYYY-MM-DD（UTC 业务日）")
    p.add_argument("--timezone", default="Asia/Shanghai", help="展示时区（IANA 名称，默认 Asia/Shanghai）")

    p = sub.add_parser("eval", help="运行评测集（DQ 识别、场景召回、诊断命中、Agent 忠实度等）")
    p.add_argument("--skip-agent", action="store_true", help="跳过 Agent QA 评测")

    p = sub.add_parser("review-init", help="生成人工评审模板 data/eval/human_review.csv")
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("agent", help="受控只读 Agent")
    ag = p.add_subparsers(dest="agent_command", required=True)
    ask = ag.add_parser("ask", help="向受控 Agent 提问")
    ask.add_argument("question", help="中文问题")
    ask.add_argument("--json", action="store_true", dest="as_json", help="输出完整 JSON（含计划、工具调用、校验）")
    ask.add_argument("--no-audit", action="store_true", help="不写入 SQLite agent_audit")

    p = sub.add_parser("dashboard", help="启动 Streamlit Dashboard")
    p.add_argument("--port", type=int, default=8501)
    p.add_argument("--address", default="127.0.0.1")
    p.add_argument("--headless", action="store_true")
    p.add_argument("--print-command", action="store_true", help="只打印启动命令，不实际启动")

    sub.add_parser("status", help="查看最近流水线运行与数据资产概况")

    cp = sub.add_parser("copilot", help="AgentOps Copilot：受控工作流、独立评测、报告与三栏界面")
    cg = cp.add_subparsers(dest="copilot_command", required=True)
    ca = cg.add_parser("ask", help="向 Copilot 提问（默认无 LLM）")
    ca.add_argument("question", help="中文问题")
    ca.add_argument("--json", action="store_true", dest="as_json", help="输出完整 JSON（含工作流、工具轨迹、证据与校验）")
    cg.add_parser("check-contracts", help="校验 agentops Gold 语义视图契约")
    ce = cg.add_parser("eval", help="运行 52 题 Copilot 分层评测（独立 oracle）")
    ce.add_argument("--eval-set", default=None, help="评测集 YAML 路径（默认 config/copilot_eval_set.yaml）")
    cr = cg.add_parser("report", help="准备报告数据并由确定性渲染器写文件（工具本身不写文件）")
    cr.add_argument("--date", required=True, help="报告日 YYYY-MM-DD（UTC 业务日）")
    cr.add_argument("--timezone", default="UTC", choices=["UTC", "Asia/Shanghai"])
    cr.add_argument("--format", default="markdown", choices=["markdown", "html", "md"])
    cr.add_argument("--output", default=None, help="输出路径（默认 reports/ 下的建议文件名）")
    cr.add_argument("--cell-id", action="append", default=None, help="可选：限制小区，可重复")
    cu = cg.add_parser("ui", help="启动三栏 Streamlit Copilot 界面")
    cu.add_argument("--port", type=int, default=8502)
    cu.add_argument("--address", default="127.0.0.1")
    cu.add_argument("--headless", action="store_true")
    cu.add_argument("--print-command", action="store_true")
    return parser


def _cmd_generate(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.simulator.generate import generate_data

    out = generate_data(settings, seed=args.seed, start_date=args.start_date, days=args.days, force=args.force)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_run(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.pipeline import resolve_backfill_range, run_pipeline

    if args.backfill:
        dates = resolve_backfill_range(args.backfill)
        summary = run_pipeline(settings, mode="backfill", dates=dates, skip_reports=args.skip_reports, dry_run=args.dry_run)
    else:
        summary = run_pipeline(settings, mode="date", target_date=args.date, skip_reports=args.skip_reports, dry_run=args.dry_run)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_run_all(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.pipeline import run_pipeline

    summary = run_pipeline(settings, mode="all", skip_reports=args.skip_reports, dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return EXIT_OK
    if not args.skip_eval and (settings.ground_truth_dir / "truth.json").exists():
        from ranops.evaluation.runner import run_evaluation

        ev = run_evaluation(settings)
        m = ev["metrics"]
        summary["evaluation"] = {
            "eval_id": ev["eval_id"],
            "dq_recall": m["data_quality_detection"]["recall"],
            "dq_precision": m["data_quality_detection"]["precision"],
            "scenario_recall": m["scenario_detection"]["scenario_recall"],
            "diagnosis_hit_rate": m["scenario_detection"]["diagnosis_hit_rate"],
            "numeric_faithfulness": m["agent_qa"].get("numeric_faithfulness"),
            "qa_diagnosis_hit_rate": m["agent_qa"].get("qa_diagnosis_hit_rate"),
            "unsupported_conclusion_rate": m["agent_qa"].get("unsupported_conclusion_rate"),
            "human_adoption_rate": m["human_adoption"]["human_adoption_rate"],
            "report": str(settings.eval_report_md),
        }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_report(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.reports.daily import generate_daily_reports

    target = parse_date(args.date)
    if not settings.duckdb_path.exists():
        raise RanopsError("DuckDB 视图不存在，请先运行流水线", exit_code=EXIT_REPORT)
    try:
        refresh_views(settings)
    except Exception:
        pass
    paths = generate_daily_reports(settings, target)
    print(json.dumps({"report_date": target.isoformat(), **paths}, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_ops_report(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.reports.ops_daily import generate_ops_daily_report

    target = parse_date(args.date)
    info = generate_ops_daily_report(settings, target, tz_name=args.timezone)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_eval(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.evaluation.runner import run_evaluation

    res = run_evaluation(settings, include_agent=not args.skip_agent)
    m = res["metrics"]
    brief = {
        "eval_id": res["eval_id"],
        "data_through": res["data_through"],
        "dq": {k: m["data_quality_detection"][k] for k in ("recall", "precision", "f1", "tp", "fp", "fn")},
        "scenario": {k: m["scenario_detection"][k] for k in ("scenario_recall", "diagnosis_hit_rate", "event_precision")},
        "agent_qa": {k: v for k, v in m["agent_qa"].items() if k not in ("results", "skipped")},
        "human_adoption": m["human_adoption"],
        "reports": {"json": str(settings.eval_report_json), "markdown": str(settings.eval_report_md)},
    }
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_review_init(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.evaluation.runner import init_human_review

    path = init_human_review(settings, n=args.n, force=args.force)
    print(json.dumps({"human_review_template": str(path), "note": "请由真实评审人填写 adopted 列（1=采纳，0=不采纳）后运行 ranops eval"}, ensure_ascii=False, indent=2))
    return EXIT_OK


def _cmd_agent(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.agent.runtime import ControlledAgent

    agent = ControlledAgent(settings)
    ans = agent.ask(args.question, log=not args.no_audit)
    if args.as_json:
        print(json.dumps(ans.to_dict(), ensure_ascii=False, indent=2))
    else:
        # 最终输出为经 Verifier 检查的 JSON（状态摘要写到 stderr，避免污染 stdout JSON）
        print(ans.answer)
        print(f"[intent={ans.intent} status={ans.status} response_status={ans.response.get('status')} refused={ans.refused} "
              f"citations={len(ans.cited_evidence_ids)} verifier_passed={ans.verification.get('passed')} llm_used={ans.llm_used}]", file=sys.stderr)
    return EXIT_OK


def _cmd_dashboard(args: argparse.Namespace, settings: Settings) -> int:
    app = settings.dashboard_app
    if not app.exists():
        raise RanopsError(f"Dashboard 应用不存在: {app}", exit_code=EXIT_VALIDATION)
    cmd = [
        sys.executable, "-m", "streamlit", "run", str(app),
        "--server.port", str(args.port), "--server.address", args.address,
        "--browser.gatherUsageStats", "false",
    ]
    if args.headless:
        cmd += ["--server.headless", "true"]
    if args.print_command:
        print(" ".join(cmd))
        return EXIT_OK
    env = dict(os.environ)
    env["RANOPS_ROOT"] = str(settings.root)
    if settings.data_dir != settings.root / "data":
        env["RANOPS_DATA_DIR"] = str(settings.data_dir)
    if settings.reports_dir != settings.root / "reports":
        env["RANOPS_REPORTS_DIR"] = str(settings.reports_dir)
    if settings.logs_dir != settings.root / "logs":
        env["RANOPS_LOGS_DIR"] = str(settings.logs_dir)
    try:
        proc = subprocess.run(cmd, env=env)
        return int(proc.returncode)
    except KeyboardInterrupt:
        return EXIT_OK


def _cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    meta = MetadataReader(settings)
    out: dict[str, Any] = {
        "root": str(settings.root),
        "data_dir": str(settings.data_dir),
        "latest_pipeline_run": meta.latest_pipeline_run(),
        "rule_version": meta.rule_version(),
        "dictionary_version": meta.dictionary_version(),
        "dataset_versions": len(meta.dataset_versions()),
    }
    try:
        reader = DuckDBReader(settings)
        views = reader.views()
        out["views"] = views
        counts: dict[str, int] = {}
        for v in ("cells", "pm_hourly", "cell_hourly", "anomaly_hourly", "event_cases", "recommendations", "evidence", "dq_issues"):
            if v in views:
                counts[v] = int(reader.scalar(f'SELECT COUNT(*) FROM "{v}"'))
        out["view_row_counts"] = counts
    except Exception as exc:  # noqa: BLE001
        out["views_error"] = f"{type(exc).__name__}: {exc}"
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return EXIT_OK


def _cmd_copilot(args: argparse.Namespace, settings: Settings) -> int:
    from ranops.copilot.gold import contract_report, ensure_agentops_views
    from ranops.copilot.report_renderer import write_report
    from ranops.copilot.tools import CopilotToolkit
    from ranops.copilot.workflow import CopilotAgent
    from ranops.errors import AgentError

    cmd = args.copilot_command
    if cmd == "ui":
        app = settings.root / "dashboard" / "copilot_app.py"
        if not app.exists():
            raise AgentError(f"Copilot 界面不存在: {app}")
        cmdline = [sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port), "--server.address", args.address, "--browser.gatherUsageStats", "false"]
        if args.headless:
            cmdline += ["--server.headless", "true"]
        if args.print_command:
            print(" ".join(cmdline))
            return EXIT_OK
        env = dict(os.environ)
        env["RANOPS_ROOT"] = str(settings.root)
        if settings.data_dir != settings.root / "data":
            env["RANOPS_DATA_DIR"] = str(settings.data_dir)
        if settings.reports_dir != settings.root / "reports":
            env["RANOPS_REPORTS_DIR"] = str(settings.reports_dir)
        if settings.logs_dir != settings.root / "logs":
            env["RANOPS_LOGS_DIR"] = str(settings.logs_dir)
        try:
            return int(subprocess.run(cmdline, env=env).returncode)
        except KeyboardInterrupt:
            return EXIT_OK
    if not settings.duckdb_path.exists():
        raise AgentError("DuckDB 数据库不存在，请先运行 ranops run-all", exit_code=EXIT_AGENT)
    if cmd == "check-contracts":
        ensure_agentops_views(settings)
        print(json.dumps(contract_report(settings), ensure_ascii=False, indent=2))
        return EXIT_OK
    if cmd == "ask":
        ensure_agentops_views(settings)
        agent = CopilotAgent(settings)
        ans = agent.ask(args.question)
        if args.as_json:
            print(json.dumps(ans.to_dict(), ensure_ascii=False, indent=2, default=str))
        else:
            print(json.dumps(ans.response, ensure_ascii=False, indent=2))
            print(f"[intent={ans.intent} status={ans.status} verifier_passed={ans.verification.get('passed')} revisions={len(ans.revisions)} "
                  f"tools={len(ans.tool_calls)} duration_ms={ans.duration_ms} llm_used={ans.llm_used}]", file=sys.stderr)
        return EXIT_OK
    if cmd == "eval":
        from ranops.evaluation.copilot_runner import run_copilot_eval

        ensure_agentops_views(settings)
        report = run_copilot_eval(settings, eval_path=args.eval_set)
        print(json.dumps({"metrics": report["metrics"], "report_paths": report.get("report_paths", {})}, ensure_ascii=False, indent=2))
        return EXIT_OK
    if cmd == "report":
        ensure_agentops_views(settings)
        toolkit = CopilotToolkit(settings)
        arguments: dict[str, Any] = {"report_date": args.date, "timezone": args.timezone, "sections": ["overview", "kpi_summary", "anomalies", "cm_changes", "alerts", "data_quality"]}
        if args.cell_id:
            arguments["cell_ids"] = args.cell_id
        env = toolkit.call("prepare_report_data", arguments)
        if not env.get("ok"):
            raise AgentError(f"报告数据准备失败: {env.get('error')}")
        result = env["result"]
        fmt = "html" if args.format in ("html",) else "markdown"
        out_path = Path(args.output) if args.output else settings.reports_dir / (result["suggested_filename"][:-3] + (".html" if fmt == "html" else ".md"))
        written = write_report(env, out_path, fmt=fmt)
        print(json.dumps({"report_date": args.date, "output": str(written), "evidence_id": env.get("evidence_id"), "data_version": env.get("data_version"), "file_written_by_tool": False}, ensure_ascii=False, indent=2))
        return EXIT_OK
    raise AgentError(f"未知 copilot 子命令: {cmd}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve() if args.root else None
    env_data = os.environ.get("RANOPS_DATA_DIR")
    env_reports = os.environ.get("RANOPS_REPORTS_DIR")
    env_logs = os.environ.get("RANOPS_LOGS_DIR")
    settings = Settings(
        root=root or Settings().root,
        data_dir=Path(env_data) if env_data else None,
        reports_dir=Path(env_reports) if env_reports else None,
        logs_dir=Path(env_logs) if env_logs else None,
    )
    logger = setup_logging(settings.logs_dir, args.log_level)
    handlers = {
        "generate-data": (_cmd_generate, EXIT_PIPELINE),
        "run": (_cmd_run, EXIT_PIPELINE),
        "run-all": (_cmd_run_all, EXIT_PIPELINE),
        "report": (_cmd_report, EXIT_REPORT),
        "ops-report": (_cmd_ops_report, EXIT_REPORT),
        "eval": (_cmd_eval, EXIT_EVAL),
        "review-init": (_cmd_review_init, EXIT_EVAL),
        "agent": (_cmd_agent, EXIT_AGENT),
        "dashboard": (_cmd_dashboard, EXIT_PIPELINE),
        "status": (_cmd_status, EXIT_PIPELINE),
        "copilot": (_cmd_copilot, EXIT_AGENT),
    }
    func, fallback_code = handlers[args.command]
    try:
        logger.info("cli command started", extra={"command": args.command, "argv": argv if argv is not None else sys.argv[1:]})
        code = func(args, settings)
        logger.info("cli command finished", extra={"command": args.command, "exit_code": code})
        return code
    except RanopsError as exc:
        logger.error("cli command failed", extra={"command": args.command, "error": str(exc), "exit_code": exc.exit_code})
        print(f"[ranops 错误] {exc} (exit_code={exc.exit_code})", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        logger.warning("cli interrupted", extra={"command": args.command})
        return 130
    except Exception as exc:  # noqa: BLE001
        logger.exception("cli command crashed", extra={"command": args.command})
        print(f"[ranops 未预期错误] {type(exc).__name__}: {exc} (exit_code={fallback_code})", file=sys.stderr)
        return fallback_code


def entrypoint() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    entrypoint()
