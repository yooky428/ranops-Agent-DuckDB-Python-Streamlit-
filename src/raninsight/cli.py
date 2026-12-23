"""命令行入口：generate-data / run / report / dashboard。"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys

from raninsight.config import DEFAULT_DAYS, DEFAULT_SEED, DEFAULT_START_DATE, Settings
from raninsight.logging_utils import setup_logging


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="raninsight", description="多制式无线网络性能数据治理与优化建议平台")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate-data", help="生成合成原始数据（PM / CM / RDC）并注入数据质量问题")
    p_gen.add_argument("--seed", type=int, default=DEFAULT_SEED)
    p_gen.add_argument("--start-date", default=DEFAULT_START_DATE)
    p_gen.add_argument("--days", type=int, default=DEFAULT_DAYS)
    p_gen.add_argument("--log-level", default="INFO")

    p_run = sub.add_parser("run", help="运行完整流水线：数据字典 → ETL → 分析 → 规则 → 日报")
    p_run.add_argument("--report-date", default=None, help="报告日期 YYYY-MM-DD，默认取 manifest.report_date")
    p_run.add_argument("--dry-run", action="store_true", help="只打印执行计划，不写入文件")
    p_run.add_argument("--log-level", default="INFO")

    p_rep = sub.add_parser("report", help="基于已有 processed 数据重新生成 HTML/Excel 日报")
    p_rep.add_argument("--report-date", default=None)
    p_rep.add_argument("--log-level", default="INFO")

    p_dash = sub.add_parser("dashboard", help="启动 Streamlit Dashboard")
    p_dash.add_argument("--port", type=int, default=8501)
    p_dash.add_argument("--headless", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    settings = Settings()

    if args.command == "generate-data":
        log = setup_logging(settings.logs_dir, args.log_level)
        try:
            from raninsight.simulator import generate_data

            summary = generate_data(settings, seed=args.seed, start_date=args.start_date, days=args.days)
            log.info("原始数据生成完成：%s", json.dumps(summary, ensure_ascii=False))
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        except Exception as exc:
            log.exception("生成数据失败：%s", exc)
            print(f"generate-data 失败：{exc}", file=sys.stderr)
            return 1

    if args.command == "run":
        try:
            from raninsight.pipeline import run_pipeline

            summary = run_pipeline(settings, command="run", report_date=args.report_date, dry_run=args.dry_run, log_level=args.log_level)
            print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
            return 0
        except Exception as exc:
            logging.getLogger("raninsight").exception("run 失败：%s", exc)
            print(f"run 失败：{exc}", file=sys.stderr)
            return 1

    if args.command == "report":
        log = setup_logging(settings.logs_dir, args.log_level)
        try:
            from raninsight.reports import generate_reports

            html_path, xlsx_path = generate_reports(settings, args.report_date)
            log.info("日报重新生成：%s, %s", html_path, xlsx_path)
            print(json.dumps({"html": str(html_path), "excel": str(xlsx_path)}, ensure_ascii=False, indent=2))
            return 0
        except Exception as exc:
            log.exception("report 失败：%s", exc)
            print(f"report 失败：{exc}", file=sys.stderr)
            return 1

    if args.command == "dashboard":
        app_path = settings.root / "dashboard" / "app.py"
        cmd = [sys.executable, "-m", "streamlit", "run", str(app_path), "--server.port", str(args.port)]
        if args.headless:
            cmd += ["--server.headless", "true"]
        try:
            return subprocess.call(cmd)
        except Exception as exc:
            print(f"dashboard 启动失败：{exc}", file=sys.stderr)
            return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
