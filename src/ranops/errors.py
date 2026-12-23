"""统一异常类型与 CLI 退出码。"""

from __future__ import annotations

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_PIPELINE = 10
EXIT_NO_DATA = 11
EXIT_VALIDATION = 12
EXIT_REPORT = 13
EXIT_EVAL = 14
EXIT_AGENT = 21


class RanopsError(Exception):
    """平台业务异常基类。"""

    exit_code: int = EXIT_PIPELINE

    def __init__(self, message: str, *, exit_code: int | None = None) -> None:
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class ConfigError(RanopsError):
    exit_code = EXIT_VALIDATION


class NoDataError(RanopsError):
    exit_code = EXIT_NO_DATA


class PipelineError(RanopsError):
    exit_code = EXIT_PIPELINE


class ReportError(RanopsError):
    exit_code = EXIT_REPORT


class EvaluationError(RanopsError):
    exit_code = EXIT_EVAL


class AgentError(RanopsError):
    exit_code = EXIT_AGENT


class ToolError(AgentError):
    """工具参数非法或工具执行失败。"""


class ToolNotFoundError(ToolError):
    """请求了未注册的工具。"""
