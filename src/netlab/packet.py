"""数据包封装与解析：Ethernet、IPv4、UDP、TCP 首部与校验和。"""

from __future__ import annotations

import ipaddress
import re
import struct

ETHERTYPE_IPV4 = 0x0800
PROTO_ICMP = 1
PROTO_TCP = 6
PROTO_UDP = 17
PROTOCOL_NAMES = {PROTO_ICMP: "ICMP", PROTO_TCP: "TCP", PROTO_UDP: "UDP"}
TCP_FLAG_BITS = {"FIN": 0x01, "SYN": 0x02, "RST": 0x04, "PSH": 0x08, "ACK": 0x10, "URG": 0x20}
IP_FLAG_BITS = {"MF": 0x1, "DF": 0x2}


def checksum(data: bytes) -> int:
    """RFC 1071 互联网校验和（16 位反码求和后取反）。"""
    if len(data) % 2:
        data = data + b"\x00"
    total = 0
    for i in range(0, len(data), 2):
        total += (data[i] << 8) + data[i + 1]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def _pseudo_header(src_ip: str, dst_ip: str, protocol: int, length: int) -> bytes:
    return ipaddress.IPv4Address(src_ip).packed + ipaddress.IPv4Address(dst_ip).packed + struct.pack("!BBH", 0, protocol, length)


def mac_to_bytes(mac: str) -> bytes:
    parts = re.split(r"[:-]", mac.strip())
    if len(parts) != 6 or any(not re.fullmatch(r"[0-9a-fA-F]{2}", p) for p in parts):
        raise ValueError(f"非法 MAC 地址: {mac!r}")
    return bytes(int(p, 16) for p in parts)


def bytes_to_mac(data: bytes) -> str:
    return ":".join(f"{b:02X}" for b in data)


def _encode_flags(flags: str | int, mapping: dict[str, int]) -> int:
    if isinstance(flags, int):
        if not 0 <= flags <= 0x3F:
            raise ValueError("标志位整数超出范围")
        return flags
    value = 0
    text = flags.strip().upper()
    if text and text != "0":
        for name in text.replace("+", ",").replace("|", ",").split(","):
            key = name.strip().upper()
            if key:
                if key not in mapping:
                    raise ValueError(f"未知标志位: {key}")
                value |= mapping[key]
    return value


# ---------------------------------------------------------------------------
# IPv4
# ---------------------------------------------------------------------------
def build_ipv4_packet(
    src_ip: str,
    dst_ip: str,
    payload: bytes | str = b"",
    *,
    protocol: int = PROTO_UDP,
    ttl: int = 64,
    identification: int = 0x1234,
    dscp: int = 0,
    flags: str | int = "DF",
    fragment_offset: int = 0,
) -> bytes:
    """构造 20 字节 IPv4 首部 + 载荷，并填写首部校验和。"""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if not 0 <= ttl <= 255:
        raise ValueError("TTL 必须在 0~255 之间")
    if not 0 <= protocol <= 255:
        raise ValueError("protocol 必须在 0~255 之间")
    if not 0 <= dscp <= 63:
        raise ValueError("DSCP 必须在 0~63 之间")
    if not 0 <= fragment_offset <= 0x1FFF:
        raise ValueError("片偏移必须在 0~8191 之间（8 字节为单位）")
    flag_bits = _encode_flags(flags, IP_FLAG_BITS)
    ver_ihl = (4 << 4) | 5
    tos = (dscp & 0x3F) << 2
    total_length = 20 + len(payload)
    if total_length > 65535:
        raise ValueError("IPv4 总长度超过 65535 字节")
    src = ipaddress.IPv4Address(src_ip).packed
    dst = ipaddress.IPv4Address(dst_ip).packed
    header_wo_csum = struct.pack(
        "!BBHHHBBH4s4s",
        ver_ihl,
        tos,
        total_length,
        identification,
        (flag_bits << 13) | fragment_offset,
        ttl,
        protocol,
        0,
        src,
        dst,
    )
    csum = checksum(header_wo_csum)
    header = header_wo_csum[:10] + struct.pack("!H", csum) + header_wo_csum[12:]
    return header + payload


