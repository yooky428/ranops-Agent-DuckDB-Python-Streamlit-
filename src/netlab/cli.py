"""NetLab 命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from netlab import __version__
from netlab.application import build_http_request, demo_dns, parse_http_request
from netlab.packet import encapsulate_udp_demo
from netlab.report import generate_dashboard
from netlab.routing import arp_target_for, demo_route_summary, demo_topology
from netlab.subnet import parse_subnet, split_subnets, vlsm_allocate
from netlab.transport import simulate_handshake, simulate_reno, simulate_teardown


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _cmd_subnet(args: argparse.Namespace) -> dict[str, Any]:
    info = parse_subnet(args.cidr).to_dict()
    if args.json:
        _print_json(info)
    else:
        print(f"输入 CIDR : {info['cidr']}")
        print(f"网络地址  : {info['network']}/{info['prefix']}")
        print(f"子网掩码  : {info['netmask']}（反掩码 {info['wildcard']}）")
        print(f"广播地址  : {info['broadcast']}")
        print(f"可用主机  : {info['first_host']} ~ {info['last_host']}（共 {info['usable_hosts']} 个）")
        print(f"地址总数  : {info['total_addresses']}；私有地址: {'是' if info['is_private'] else '否'}")
    return info


def _cmd_split(args: argparse.Namespace) -> dict[str, Any]:
    parts = [p.to_dict() for p in split_subnets(args.cidr, args.count)]
    result = {"base": args.cidr, "count": args.count, "subnets": parts}
    if args.json:
        _print_json(result)
    else:
        print(f"{args.cidr} 等分为 {args.count} 个子网：")
        for p in parts:
            print(f"  {p['network']}/{p['prefix']}  掩码 {p['netmask']}  可用 {p['first_host']} ~ {p['last_host']}（{p['usable_hosts']} 个）  广播 {p['broadcast']}")
    return result


def _cmd_vlsm(args: argparse.Namespace) -> dict[str, Any]:
    requests: list[tuple[str, int]] = []
    for item in args.requests.split(","):
        if not item.strip():
            continue
        if ":" not in item:
            raise ValueError(f"VLSM 需求格式应为 名称:主机数，例如 LAN-A:100；收到 {item!r}")
        name, hosts = item.split(":", 1)
        requests.append((name.strip(), int(hosts)))
    if not requests:
        raise ValueError("至少提供一个 VLSM 需求")
    result = vlsm_allocate(args.cidr, requests)
    out = {"base": args.cidr, "allocations": result}
    if args.json:
        _print_json(out)
    else:
        print(f"从 {args.cidr} 按需分配：")
        for r in result:
            print(f"  {r['name']:<8} 需求 {r['requested_hosts']:>4} 台 → {r['network']}/{r['prefix']}  可用 {r['first_host']} ~ {r['last_host']}（{r['usable_hosts']} 个）")
    return out


def _cmd_packet(args: argparse.Namespace) -> dict[str, Any]:
    result = encapsulate_udp_demo(
        args.payload, src_ip=args.src_ip, dst_ip=args.dst_ip, src_port=args.src_port, dst_port=args.dst_port, ttl=args.ttl
    )
    if args.json:
        _print_json(result)
    else:
        print(f"封装完成，共 {result['total_bytes']} 字节")
        print(f"  Ethernet : {result['frame']['src_mac']} → {result['frame']['dst_mac']}  EtherType {result['frame']['ethertype']}")
        print(f"  IPv4     : {result['ipv4']['src_ip']} → {result['ipv4']['dst_ip']}  TTL {result['ipv4']['ttl']}  协议 {result['ipv4']['protocol_name']}  首部校验 {'通过' if result['ipv4']['checksum_valid'] else '失败'}")
        print(f"  UDP      : {result['udp']['src_port']} → {result['udp']['dst_port']}  长度 {result['udp']['length']}  校验和 {result['udp']['checksum']}  校验 {'通过' if result['udp']['checksum_valid'] else '失败'}")
        print(f"  载荷     : {result['udp']['payload']}")
        print(f"  十六进制 : {result['hex']}")
    return result


def _cmd_route(args: argparse.Namespace) -> dict[str, Any]:
    summary = demo_route_summary()
    if args.json:
        _print_json(summary)
    else:
        print(summary["path"]["summary"])
        for h in summary["path"]["hops"]:
            print(f"  {h['router']}: 匹配 {h['matched']} (前缀 /{h['prefix']}) → 下一跳 {h['next_hop']}，出接口 {h['interface']}，TTL {h['ttl']}{'（默认路由）' if h['via_default'] else ''}")
        print("ARP:", summary["arp"]["explanation"])
        print(f"  ARP 目标 IP {summary['arp']['arp_target_ip']} → MAC {summary['arp']['arp_target_mac']}")
        print("路由表：")
        for router, routes in summary["routing_tables"].items():
            print(f"  {router}:")
            for r in routes:
                print(f"    {r['network']:<18} 下一跳 {r['next_hop']:<7} 接口 {r['interface']:<6} metric {r['metric']} ({r['kind']})")
    return summary


def _cmd_arp(args: argparse.Namespace) -> dict[str, Any]:
    result = arp_target_for(demo_topology(), args.sender, args.dst_ip)
    if args.json:
        _print_json(result)
    else:
        print(f"发送方 {result['sender']} 访问 {result['destination_ip']}：")
        print(f"  {result['explanation']}")
        print(f"  ARP 请求目标 IP：{result['arp_target_ip']}，解析 MAC：{result['arp_target_mac']}")
    return result


def _cmd_tcp(args: argparse.Namespace) -> dict[str, Any]:
    hs = simulate_handshake()
    td = simulate_teardown()
    reno = simulate_reno(rounds=args.rounds, initial_cwnd=args.initial_cwnd, ssthresh=args.ssthresh, loss_round=args.loss_round)
    result = {"handshake": hs, "teardown": td, "reno": reno}
    if args.json:
        _print_json(result)
    else:
        print("TCP 三次握手：")
        for s in hs["steps"]:
            print(f"  {s['step']}. {s['from']} → {s['to']}  {'+'.join(s['flags'])}  seq={s['seq']} ack={s['ack']}  状态: {s['client_state']} / {s['server_state']}")
        print("TCP 四次挥手：")
        for s in td["steps"]:
            print(f"  {s['step']}. {s['from']} → {s['to']}  {'+'.join(s['flags'])}  seq={s['seq']} ack={s['ack']}  状态: {s['client_state']} / {s['server_state']}")
        print("TCP Reno 拥塞控制：")
        for h in reno["history"]:
            print(f"  第 {h['round']:>2} 轮  {h['phase']:<20} cwnd={h['cwnd']:>2}  ssthresh={h['ssthresh']:>2}  事件={h['event']:<12} → 下轮 cwnd={h['next_cwnd']}")
        print(reno["summary"])
    return result


def _cmd_dns(args: argparse.Namespace) -> dict[str, Any]:
    result = demo_dns(args.name)
    if args.json:
        _print_json(result)
    else:
        print(f"DNS 解析 {args.name}（结果：{result['reason']}）")
        for s in result["steps"]:
            print(f"  {s['step']}. 查询 {s['query']} 的 A 记录 → {s['answer']}")
        print(f"最终地址：{result['address'] or '未解析成功'}")
    return result


def _cmd_http(args: argparse.Namespace) -> dict[str, Any]:
    if args.method.upper() == "GET" and args.host == "www.example.com":
        req_text = build_http_request(args.method, args.path, args.host)
        parsed = parse_http_request(req_text)
        result = {"request": req_text, "parsed": parsed}
        if args.json:
            _print_json(result)
        else:
            print(req_text)
            print(f"\n解析结果：{parsed['method']} {parsed['path']} {parsed['version']}，Host={parsed['headers'].get('Host')}")
        return result
    req_text = build_http_request(args.method, args.path, args.host)
    parsed = parse_http_request(req_text)
    result = {"request": req_text, "parsed": parsed}
    if args.json:
        _print_json(result)
    else:
        print(req_text)
    return result


def _cmd_report(args: argparse.Namespace) -> dict[str, Any]:
    path = generate_dashboard(args.output)
    result = {"report": str(path), "exists": path.exists(), "size_bytes": path.stat().st_size if path.exists() else 0}
    if args.json:
        _print_json(result)
    else:
        print(f"已生成可视化报告：{path}（{result['size_bytes']} 字节）")
        print("可用浏览器直接打开该 HTML 文件；报告不依赖任何外部资源。")
    return result


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="以 JSON 输出结果，便于脚本处理")
    parser = argparse.ArgumentParser(prog="netlab", description="NetLab：计算机网络基础教学工具（子网 / 封装 / 路由 / TCP / 报告）")
    parser.add_argument("--version", action="version", version=f"netlab {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("subnet", parents=[common], help="计算 IPv4 子网信息")
    p.add_argument("cidr", help="例如 192.168.10.25/24")
    p.set_defaults(func=_cmd_subnet)

    p = sub.add_parser("split", parents=[common], help="将网络等分为若干子网")
    p.add_argument("cidr", help="例如 10.0.0.0/16")
    p.add_argument("--count", type=int, required=True, help="子网数量（2 的幂）")
    p.set_defaults(func=_cmd_split)

    p = sub.add_parser("vlsm", parents=[common], help="按主机需求进行 VLSM 分配")
    p.add_argument("cidr", help="例如 192.168.10.0/24")
    p.add_argument("--requests", required=True, help="逗号分隔的 名称:主机数，例如 LAN-A:100,LAN-B:50,WAN:2")
    p.set_defaults(func=_cmd_vlsm)

    p = sub.add_parser("packet", parents=[common], help="演示 UDP 封装为 IPv4 与 Ethernet 帧并解析")
    p.add_argument("--payload", default="DNS query example.com")
    p.add_argument("--src-ip", default="192.168.10.10")
    p.add_argument("--dst-ip", default="192.168.30.20")
    p.add_argument("--src-port", type=int, default=50000)
    p.add_argument("--dst-port", type=int, default=53)
    p.add_argument("--ttl", type=int, default=64)
    p.set_defaults(func=_cmd_packet)

    p = sub.add_parser("route", parents=[common], help="演示最长前缀匹配与逐跳转发")
    p.set_defaults(func=_cmd_route)

    p = sub.add_parser("arp", parents=[common], help="演示同网段/跨网段的 ARP 目标选择")
    p.add_argument("--sender", default="PC-A")
    p.add_argument("--dst-ip", default="192.168.30.20")
    p.set_defaults(func=_cmd_arp)

    p = sub.add_parser("tcp", parents=[common], help="演示 TCP 三次握手、四次挥手与 Reno 拥塞控制")
    p.add_argument("--rounds", type=int, default=10)
    p.add_argument("--initial-cwnd", type=int, default=1)
    p.add_argument("--ssthresh", type=int, default=8)
    p.add_argument("--loss-round", type=int, default=6)
    p.set_defaults(func=_cmd_tcp)

    p = sub.add_parser("dns", parents=[common], help="演示 DNS A/CNAME 解析")
    p.add_argument("name", nargs="?", default="www.example.com")
    p.set_defaults(func=_cmd_dns)

    p = sub.add_parser("http", parents=[common], help="演示 HTTP 请求构建与解析")
    p.add_argument("--method", default="GET")
    p.add_argument("--path", default="/index.html")
    p.add_argument("--host", default="www.example.com")
    p.set_defaults(func=_cmd_http)

    p = sub.add_parser("report", parents=[common], help="生成自包含 HTML 可视化报告")
    p.add_argument("--output", default="reports/netlab_dashboard.html")
    p.set_defaults(func=_cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
        return 0
    except (ValueError, OSError) as exc:
        print(f"[netlab 错误] {exc}", file=sys.stderr)
        return 2


def entrypoint() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    entrypoint()
