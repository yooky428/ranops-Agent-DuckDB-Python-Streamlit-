from __future__ import annotations

import json

from netlab.cli import main
from netlab.report import generate_dashboard


def test_dashboard_html_is_self_contained_and_complete(tmp_path) -> None:
    path = generate_dashboard(tmp_path / "dashboard.html")
    text = path.read_text(encoding="utf-8")
    for section in ["1. 网络分层模型", "2. IPv4 子网划分与 VLSM", "3. 一次通信的分层封装与逐跳转发",
                    "4. 传输层：TCP 三次握手与四次挥手", "5. TCP 拥塞控制", "6. 应用层速览：DNS 与 HTTP", "7. 术语速查"]:
        assert section in text, section
    assert "192.168.10.25/26" in text and "192.168.10.128" in text
    assert "PC-A" in text and "Server-B" in text and "R1 → R2 → R3" in text
    assert "SYN+ACK" in text and "TIME_WAIT" in text and "timeout_loss" in text
    assert "93.184.216.34" in text and "GET /index.html HTTP/1.1" in text
    assert "<svg" in text and "polyline" in text
    assert "http://" not in text and "https://" not in text  # 无外部资源依赖
    assert "<script" not in text


def test_cli_subnet_and_json(capsys) -> None:
    assert main(["subnet", "192.168.10.25/26", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["network"] == "192.168.10.0" and data["usable_hosts"] == 62
    assert main(["subnet", "192.168.10.1/24"]) == 0
    out = capsys.readouterr().out
    assert "192.168.10.0/24" in out and "254" in out


def test_cli_split_vlsm_packet_route_tcp_dns_http(capsys) -> None:
    assert main(["split", "10.0.0.0/16", "--count", "4", "--json"]) == 0
    parts = json.loads(capsys.readouterr().out)
    assert len(parts["subnets"]) == 4 and parts["subnets"][2]["network"] == "10.0.128.0"

    assert main(["vlsm", "192.168.10.0/24", "--requests", "LAN-A:100,LAN-B:50,WAN:2", "--json"]) == 0
    alloc = {x["name"]: x for x in json.loads(capsys.readouterr().out)["allocations"]}
    assert alloc["LAN-A"]["prefix"] == 25 and alloc["WAN"]["prefix"] == 30

    assert main(["packet", "--payload", "hello", "--src-port", "1234", "--dst-port", "53", "--json"]) == 0
    pkt = json.loads(capsys.readouterr().out)
    assert pkt["udp"]["payload"] == "hello" and pkt["ipv4"]["checksum_valid"] is True and pkt["udp"]["checksum_valid"] is True

    assert main(["route", "--json"]) == 0
    route = json.loads(capsys.readouterr().out)
    assert route["path"]["delivered"] is True and [h["router"] for h in route["path"]["hops"]] == ["R1", "R2", "R3"]
    assert route["arp"]["arp_target_ip"] == "192.168.10.1"

    assert main(["arp", "--sender", "PC-A", "--dst-ip", "192.168.30.20", "--json"]) == 0
    arp = json.loads(capsys.readouterr().out)
    assert arp["destination_in_same_subnet"] is False and arp["arp_target_ip"] == "192.168.10.1"

    assert main(["tcp", "--rounds", "10", "--loss-round", "6", "--json"]) == 0
    tcp = json.loads(capsys.readouterr().out)
    assert tcp["handshake"]["final_state"] == "ESTABLISHED" and tcp["teardown"]["final_state"] == "CLOSED"
    assert tcp["reno"]["history"][5]["event"] == "timeout_loss"

    assert main(["dns", "www.example.com", "--json"]) == 0
    dns = json.loads(capsys.readouterr().out)
    assert dns["address"] == "93.184.216.34"

    assert main(["http", "--json"]) == 0
    http = json.loads(capsys.readouterr().out)
    assert http["parsed"]["method"] == "GET" and http["parsed"]["headers"]["Host"] == "www.example.com"


def test_cli_report_and_errors(tmp_path, capsys) -> None:
    out = tmp_path / "report.html"
    assert main(["report", "--output", str(out), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["exists"] is True and data["size_bytes"] > 5000 and out.exists()
    assert main(["subnet", "not-a-cidr"]) == 2
    err = capsys.readouterr().err
    assert "[netlab 错误]" in err
    assert main(["split", "10.0.0.0/16", "--count", "3"]) == 2
    assert main(["vlsm", "192.168.10.0/24", "--requests", "A:500"]) == 2
