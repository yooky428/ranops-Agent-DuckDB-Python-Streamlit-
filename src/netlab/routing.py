"""网络层转发基础：最长前缀匹配（LPM）、路由表、逐跳转发、ARP 目标选择。"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Route:
    network: ipaddress.IPv4Network
    next_hop: str | None  # None 表示直连网段（直接交付）
    interface: str
    metric: int = 0
    kind: str = "static"

    def to_dict(self) -> dict:
        return {
            "network": str(self.network),
            "prefix": self.network.prefixlen,
            "next_hop": self.next_hop or "direct",
            "interface": self.interface,
            "metric": self.metric,
            "kind": self.kind,
        }


class RoutingTable:
    def __init__(self, router_name: str) -> None:
        self.router_name = router_name
        self.routes: list[Route] = []

    def add(self, network: str, next_hop: str | None, interface: str, metric: int = 0, kind: str = "static") -> None:
        net = ipaddress.IPv4Network(network, strict=False)
        self.routes.append(Route(network=net, next_hop=next_hop, interface=interface, metric=metric, kind=kind))

    def add_connected(self, network: str, interface: str) -> None:
        self.add(network, None, interface, metric=0, kind="connected")

    def lookup(self, dst_ip: str) -> Route | None:
        """最长前缀匹配；前缀相同则选 metric 最小，再按接口/下一跳名称稳定排序。"""
        ip = ipaddress.IPv4Address(dst_ip)
        candidates = [r for r in self.routes if ip in r.network]
        if not candidates:
            return None
        candidates.sort(key=lambda r: (-r.network.prefixlen, r.metric, r.interface, str(r.next_hop or "")))
        return candidates[0]


@dataclass(frozen=True)
class Host:
    name: str
    ip: str
    mac: str
    gateway_ip: str
    gateway_router: str
    network: str


@dataclass
class Topology:
    routers: dict[str, RoutingTable] = field(default_factory=dict)
    hosts: dict[str, Host] = field(default_factory=dict)


def demo_topology() -> Topology:
    """示例拓扑：PC-A -- R1 -- R2 -- R3 -- Server-B。"""
    t = Topology()
    t.hosts["PC-A"] = Host("PC-A", "192.168.10.10", "00:11:22:33:44:55", "192.168.10.1", "R1", "192.168.10.0/24")
    t.hosts["Server-B"] = Host("Server-B", "192.168.30.20", "66:77:88:99:AA:BB", "192.168.30.1", "R3", "192.168.30.0/24")

    r1 = RoutingTable("R1")
    r1.add_connected("192.168.10.0/24", "Gi0/0")
    r1.add_connected("10.0.12.0/30", "Gi0/1")
    r1.add("0.0.0.0/0", "R2", "Gi0/1", metric=10)
    t.routers["R1"] = r1

    r2 = RoutingTable("R2")
    r2.add_connected("10.0.12.0/30", "Gi0/0")
    r2.add_connected("10.0.23.0/30", "Gi0/1")
    r2.add("192.168.10.0/24", "R1", "Gi0/0", metric=10)
    r2.add("192.168.30.0/24", "R3", "Gi0/1", metric=10)
    t.routers["R2"] = r2

    r3 = RoutingTable("R3")
    r3.add_connected("10.0.23.0/30", "Gi0/0")
    r3.add_connected("192.168.30.0/24", "Gi0/1")
    r3.add("0.0.0.0/0", "R2", "Gi0/0", metric=10)
    t.routers["R3"] = r3
    return t


def simulate_path(topology: Topology, src_host: str, dst_host: str, *, ttl: int = 64, max_hops: int = 16) -> dict:
    """模拟从源主机到目的主机的逐跳 IP 转发（不含链路层交换细节）。"""
    if src_host not in topology.hosts or dst_host not in topology.hosts:
        raise ValueError("源主机或目的主机不存在于拓扑中")
    src, dst = topology.hosts[src_host], topology.hosts[dst_host]
    dst_ip = ipaddress.IPv4Address(dst.ip)
    if dst_ip in ipaddress.IPv4Network(src.network):
        return {
            "src": src.name, "dst": dst.name, "delivered": True, "reason": "local_subnet",
            "hops": [], "ttl_remaining": ttl,
            "summary": f"{src.name} 与 {dst.name} 在同一网段 {src.network}，无需经过路由器（通过 ARP 直接交付）。",
        }
    router = src.gateway_router
    visited: set[str] = set()
    hops: list[dict] = []
    delivered = False
    reason = ""
    for _ in range(max_hops):
        if router in visited:
            reason = "routing_loop"
            break
        visited.add(router)
        if router not in topology.routers:
            reason = "unknown_router"
            break
        table = topology.routers[router]
        route = table.lookup(dst.ip)
        if route is None:
            hops.append({"router": router, "matched": None, "prefix": None, "next_hop": None, "interface": None, "ttl": ttl, "via_default": False})
            reason = "no_route"
            break
        hops.append(
            {
                "router": router,
                "matched": str(route.network),
                "prefix": route.network.prefixlen,
                "next_hop": route.next_hop or "direct",
                "interface": route.interface,
                "ttl": ttl,
                "via_default": route.network.prefixlen == 0,
            }
        )
        if route.next_hop is None:
            delivered = True
            reason = "connected_network"
            break
        ttl -= 1
        if ttl < 0:
            reason = "ttl_expired"
            break
        if route.next_hop not in topology.routers:
            reason = "unknown_next_hop"
            break
        router = route.next_hop
    else:
        reason = "max_hops_exceeded"
    if delivered:
        summary = f"{src.name} → {dst.name} 经 {len(hops)} 台路由器送达（" + " → ".join(h["router"] for h in hops) + "）。"
    else:
        summary = f"{src.name} → {dst.name} 转发失败：{reason}（已记录 {len(hops)} 跳）。"
    return {"src": src.name, "dst": dst.name, "delivered": delivered, "reason": reason, "hops": hops, "ttl_remaining": ttl, "summary": summary}


def arp_target_for(topology: Topology, sender_name: str, dst_ip: str) -> dict:
    """ARP 选择规则：目的 IP 与自己在同一网段则解析目的 MAC，否则解析默认网关 MAC。"""
    if sender_name not in topology.hosts:
        raise ValueError("发送方主机不存在")
    sender = topology.hosts[sender_name]
    ip = ipaddress.IPv4Address(dst_ip)
    same = ip in ipaddress.IPv4Network(sender.network)
    target_ip = str(ip) if same else sender.gateway_ip
    mac_map = {h.ip: h.mac for h in topology.hosts.values()}
    mac_map["192.168.10.1"] = "AA:AA:AA:00:00:01"  # R1 Gi0/0
    mac_map["192.168.30.1"] = "CC:CC:CC:00:00:03"  # R3 Gi0/1
    return {
        "sender": sender.name,
        "destination_ip": dst_ip,
        "destination_in_same_subnet": same,
        "arp_target_ip": target_ip,
        "arp_target_mac": mac_map.get(target_ip, "未在 ARP 表中（需先发送 ARP 请求）"),
        "explanation": "同网段：直接对目的 IP 发起 ARP" if same else "跨网段：对默认网关 IP 发起 ARP，由路由器逐跳转发",
    }


def demo_route_summary() -> dict:
    topo = demo_topology()
    path = simulate_path(topo, "PC-A", "Server-B")
    arp = arp_target_for(topo, "PC-A", "192.168.30.20")
    return {"path": path, "arp": arp, "routing_tables": {name: [r.to_dict() for r in t.routes] for name, t in topo.routers.items()}}