def parse_ipv4_packet(data: bytes) -> dict:
    """解析 IPv4 数据报，返回首部字段、载荷与校验和是否正确。"""
    data = bytes(data)
    if len(data) < 20:
        raise ValueError("IPv4 数据报长度不足 20 字节")
    ver_ihl, tos, total_length, ident, flags_frag, ttl, protocol, csum, src, dst = struct.unpack("!BBHHHBBH4s4s", data[:20])
    version, ihl = ver_ihl >> 4, ver_ihl & 0x0F
    header_len = ihl * 4
    if version != 4:
        raise ValueError(f"不是 IPv4 数据报（version={version}）")
    if ihl < 5 or header_len > len(data):
        raise ValueError(f"非法 IHL: {ihl}")
    if total_length < header_len or total_length > len(data):
        raise ValueError(f"总长度字段非法或截断: {total_length}")
    flags_int = (flags_frag >> 13) & 0x07
    flags = [name for name, bit in IP_FLAG_BITS.items() if flags_int & bit]
    header = data[:header_len]
    return {
        "version": version,
        "ihl": ihl,
        "header_length": header_len,
        "dscp": tos >> 2,
        "ecn": tos & 0x03,
        "total_length": total_length,
        "identification": ident,
        "flags": flags,
        "fragment_offset": (flags_frag & 0x1FFF) * 8,
        "ttl": ttl,
        "protocol": protocol,
        "protocol_name": PROTOCOL_NAMES.get(protocol, f"UNKNOWN({protocol})"),
        "header_checksum": f"0x{csum:04X}",
        "checksum_valid": checksum(header) == 0,
        "src_ip": str(ipaddress.IPv4Address(src)),
        "dst_ip": str(ipaddress.IPv4Address(dst)),
        "options": header[20:header_len].hex(),
        "payload": data[header_len:total_length],
    }


# ---------------------------------------------------------------------------
# UDP / TCP
# ---------------------------------------------------------------------------
def build_udp_datagram(
    src_port: int, dst_port: int, payload: bytes | str = b"", *, src_ip: str | None = None, dst_ip: str | None = None
) -> bytes:
    """构造 UDP 首部（8 字节）+ 载荷；提供 IP 时计算含伪首部的 UDP 校验和。"""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if not (0 <= src_port <= 65535 and 0 <= dst_port <= 65535):
        raise ValueError("端口号必须在 0~65535 之间")
    length = 8 + len(payload)
    if length > 65535:
        raise ValueError("UDP 长度超过 65535")
    header = struct.pack("!HHHH", src_port, dst_port, length, 0)
    csum = 0
    if src_ip and dst_ip:
        csum = checksum(_pseudo_header(src_ip, dst_ip, PROTO_UDP, length) + header + payload)
        if csum == 0:
            csum = 0xFFFF  # RFC 768：UDP 校验和为 0 表示未使用，计算结果为 0 时写 0xFFFF
    return header[:6] + struct.pack("!H", csum) + payload


def parse_udp_datagram(data: bytes, *, src_ip: str | None = None, dst_ip: str | None = None) -> dict:
    data = bytes(data)
    if len(data) < 8:
        raise ValueError("UDP 数据报长度不足 8 字节")
    src_port, dst_port, length, csum = struct.unpack("!HHHH", data[:8])
    if length < 8 or length > len(data):
        raise ValueError(f"UDP 长度字段非法: {length}")
    payload = data[8:length]
    valid: bool | None = None
    if csum == 0:
        valid = True  # 未启用校验和
    elif src_ip and dst_ip:
        verify = _pseudo_header(src_ip, dst_ip, PROTO_UDP, length) + data[:6] + b"\x00\x00" + payload
        valid = checksum(verify) == csum
    return {
        "src_port": src_port,
        "dst_port": dst_port,
        "length": length,
        "checksum": f"0x{csum:04X}",
        "checksum_valid": valid,
        "payload": payload,
    }


def encode_tcp_flags(flags: str | tuple[str, ...] | list[str] | int) -> int:
    if isinstance(flags, (tuple, list)):
        value = 0
        for name in flags:
            key = str(name).strip().upper()
            if key not in TCP_FLAG_BITS:
                raise ValueError(f"未知 TCP 标志位: {name}")
            value |= TCP_FLAG_BITS[key]
        return value
    if isinstance(flags, int):
        if not 0 <= flags <= 0x3F:
            raise ValueError("TCP 标志位整数必须在 0~63")
        return flags
    return _encode_flags(str(flags), TCP_FLAG_BITS)


def decode_tcp_flags(value: int) -> list[str]:
    return [name for name, bit in TCP_FLAG_BITS.items() if value & bit]


def build_tcp_segment(
    src_port: int,
    dst_port: int,
    *,
    seq: int = 0,
    ack: int = 0,
    flags: str | tuple[str, ...] | list[str] | int = ("SYN",),
    window: int = 64240,
    payload: bytes | str = b"",
    src_ip: str | None = None,
    dst_ip: str | None = None,
) -> bytes:
    """构造 20 字节 TCP 首部 + 载荷；提供 IP 时计算含伪首部的 TCP 校验和。"""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if not (0 <= src_port <= 65535 and 0 <= dst_port <= 65535):
        raise ValueError("端口号必须在 0~65535 之间")
    if not (0 <= window <= 65535):
        raise ValueError("窗口大小必须在 0~65535 之间")
    flag_value = encode_tcp_flags(flags)
    offset_flags = (5 << 12) | flag_value  # 数据偏移 5（20 字节）占高 4 位，保留位为 0
    header = struct.pack("!HHIIHHHH", src_port, dst_port, seq & 0xFFFFFFFF, ack & 0xFFFFFFFF, offset_flags, window, 0, 0)
    csum = 0
    if src_ip and dst_ip:
        csum = checksum(_pseudo_header(src_ip, dst_ip, PROTO_TCP, len(header) + len(payload)) + header + payload)
    return header[:16] + struct.pack("!H", csum) + header[18:] + payload


