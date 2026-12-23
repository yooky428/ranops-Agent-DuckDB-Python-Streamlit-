from __future__ import annotations

import pytest

from netlab.application import (
    DEMO_DNS_RECORDS,
    build_http_request,
    build_http_response,
    demo_dns,
    parse_http_request,
    parse_http_response,
    resolve_dns,
)


def test_http_request_build_and_parse() -> None:
    raw = build_http_request("get", "/index.html?q=1", "www.example.com", headers={"Accept": "text/html"})
    assert raw.startswith("GET /index.html?q=1 HTTP/1.1\r\n")
    assert "Host: www.example.com" in raw and "Accept: text/html" in raw
    parsed = parse_http_request(raw)
    assert parsed["method"] == "GET" and parsed["path"] == "/index.html?q=1" and parsed["version"] == "HTTP/1.1"
    assert parsed["headers"]["Host"] == "www.example.com" and parsed["body"] == ""
    post = build_http_request("POST", "/api", "example.com", body='{"a":1}')
    parsed_post = parse_http_request(post)
    assert parsed_post["body"] == '{"a":1}' and parsed_post["headers"]["Content-Length"] == "7"
    with pytest.raises(ValueError):
        build_http_request("GET", "index.html", "example.com")
    with pytest.raises(ValueError):
        parse_http_request("NOT A REQUEST")


def test_http_response_roundtrip() -> None:
    raw = build_http_response(200, "OK", body="hello")
    parsed = parse_http_response(raw)
    assert parsed["status"] == 200 and parsed["reason"] == "OK" and parsed["body"] == "hello"
    assert parsed["headers"]["Content-Length"] == "5"
    raw404 = build_http_response(404, "Not Found", body="missing")
    assert parse_http_response(raw404)["status"] == 404
    with pytest.raises(ValueError):
        parse_http_response("garbage")


def test_dns_resolution_and_cname() -> None:
    result = demo_dns("www.example.com")
    assert result["resolved"] is True and result["address"] == "93.184.216.34" and result["reason"] == "a_record"
    assert [s["query"] for s in result["steps"]] == ["www.example.com", "example.com"]
    assert result["steps"][0]["answer"] == "CNAME example.com"
    direct = resolve_dns("example.com", DEMO_DNS_RECORDS)
    assert direct["address"] == "93.184.216.34" and len(direct["steps"]) == 1


def test_dns_failures() -> None:
    nx = resolve_dns("missing.example.com", DEMO_DNS_RECORDS)
    assert nx["resolved"] is False and nx["reason"] == "nxdomain" and nx["address"] is None
    loop = resolve_dns("loop1.example.com", DEMO_DNS_RECORDS)
    assert loop["resolved"] is False and loop["reason"] == "cname_loop"
    deep_records = {f"n{i}.example": [("CNAME", f"n{i + 1}.example")] for i in range(5)}
    deep_records["n5.example"] = [("A", "1.2.3.4")]
    limited = resolve_dns("n0.example", deep_records, max_depth=3)
    assert limited["resolved"] is False and limited["reason"] == "max_depth_exceeded"
