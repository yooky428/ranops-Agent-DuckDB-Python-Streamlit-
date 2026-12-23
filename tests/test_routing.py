from __future__ import annotations

import copy

import pytest

from netlab.routing import RoutingTable, arp_target_for, demo_route_summary, demo_topology, simulate_path


def test_longest_prefix_match_and_metric_tie() -> None:
    t = RoutingTable("R1")
    t.add("0.0.0.0/0", "R2", "Gi0/0", metric=10)
    t.add("10.0.0.0/8", "R3", "Gi0/1", metric=20)
    t.add("10.1.0.0/16", "R4", "Gi0/2", metric=30)
    t.add("10.1.2.0/24", "R5", "Gi0/3", metric=40)
    assert t.lookup("8.8.8.8").network.prefixlen == 0
    assert t.lookup("10.2.3.4").next_hop == "R3"
    assert t.lookup("10.1.9.9").next_hop == "R4"
    assert t.lookup("10.1.2.99").next_hop == "R5"
    # 同前缀时选择 metric 更小者
    t2 = RoutingTable("R2")
    t2.add("192.168.0.0/16", "A", "Gi0/0", metric=20)
    t2.add("192.168.0.0/16", "B", "Gi0/1", metric=5)
    assert t2.lookup("192.168.1.1").next_hop == "B"
    t3 = RoutingTable("R3")
    assert t3.lookup("1.2.3.4") is None


def test_demo_topology_path_across_three_routers() -> None:
    summary = demo_route_summary()
    path = summary["path"]
    assert path["delivered"] is True and path["reason"] == "connected_network"
    assert [h["router"] for h in path["hops"]] == ["R1", "R2", "R3"]
    # R1 使用默认路由；R2 使用具体路由；R3 直连
    assert path["hops"][0]["matched"] == "0.0.0.0/0" and path["hops"][0]["via_default"] is True
    assert path["hops"][1]["matched"] == "192.168.30.0/24" and path["hops"][1]["via_default"] is False
    assert path["hops"][2]["next_hop"] == "direct" and path["hops"][2]["interface"] == "Gi0/1"
    assert [h["ttl"] for h in path["hops"]] == [64, 63, 62]
    assert path["ttl_remaining"] == 62


def test_local_subnet_delivery_and_arp() -> None:
    topo = demo_topology()
    local = simulate_path(topo, "PC-A", "PC-A")
    assert local["delivered"] is True and local["reason"] == "local_subnet" and local["hops"] == []
    # 同网段也要看拓扑：构造一个同网段主机验证 ARP 目标是目的 IP
    from netlab.routing import Host

    topo.hosts["PC-C"] = Host("PC-C", "192.168.10.20", "00:11:22:33:44:66", "192.168.10.1", "R1", "192.168.10.0/24")
    same = arp_target_for(topo, "PC-A", "192.168.10.20")
    assert same["destination_in_same_subnet"] is True and same["arp_target_ip"] == "192.168.10.20"
    remote = arp_target_for(topo, "PC-A", "192.168.30.20")
    assert remote["destination_in_same_subnet"] is False and remote["arp_target_ip"] == "192.168.10.1"
    assert remote["arp_target_mac"] == "AA:AA:AA:00:00:01" and "默认网关" in remote["explanation"]


def test_failures_no_route_ttl_expired_and_loop() -> None:
    topo = demo_topology()
    # 删除 R2 到 192.168.30.0/24 的路由，R2 无默认路由 → 无路由丢弃
    r2 = copy.deepcopy(topo.routers["R2"])
    r2.routes = [r for r in r2.routes if str(r.network) != "192.168.30.0/24"]
    topo.routers["R2"] = r2
    no_route = simulate_path(topo, "PC-A", "Server-B")
    assert no_route["delivered"] is False and no_route["reason"] == "no_route"
    assert len(no_route["hops"]) == 2 and no_route["hops"][-1]["matched"] is None

    # TTL 过小：R1 后 TTL 变为 0，R2 处理后减为 -1 → 过期
    ttl = simulate_path(demo_topology(), "PC-A", "Server-B", ttl=1)
    assert ttl["delivered"] is False and ttl["reason"] == "ttl_expired"

    # 构造路由环路 R1→R2→R1
    loop_topo = demo_topology()
    r2 = RoutingTable("R2")
    r2.add("192.168.30.0/24", "R1", "Gi0/1")
    loop_topo.routers["R2"] = r2
    loop = simulate_path(loop_topo, "PC-A", "Server-B")
    assert loop["delivered"] is False and loop["reason"] == "routing_loop"
    assert [h["router"] for h in loop["hops"]] == ["R1", "R2"]

    with pytest.raises(ValueError):
        simulate_path(demo_topology(), "不存在", "Server-B")