def parse_tcp_segment(data: bytes, *, src_ip: str | None = None, dst_ip: str | None = None) -> dict:
    data = bytes(data)
    if len(data) < 20:
        raise ValueError("TCP 报文段长度不足 20 字节")
    src_port, dst_port, seq, ack, off_flags, window, csum, urgent = struct.unpack("!HHIIHHHH", data[:20])
    data_offset = (off_flags >> 12) & 0x0F
    header_len = data_offset * 4
    if data_offset < 5 or header_len > len(data):
        raise ValueError(f"TCP 数据偏移非法: {data_offset}")
    flags = decode_tcp_flags(off_flags & 0x3F)
    payload = data[header_len:]
    valid: bool | None = None
    if csum == 0:
        valid = None
    elif src_ip and dst_ip:
        verify = _pseudo_header(src_ip, dst_ip, PROTO_TCP, len(data)) + data[:16] + b"\x00\x00" + data[18:]
        valid = checksum(verify) == csum
    return {
        "src_port": src_port,
        "dst_port": dst_port,
        "seq": seq,
        "ack": ack,
        "data_offset": data_offset,
        "flags": flags,
        "window": window,
        "checksum": f"0x{csum:04X}",
        "checksum_valid": valid,
        "urgent_pointer": urgent,
        "payload": payload,
    }


# ---------------------------------------------------------------------------
# Ethernet 与封装示例
# ---------------------------------------------------------------------------
def build_ethernet_frame(dst_mac: str, src_mac: str, payload: bytes, *, ethertype: int = ETHERTYPE_IPV4) -> bytes:
    if not 0 <= ethertype <= 0xFFFF:
        raise ValueError("EtherType 必须在 0~65535")
    return mac_to_bytes(dst_mac) + mac_to_bytes(src_mac) + struct.pack("!H", ethertype) + bytes(payload)


def parse_ethernet_frame(data: bytes) -> dict:
    data = bytes(data)
    if len(data) < 14:
        raise ValueError("以太网帧长度不足 14 字节")
    return {
        "dst_mac": bytes_to_mac(data[0:6]),
        "src_mac": bytes_to_mac(data[6:12]),
        "ethertype": f"0x{struct.unpack('!H', data[12:14])[0]:04X}",
        "ethertype_int": struct.unpack("!H", data[12:14])[0],
        "payload": data[14:],
    }


def encapsulate_udp_demo(
    payload_text: str,
    *,
    src_ip: str = "192.168.10.10",
    dst_ip: str = "192.168.30.20",
    src_port: int = 50000,
    dst_port: int = 53,
    src_mac: str = "00:11:22:33:44:55",
    dst_mac: str = "AA:BB:CC:DD:EE:FF",
    ttl: int = 64,
) -> dict:
    """演示一次完整封装：应用数据 → UDP → IPv4 → Ethernet。"""
    payload = payload_text.encode("utf-8")
    udp = build_udp_datagram(src_port, dst_port, payload, src_ip=src_ip, dst_ip=dst_ip)
    ip = build_ipv4_packet(src_ip, dst_ip, udp, protocol=PROTO_UDP, ttl=ttl, identification=0x1234)
    frame = build_ethernet_frame(dst_mac, src_mac, ip)
    eth = parse_ethernet_frame(frame)
    ip_parsed = parse_ipv4_packet(eth["payload"])
    udp_parsed = parse_udp_datagram(ip_parsed["payload"], src_ip=src_ip, dst_ip=dst_ip)
    return {
        "frame": {
            "dst_mac": eth["dst_mac"],
            "src_mac": eth["src_mac"],
            "ethertype": eth["ethertype"],
            "length": len(frame),
        },
        "ipv4": {k: v for k, v in ip_parsed.items() if k != "payload"},
        "udp": {
            "src_port": udp_parsed["src_port"],
            "dst_port": udp_parsed["dst_port"],
            "length": udp_parsed["length"],
            "checksum": udp_parsed["checksum"],
            "checksum_valid": udp_parsed["checksum_valid"],
            "payload": udp_parsed["payload"].decode("utf-8", errors="replace"),
        },
        "hex": frame.hex(" "),
        "total_bytes": len(frame),
    }
