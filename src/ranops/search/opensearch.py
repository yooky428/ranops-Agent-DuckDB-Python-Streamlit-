"""可选 OpenSearch 证据检索适配器。

默认关闭：未设置 RANOPS_OPENSEARCH_URL 时 enabled=False，核心功能完全使用本地 DuckDB 只读检索。
外部检索失败时 Toolkit 会回退本地检索，不依赖外部服务。
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any


class OpenSearchAdapter:
    def __init__(self, url: str | None = None, index: str | None = None, timeout: float = 2.0) -> None:
        self.url = (url if url is not None else os.environ.get("RANOPS_OPENSEARCH_URL", "")).rstrip("/")
        self.index = index or os.environ.get("RANOPS_OPENSEARCH_INDEX", "ranops-evidence")
        self.timeout = float(timeout)
        self.api_key = os.environ.get("RANOPS_OPENSEARCH_API_KEY", "")

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def search(self, *, query: str, cell_id: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        if not self.enabled:
            raise RuntimeError("OpenSearch 适配器未启用")
        body: dict[str, Any] = {"size": int(limit), "query": {"bool": {"must": [], "filter": []}}}
        if query:
            body["query"]["bool"]["must"].append(
                {"multi_match": {"query": query, "fields": ["summary", "details_json"]}}
            )
        else:
            body["query"]["bool"]["must"].append({"match_all": {}})
        if cell_id:
            body["query"]["bool"]["filter"].append({"term": {"cell_id.keyword": cell_id}})
        req = urllib.request.Request(
            f"{self.url}/{self.index}/_search",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", **({"Authorization": f"ApiKey {self.api_key}"} if self.api_key else {})},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - 可选适配器，地址来自运维配置
            payload = json.loads(resp.read().decode("utf-8"))
        hits = payload.get("hits", {}).get("hits", [])
        out: list[dict[str, Any]] = []
        for h in hits:
            src = dict(h.get("_source", {}))
            if "details" not in src and "details_json" in src:
                try:
                    src["details"] = json.loads(src["details_json"])
                except Exception:
                    src["details"] = {}
            out.append(src)
        return out

    def bulk_index(self, records: list[dict[str, Any]]) -> bool:
        """可选索引写入（非核心路径），失败返回 False。"""
        if not self.enabled or not records:
            return False
        lines: list[str] = []
        for rec in records:
            lines.append(json.dumps({"index": {"_index": self.index, "_id": rec.get("evidence_id")}}, ensure_ascii=False))
            lines.append(json.dumps(rec, ensure_ascii=False, default=str))
        req = urllib.request.Request(
            f"{self.url}/_bulk",
            data=("\n".join(lines) + "\n").encode("utf-8"),
            headers={"Content-Type": "application/x-ndjson", **({"Authorization": f"ApiKey {self.api_key}"} if self.api_key else {})},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                return 200 <= resp.status < 300
        except Exception:
            return False
