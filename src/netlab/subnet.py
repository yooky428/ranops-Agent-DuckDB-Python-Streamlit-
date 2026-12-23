"""IPv4 子网划分：CIDR 解析、等分子网、VLSM 变长子网分配。"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass


@dataclass(frozen=True)
class SubnetInfo:
    cidr: str
    ip: str
    prefix: int
    netmask: str
    wildcard: str
    network: str
    broadcast: str
    first_host: str
    last_host: str
    total_addresses: int
    usable_hosts: int
    is_private: bool

    def to_dict(self) -> dict:
        return {
            "cidr": self.cidr,
            "ip": self.ip,
            "prefix": self.prefix,
            "netmask": self.netmask,
            "wildcard": self.wildcard,
            "network": self.network,
            "broadcast": self.broadcast,
            "first_host": self.first_host,
            "last_host": self.last_host,
            "total_addresses": self.total_addresses,
            "usable_hosts": self.usable_hosts,
            "is_private": self.is_private,
        }


def parse_subnet(cidr: str) -> SubnetInfo:
    """解析 IPv4 CIDR（如 192.168.10.25/24），返回网络地址、广播地址、可用主机范围等。

    约定：
    - /0 ~ /30：可用主机数 = 2^(32-prefix) - 2；
    - /31（点对点链路，RFC 3021）：2 个可用地址，首址即 network，末址即 broadcast；
    - /32（主机路由）：1 个可用地址。
    """
    text = str(cidr).strip()
    if "/" not in text:
        raise ValueError("CIDR 必须包含前缀长度，例如 192.168.1.10/24")
    try:
        iface = ipaddress.IPv4Interface(text)
    except ValueError as exc:
        raise ValueError(f"非法 IPv4 CIDR: {text!r}") from exc
    net: ipaddress.IPv4Network = iface.network
    prefix = net.prefixlen
    int_mask = int(net.netmask)
    wildcard = ipaddress.IPv4Address(int_mask ^ 0xFFFFFFFF)
    broadcast = net.broadcast_address
    if prefix == 32:
        first = last = net.network_address
        usable = 1
    elif prefix == 31:
        first, last = net.network_address, broadcast
        usable = 2
    else:
        first = ipaddress.IPv4Address(int(net.network_address) + 1)
        last = ipaddress.IPv4Address(int(broadcast) - 1)
        usable = net.num_addresses - 2
    return SubnetInfo(
        cidr=f"{iface.ip}/{prefix}",
        ip=str(iface.ip),
        prefix=prefix,
        netmask=str(net.netmask),
        wildcard=str(wildcard),
        network=str(net.network_address),
        broadcast=str(broadcast),
        first_host=str(first),
        last_host=str(last),
        total_addresses=net.num_addresses,
        usable_hosts=max(usable, 0),
        is_private=net.network_address.is_private,
    )


def split_subnets(cidr: str, count: int) -> list[SubnetInfo]:
    """将网络等分为 count 个子网（count 必须是 2 的幂，且前缀不超过 /32）。"""
    if count < 1 or (count & (count - 1)) != 0:
        raise ValueError("count 必须是 2 的幂，例如 2、4、8")
    base = ipaddress.IPv4Network(cidr, strict=False)
    new_prefix = base.prefixlen + (count.bit_length() - 1)
    if new_prefix > 32:
        raise ValueError(f"无法从 /{base.prefixlen} 再划分 {count} 个子网")
    return [parse_subnet(f"{sub.network_address}/{new_prefix}") for sub in base.subnets(new_prefix=new_prefix)]


def _prefix_for_hosts(hosts: int) -> int:
    if hosts < 0:
        raise ValueError("主机数不能为负")
    for prefix in range(30, -1, -1):
        if (1 << (32 - prefix)) - 2 >= hosts:
            return prefix
    raise ValueError("单个子网无法容纳该主机数")


def vlsm_allocate(base_cidr: str, requests: list[tuple[str, int]]) -> list[dict]:
    """按主机需求从大到小进行 VLSM 变长子网分配（顺序对齐分配）。

    requests: [(子网名称, 需要的主机数), ...]
    返回每个名称分到的子网信息；地址空间不足时抛出 ValueError。
    """
    base = ipaddress.IPv4Network(base_cidr, strict=False)
    base_start, base_end = int(base.network_address), int(base.broadcast_address)
    cursor = base_start
    results: list[dict] = []
    # 按需求降序（稳定排序），避免大块被小块切碎
    for name, hosts in sorted(requests, key=lambda item: -item[1]):
        if hosts < 1:
            raise ValueError(f"子网 {name} 的主机数必须 >= 1")
        prefix = _prefix_for_hosts(hosts)
        size = 1 << (32 - prefix)
        aligned = ((cursor + size - 1) // size) * size  # 子网起点必须按块大小对齐
        if aligned + size - 1 > base_end:
            raise ValueError(f"地址空间不足：无法为 {name}（需要 {hosts} 台主机，/{prefix}）分配子网")
        info = parse_subnet(f"{ipaddress.IPv4Address(aligned)}/{prefix}")
        results.append({"name": name, "requested_hosts": hosts, **info.to_dict()})
        cursor = aligned + size
    results.sort(key=lambda r: int(ipaddress.IPv4Address(r["network"])))
    return results


def same_subnet(ip_a: str, ip_b: str, prefix: int) -> bool:
    """判断两个 IPv4 地址在给定前缀下是否属于同一子网。"""
    net = ipaddress.IPv4Network(f"0.0.0.0/{prefix}")
    a = ipaddress.IPv4Address(ip_a)
    b = ipaddress.IPv4Address(ip_b)
    return (int(a) & int(net.netmask)) == (int(b) & int(net.netmask))


def ip_to_binary(ip: str) -> str:
    """把 IPv4 地址转换为 32 位二进制字符串（点分四组）。"""
    addr = ipaddress.IPv4Address(ip)
    bits = f"{int(addr):032b}"
    return ".".join(bits[i:i + 8] for i in range(0, 32, 8))
