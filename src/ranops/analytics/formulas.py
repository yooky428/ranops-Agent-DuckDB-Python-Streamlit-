"""KPI 比率公式、单位换算与稳健统计基础函数。"""

from __future__ import annotations

import math
from typing import Mapping

import numpy as np


def convert_to_kbps(value: float | None, unit: str, unit_factors: Mapping[str, float]) -> float | None:
    """将吞吐量原始值统一换算为 Kbps。unit_factors 来自数据字典。"""
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"吞吐量不是数值: {value!r}") from exc
    if math.isnan(numeric):
        return None
    if unit not in unit_factors:
        raise ValueError(f"未知吞吐量单位: {unit!r}")
    return numeric * float(unit_factors[unit])


def safe_ratio(numerator: float, denominator: float, *, bounded: bool = False, name: str = "ratio") -> float:
    """安全比率：分母 <= 0 返回 NaN；bounded=True 时要求计数非负且比率落在 [0, 1]。"""
    num = float(numerator)
    den = float(denominator)
    if bounded and num < 0:
        raise ValueError(f"{name}: 分子不能为负，实际 {num}")
    if den <= 0:
        return float("nan")
    value = num / den
    if bounded and value > 1.0 + 1e-12:
        raise ValueError(f"{name}: 比率超过 1，实际 {value}")
    return value


def access_success_rate(success_count: float, attempt_count: float) -> float:
    """接入成功率 = 接入成功次数 / 接入尝试次数。"""
    return safe_ratio(success_count, attempt_count, bounded=True, name="access_success_rate")


def ho_success_rate(success_count: float, attempt_count: float) -> float:
    """切换成功率 = 切换成功次数 / 切换尝试次数。"""
    return safe_ratio(success_count, attempt_count, bounded=True, name="ho_success_rate")


def drop_rate(abnormal_releases: float, normal_releases: float) -> float:
    """掉话率 = 异常释放次数 / (正常释放次数 + 异常释放次数)。"""
    total = float(normal_releases) + float(abnormal_releases)
    return safe_ratio(abnormal_releases, total, bounded=True, name="drop_rate")


def resource_utilization_rate(used_resources: float, available_resources: float) -> float:
    """资源利用率 = 占用资源量 / 可用资源量。"""
    return safe_ratio(used_resources, available_resources, bounded=True, name="resource_utilization_rate")


def relative_deviation(value: float, baseline: float) -> float:
    """相对基线偏离 = (观测值 - 基线) / |基线|；基线为 0 或缺失时返回 NaN。"""
    if value is None or baseline is None:
        return float("nan")
    if math.isnan(float(value)) or math.isnan(float(baseline)) or abs(float(baseline)) < 1e-12:
        return float("nan")
    return (float(value) - float(baseline)) / abs(float(baseline))


def robust_z_score(value: float, median: float, mad: float, fallback_scale: float = 1e-6) -> float:
    """稳健 Z-score = (x - median) / (1.4826 * MAD)。MAD 为 0 时使用尺度下限。"""
    if value is None or median is None or math.isnan(float(value)) or math.isnan(float(median)):
        return float("nan")
    scale = 1.4826 * float(mad) if mad is not None and not math.isnan(float(mad)) and float(mad) > 0 else float(fallback_scale)
    scale = max(scale, float(fallback_scale), 1e-12)
    return (float(value) - float(median)) / scale


def iqr_bounds(q1: float, q3: float, k: float = 1.5) -> tuple[float, float]:
    """IQR 围栏 [Q1 - k*IQR, Q3 + k*IQR]。"""
    iqr = float(q3) - float(q1)
    return float(q1) - k * iqr, float(q3) + k * iqr


def mad(values: np.ndarray) -> float:
    """中位数绝对偏差 median(|x - median(x)|)，忽略 NaN。"""
    arr = np.asarray(values, dtype=float)
    arr = arr[~np.isnan(arr)]
    if arr.size == 0:
        return float("nan")
    med = np.median(arr)
    return float(np.median(np.abs(arr - med)))
