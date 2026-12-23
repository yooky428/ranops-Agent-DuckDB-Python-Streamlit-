from __future__ import annotations

import ipaddress

import pytest

from netlab.subnet import ip_to_binary, parse_subnet, same_subnet, split_subnets, vlsm_allocate


def test_parse_subnet_slash_24() -> None:
    info = parse_subnet("192.168.10.25/24")
    assert info.network == "192.168.10.0"
    assert info.broadcast == "192.168.10.255"
    assert info.netmask == "255.255.255.0"
    assert info.wildcard == "0.0.0.255"
    assert info.first_host == "192.168.10.1"
    assert info.last_host == "192.168.10.254"
    assert info.total_addresses == 256
    assert info.usable_hosts == 254
    assert info.is_private is True
    assert info.cidr == "192.168.10.25/24"


def test_parse_subnet_slash_26_and_30() -> None:
    info = parse_subnet("192.168.10.130/26")
    assert info.network == "192.168.10.128"
    assert info.broadcast == "192.168.10.191"
    assert info.netmask == "255.255.255.192"
    assert info.usable_hosts == 62
    assert (info.first_host, info.last_host) == ("192.168.10.129", "192.168.10.190")
    p2p = parse_subnet("10.0.12.1/30")
    assert p2p.usable_hosts == 2
    assert (p2p.first_host, p2p.last_host) == ("10.0.12.1", "10.0.12.2")


def test_parse_subnet_special_prefixes() -> None:
    p31 = parse_subnet("10.0.0.0/31")
    assert p31.total_addresses == 2 and p31.usable_hosts == 2
    assert (p31.first_host, p31.last_host) == ("10.0.0.0", "10.0.0.1")
    p32 = parse_subnet("10.0.0.7/32")
    assert p32.total_addresses == 1 and p32.usable_hosts == 1
    assert p32.first_host == p32.last_host == p32.network == "10.0.0.7"
    p0 = parse_subnet("0.0.0.0/0")
    assert p0.netmask == "0.0.0.0" and p0.wildcard == "255.255.255.255"
    assert p0.usable_hosts == 2 ** 32 - 2


def test_parse_subnet_rejects_invalid() -> None:
    for bad in ["192.168.1.1", "999.1.1.1/24", "192.168.1.1/33", "abc/24", "192.168.1.1/-1"]:
        with pytest.raises(ValueError):
            parse_subnet(bad)


def test_split_subnets() -> None:
    parts = split_subnets("10.0.0.0/16", 4)
    assert [p.network for p in parts] == ["10.0.0.0", "10.0.64.0", "10.0.128.0", "10.0.192.0"]
    assert all(p.prefix == 18 and p.usable_hosts == 2 ** 14 - 2 for p in parts)
    with pytest.raises(ValueError):
        split_subnets("10.0.0.0/16", 3)
    with pytest.raises(ValueError):
        split_subnets("10.0.0.0/30", 8)


def test_vlsm_allocate() -> None:
    alloc = vlsm_allocate("192.168.10.0/24", [("LAN-A", 100), ("LAN-B", 50), ("LAN-C", 20), ("WAN", 2)])
    by_name = {a["name"]: a for a in alloc}
    assert by_name["LAN-A"]["prefix"] == 25 and by_name["LAN-A"]["network"] == "192.168.10.0"
    assert by_name["LAN-B"]["prefix"] == 26 and by_name["LAN-B"]["network"] == "192.168.10.128"
    assert by_name["LAN-C"]["prefix"] == 27 and by_name["LAN-C"]["network"] == "192.168.10.192"
    assert by_name["WAN"]["prefix"] == 30 and by_name["WAN"]["network"] == "192.168.10.224"
    # 分配块互不重叠
    ranges = sorted((int(ipaddress.IPv4Address(a["network"])), int(ipaddress.IPv4Address(a["broadcast"]))) for a in alloc)
    for k in range(1, len(ranges)):
        assert ranges[k - 1][1] < ranges[k][0]
    with pytest.raises(ValueError):
        vlsm_allocate("192.168.10.0/29", [("A", 4), ("B", 4)])


def test_same_subnet_and_binary() -> None:
    assert same_subnet("192.168.10.10", "192.168.10.200", 24) is True
    assert same_subnet("192.168.10.10", "192.168.20.10", 24) is False
    assert same_subnet("192.168.10.10", "192.168.10.130", 25) is False
    assert same_subnet("192.168.10.10", "192.168.10.120", 25) is True
    assert ip_to_binary("192.168.1.1") == "11000000.10101000.00000001.00000001"
