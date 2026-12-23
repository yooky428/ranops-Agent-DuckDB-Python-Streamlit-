from __future__ import annotations

import pytest

from netlab.packet import (
    PROTO_TCP,
    PROTO_UDP,
    build_ethernet_frame,
    build_ipv4_packet,
    build_tcp_segment,
    build_udp_datagram,
    checksum,
    encapsulate_udp_demo,
    encode_tcp_flags,
    parse_ethernet_frame,
    parse_ipv4_packet,
    parse_tcp_segment,
    parse_udp_datagram,
)


def test_checksum_known_property() -> None:
    data = bytes.fromhex("450000730000400040110000c0a80001c0a800c7")
    c = checksum(data)
    # 把校验和填回原字段后再次计算，结果应为 0
    filled = data[:10] + c.to_bytes(2, "big") + data[12:]
    assert checksum(filled) == 0
    assert 0 <= c <= 0xFFFF


def test_ipv4_build_parse_roundtrip() -> None:
    payload = b"hello-netlab"
    pkt = build_ipv4_packet("192.168.1.10", "10.0.0.5", payload, protocol=PROTO_UDP, ttl=64, identification=0x1234)
    parsed = parse_ipv4_packet(pkt)
    assert parsed["version"] == 4 and parsed["ihl"] == 5 and parsed["header_length"] == 20
    assert parsed["src_ip"] == "192.168.1.10" and parsed["dst_ip"] == "10.0.0.5"
    assert parsed["ttl"] == 64 and parsed["protocol"] == 17 and parsed["protocol_name"] == "UDP"
    assert parsed["total_length"] == 20 + len(payload)
    assert parsed["flags"] == ["DF"] and parsed["fragment_offset"] == 0
    assert parsed["payload"] == payload
    assert parsed["checksum_valid"] is True


def test_ipv4_detects_corruption_and_bad_input() -> None:
    pkt = bytearray(build_ipv4_packet("192.168.1.10", "10.0.0.5", b"abc", identification=1))
    pkt[10] ^= 0xFF  # 破坏首部校验和
    assert parse_ipv4_packet(bytes(pkt))["checksum_valid"] is False
    with pytest.raises(ValueError):
        parse_ipv4_packet(b"\x45" * 10)
    with pytest.raises(ValueError):
        build_ipv4_packet("192.168.1.1", "10.0.0.1", b"x", ttl=300)
    with pytest.raises(ValueError):
        build_ipv4_packet("bad-ip", "10.0.0.1")


def test_udp_checksum_and_parse() -> None:
    seg = build_udp_datagram(50000, 53, b"query", src_ip="192.168.10.10", dst_ip="192.168.30.20")
    parsed = parse_udp_datagram(seg, src_ip="192.168.10.10", dst_ip="192.168.30.20")
    assert parsed["src_port"] == 50000 and parsed["dst_port"] == 53
    assert parsed["length"] == 8 + 5 and parsed["payload"] == b"query"
    assert parsed["checksum_valid"] is True
    assert int(parsed["checksum"], 16) != 0
    # 伪造首部校验和应检测失败
    bad = bytearray(seg)
    bad[6] ^= 0xFF
    assert parse_udp_datagram(bytes(bad), src_ip="192.168.10.10", dst_ip="192.168.30.20")["checksum_valid"] is False
    with pytest.raises(ValueError):
        parse_udp_datagram(b"\x00" * 4)
    with pytest.raises(ValueError):
        build_udp_datagram(70000, 53, b"x")


def test_tcp_segment_flags_and_checksum() -> None:
    seg = build_tcp_segment(50000, 443, seq=1000, ack=2000, flags=["SYN", "ACK"], window=64240, src_ip="10.0.0.1", dst_ip="10.0.0.2")
    parsed = parse_tcp_segment(seg, src_ip="10.0.0.1", dst_ip="10.0.0.2")
    assert parsed["src_port"] == 50000 and parsed["dst_port"] == 443
    assert parsed["seq"] == 1000 and parsed["ack"] == 2000 and parsed["window"] == 64240
    assert parsed["flags"] == ["SYN", "ACK"]
    assert parsed["checksum_valid"] is True
    assert encode_tcp_flags(("FIN", "ACK")) == 0x11
    assert encode_tcp_flags("PSH,ACK") == 0x18
    with pytest.raises(ValueError):
        encode_tcp_flags("BAD")
    with pytest.raises(ValueError):
        parse_tcp_segment(b"\x00" * 10)


def test_ethernet_and_full_encapsulation() -> None:
    frame = build_ethernet_frame("AA:BB:CC:DD:EE:FF", "00:11:22:33:44:55", b"payload")
    parsed = parse_ethernet_frame(frame)
    assert parsed["dst_mac"] == "AA:BB:CC:DD:EE:FF" and parsed["src_mac"] == "00:11:22:33:44:55"
    assert parsed["ethertype_int"] == 0x0800 and parsed["payload"] == b"payload"
    demo = encapsulate_udp_demo("ping", src_port=12345, dst_port=53)
    assert demo["udp"]["payload"] == "ping"
    assert demo["udp"]["src_port"] == 12345 and demo["udp"]["dst_port"] == 53
    assert demo["ipv4"]["protocol"] == PROTO_UDP and demo["ipv4"]["protocol_name"] == "UDP"
    assert demo["ipv4"]["checksum_valid"] is True and demo["udp"]["checksum_valid"] is True
    assert demo["total_bytes"] == 14 + 20 + 8 + 4
    assert len(demo["hex"].split()) == demo["total_bytes"]
    assert PROTO_TCP == 6
