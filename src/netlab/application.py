"""应用层基础：HTTP 请求/响应报文与 DNS 递归解析演示。"""

from __future__ import annotations

from typing import Any


def build_http_request(method: str, path: str, host: str, *, headers: dict[str, str] | None = None, body: str = "") -> str:
    """构造简单 HTTP/1.1 请求文本（CRLF 换行）。"""
    method = method.upper()
    if method not in {"GET", "POST", "PUT", "DELETE", "HEAD"}:
        raise ValueError(f"不支持的 HTTP 方法: {method}")
    if not path.startswith("/"):
        raise ValueError("HTTP 请求路径必须以 / 开头")
    hdrs = {"Host": host, "User-Agent": "NetLab/1.0", "Connection": "close"}
    if body:
        hdrs["Content-Length"] = str(len(body.encode("utf-8")))
    if headers:
        hdrs.update(headers)
    lines = [f"{method} {path} HTTP/1.1"] + [f"{k}: {v}" for k, v in hdrs.items()]
    return "\r\n".join(lines) + "\r\n\r\n" + body


def parse_http_request(text: str) -> dict[str, Any]:
    """解析 HTTP/1.x 请求文本，返回方法、路径、版本、首部与正文。"""
    if "\r\n\r\n" in text:
        head, body = text.split("\r\n\r\n", 1)
    elif "\n\n" in text:
        head, body = text.split("\n\n", 1)
    else:
        head, body = text, ""
    lines = head.replace("\r\n", "\n").split("\n")
    if not lines or not lines[0].strip():
        raise ValueError("HTTP 请求为空")
    parts = lines[0].split()
    if len(parts) != 3 or not parts[2].startswith("HTTP/"):
        raise ValueError(f"非法 HTTP 请求行: {lines[0]!r}")
    method, path, version = parts
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"非法 HTTP 首部行: {line!r}")
        key, value = line.split(":", 1)
        headers[key.strip()] = value.strip()
    return {"method": method, "path": path, "version": version, "headers": headers, "body": body}


def build_http_response(status: int = 200, reason: str = "OK", *, headers: dict[str, str] | None = None, body: str = "") -> str:
    hdrs = {"Content-Type": "text/plain; charset=utf-8", "Content-Length": str(len(body.encode("utf-8"))), "Connection": "close"}
    if headers:
        hdrs.update(headers)
    lines = [f"HTTP/1.1 {status} {reason}"] + [f"{k}: {v}" for k, v in hdrs.items()]
    return "\r\n".join(lines) + "\r\n\r\n" + body


def parse_http_response(text: str) -> dict[str, Any]:
    if "\r\n\r\n" in text:
        head, body = text.split("\r\n\r\n", 1)
    elif "\n\n" in text:
        head, body = text.split("\n\n", 1)
    else:
        head, body = text, ""
    lines = head.replace("\r\n", "\n").split("\n")
    parts = lines[0].split(maxsplit=2) if lines and lines[0].strip() else []
    if len(parts) < 2 or not parts[0].startswith("HTTP/"):
        raise ValueError(f"非法 HTTP 响应行: {lines[0] if lines else ''!r}")
    status = int(parts[1])
    reason = parts[2] if len(parts) > 2 else ""
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip()] = value.strip()
    return {"version": parts[0], "status": status, "reason": reason, "headers": headers, "body": body}


def resolve_dns(name: str, records: dict[str, list[tuple[str, str]]], *, max_depth: int = 8) -> dict[str, Any]:
    """演示 DNS 解析：从 A 记录或 CNAME 链得到 IPv4 地址，检测 CNAME 环与深度上限。

    records 示例：
      {"www.example.com": [("CNAME", "example.com")],
       "example.com": [("A", "93.184.216.34")]}
    """
    steps: list[dict[str, Any]] = []
    current = name.rstrip(".").lower()
    seen: set[str] = set()
    for depth in range(max_depth):
        if current in seen:
            return {"name": name, "resolved": False, "address": None, "steps": steps, "reason": "cname_loop"}
        seen.add(current)
        entries = records.get(current, [])
        a_records = [value for rtype, value in entries if rtype.upper() == "A"]
        cnames = [value for rtype, value in entries if rtype.upper() == "CNAME"]
        if a_records:
            steps.append({"step": depth + 1, "query": current, "type": "A", "answer": a_records[0]})
            return {"name": name, "resolved": True, "address": a_records[0], "steps": steps, "reason": "a_record"}
        if cnames:
            target = cnames[0].rstrip(".").lower()
            steps.append({"step": depth + 1, "query": current, "type": "A", "answer": f"CNAME {target}"})
            current = target
            continue
        steps.append({"step": depth + 1, "query": current, "type": "A", "answer": "NXDOMAIN"})
        return {"name": name, "resolved": False, "address": None, "steps": steps, "reason": "nxdomain"}
    return {"name": name, "resolved": False, "address": None, "steps": steps, "reason": "max_depth_exceeded"}


DEMO_DNS_RECORDS: dict[str, list[tuple[str, str]]] = {
    "www.example.com": [("CNAME", "example.com")],
    "example.com": [("A", "93.184.216.34")],
    "api.example.com": [("CNAME", "edge.example.net")],
    "edge.example.net": [("A", "203.0.113.10")],
    "loop1.example.com": [("CNAME", "loop2.example.com")],
    "loop2.example.com": [("CNAME", "loop1.example.com")],
}


def demo_dns(name: str = "www.example.com") -> dict[str, Any]:
    return resolve_dns(name, DEMO_DNS_RECORDS)
