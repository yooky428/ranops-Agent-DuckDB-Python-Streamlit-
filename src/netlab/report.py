"""生成自包含的 NetLab 可视化报告（HTML，无外部资源依赖）。"""

from __future__ import annotations

import html
from pathlib import Path

from netlab.application import build_http_request, demo_dns, parse_http_request
from netlab.data import GLOSSARY, OSI_LAYERS, PRIVATE_RANGES, TCP_STATES, TCP_UDP_COMPARISON
from netlab.packet import encapsulate_udp_demo
from netlab.routing import demo_route_summary
from netlab.subnet import parse_subnet, split_subnets, vlsm_allocate
from netlab.transport import simulate_handshake, simulate_reno, simulate_teardown


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _cwnd_svg(history: list[dict]) -> str:
    """把 Reno 拥塞窗口历史绘制为内联 SVG 阶梯折线。"""
    width, height = 660, 240
    left, right, top, bottom = 52, 18, 18, 34
    plot_w, plot_h = width - left - right, height - top - bottom
    max_cwnd = max(int(h["cwnd"]) for h in history)
    n = len(history)
    points = []
    for i, item in enumerate(history):
        x = left + (plot_w * i / max(n - 1, 1))
        y = top + plot_h - (plot_h * item["cwnd"] / max(max_cwnd, 1))
        points.append((round(x, 1), round(y, 1), item))
    poly = " ".join(f"{x},{y}" for x, y, _ in points)
    grid = []
    for tick in range(0, max_cwnd + 1, max(1, max_cwnd // 4)):
        y = top + plot_h - (plot_h * tick / max(max_cwnd, 1))
        grid.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#e7e7e7" stroke-width="1"/>')
        grid.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11" fill="#666">{tick}</text>')
    dots, labels = [], []
    for x, y, item in points:
        color = "#dc3c3d" if item["event"] == "timeout_loss" else "#257de0"
        dots.append(f'<circle cx="{x}" cy="{y}" r="5" fill="{color}" stroke="#fff" stroke-width="2"><title>第 {item["round"]} 轮：cwnd={item["cwnd"]} MSS（{item["phase"]}，{item["event"]}）</title></circle>')
        labels.append(f'<text x="{x}" y="{height - 10}" text-anchor="middle" font-size="11" fill="#666">R{item["round"]}</text>')
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="TCP Reno 拥塞窗口变化">'
        + "".join(grid)
        + f'<line x1="{left}" y1="{top + plot_h}" x2="{width - right}" y2="{top + plot_h}" stroke="#c2c2c2" stroke-width="1"/>'
        + f'<polyline points="{poly}" fill="none" stroke="#257de0" stroke-width="2" stroke-linejoin="round"/>'
        + "".join(dots) + "".join(labels)
        + f'<text x="{left}" y="{height - 10}" font-size="11" fill="#666">轮次（RTT）</text>'
        + "</svg>"
    )


def generate_dashboard_html() -> str:
    sn = parse_subnet("192.168.10.25/26").to_dict()
    parts = [p.to_dict() for p in split_subnets("10.0.0.0/16", 4)]
    vlsm = vlsm_allocate("192.168.10.0/24", [("LAN-A", 100), ("LAN-B", 50), ("LAN-C", 20), ("WAN", 2)])
    enc = encapsulate_udp_demo("DNS query example.com", src_port=50000, dst_port=53)
    route = demo_route_summary()
    hs = simulate_handshake()
    td = simulate_teardown()
    reno = simulate_reno(rounds=10, initial_cwnd=1, ssthresh=8, loss_round=6)
    dns = demo_dns("www.example.com")
    req = parse_http_request(build_http_request("GET", "/index.html", "www.example.com"))

    cards = "".join(
        f'<div class="card"><div class="card-label">{_e(a)}</div><div class="card-value">{_e(b)}</div><div class="card-sub">{_e(c)}</div></div>'
        for a, b, c in [
            ("协议分层", "5 层 / 7 层", "TCP/IP 五层模型与 OSI 七层模型对照"),
            ("子网示例", f"/{sn['prefix']} · {sn['usable_hosts']} 台", "192.168.10.25/26 可用主机数"),
            ("示例转发路径", f"{len(route['path']['hops'])} 跳", "PC-A → R1 → R2 → R3 → Server-B"),
            ("TCP 拥塞窗口", f"{reno['final_cwnd']} MSS", "10 轮模拟，第 6 轮注入超时丢包"),
        ]
    )
    osi_rows = "".join(
        f"<tr><td><b>{_e(r['layer'])}</b></td><td>{_e(r['tcp_ip'])}</td><td>{_e(r['pdu'])}</td><td>{_e(r['protocols'])}</td><td>{_e(r['device'])}</td><td>{_e(r['key'])}</td></tr>"
        for r in OSI_LAYERS
    )
    subnet_cells = "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in sn.items())
    split_rows = "".join(
        f"<tr><td>{_e(i['network'])}/{_e(i['prefix'])}</td><td>{_e(i['netmask'])}</td><td>{_e(i['first_host'])}</td><td>{_e(i['last_host'])}</td><td>{_e(i['broadcast'])}</td><td>{_e(i['usable_hosts'])}</td></tr>"
        for i in parts
    )
    vlsm_rows = "".join(
        f"<tr><td>{_e(i['name'])}</td><td>{_e(i['requested_hosts'])}</td><td>{_e(i['network'])}/{_e(i['prefix'])}</td><td>{_e(i['first_host'])}</td><td>{_e(i['last_host'])}</td><td>{_e(i['usable_hosts'])}</td></tr>"
        for i in vlsm
    )
    enc_rows = "".join(
        f"<tr><td>应用层</td><td>原始数据</td><td>{_e(enc['udp']['payload'])}</td></tr>"
        f"<tr><td>传输层</td><td>UDP 首部 8 字节</td><td>源端口 {enc['udp']['src_port']} → 目的端口 {enc['udp']['dst_port']}，长度 {enc['udp']['length']}，校验和 {_e(enc['udp']['checksum'])}，校验通过：{_e(enc['udp']['checksum_valid'])}</td></tr>"
        f"<tr><td>网络层</td><td>IPv4 首部 20 字节</td><td>源 {_e(enc['ipv4']['src_ip'])} → 目的 {_e(enc['ipv4']['dst_ip'])}，协议 {_e(enc['ipv4']['protocol_name'])}，TTL {_e(enc['ipv4']['ttl'])}，总长度 {_e(enc['ipv4']['total_length'])}，首部校验通过：{_e(enc['ipv4']['checksum_valid'])}</td></tr>"
        f"<tr><td>数据链路层</td><td>Ethernet 首部 14 字节</td><td>源 MAC {_e(enc['frame']['src_mac'])} → 目的 MAC {_e(enc['frame']['dst_mac'])}，EtherType {_e(enc['frame']['ethertype'])}，帧长 {_e(enc['frame']['length'])} 字节</td></tr>"
        for _ in [0]
    )
    route_rows = "".join(
        f"<tr><td>{_e(h['router'])}</td><td>{_e(h['matched'])}</td><td>{_e(h['prefix'])}</td><td>{_e(h['next_hop'])}</td><td>{_e(h['interface'])}</td><td>{_e(h['ttl'])}</td><td>{'是' if h['via_default'] else '否'}</td></tr>"
        for h in route["path"]["hops"]
    )
    hs_rows = "".join(
        f"<tr><td>{_e(s['step'])}</td><td>{_e(s['from'])} → {_e(s['to'])}</td><td>{_e('+'.join(s['flags']))}</td><td>{_e(s['seq'])}</td><td>{_e(s['ack'])}</td><td>{_e(s['client_state'])} / {_e(s['server_state'])}</td><td>{_e(s['note'])}</td></tr>"
        for s in hs["steps"]
    )
    td_rows = "".join(
        f"<tr><td>{_e(s['step'])}</td><td>{_e(s['from'])} → {_e(s['to'])}</td><td>{_e('+'.join(s['flags']))}</td><td>{_e(s['seq'])}</td><td>{_e(s['ack'])}</td><td>{_e(s['client_state'])} / {_e(s['server_state'])}</td></tr>"
        for s in td["steps"]
    )
    reno_rows = "".join(
        f"<tr><td>{_e(i['round'])}</td><td>{_e(i['phase'])}</td><td>{_e(i['cwnd'])}</td><td>{_e(i['ssthresh'])}</td><td>{_e(i['event'])}</td><td>{_e(i['next_cwnd'])}</td></tr>"
        for i in reno["history"]
    )
    udp_rows = "".join(f"<tr><td>{_e(r['item'])}</td><td>{_e(r['tcp'])}</td><td>{_e(r['udp'])}</td></tr>" for r in TCP_UDP_COMPARISON)
    state_rows = "".join(f"<tr><td><code>{_e(s['state'])}</code></td><td>{_e(s['meaning'])}</td></tr>" for s in TCP_STATES)
    priv_rows = "".join(f"<tr><td>{_e(r['range'])}</td><td>{_e(r['addresses'])}</td><td>{_e(r['usage'])}</td></tr>" for r in PRIVATE_RANGES)
    gloss = "".join(f'<div class="gloss"><b>{_e(g["term"])}</b><p>{_e(g["explain"])}</p></div>' for g in GLOSSARY)
    dns_steps = " → ".join(f"{_e(s['query'])} [{_e(s['answer'])}]" for s in dns["steps"])

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>NetLab 计算机网络基础可视化报告</title>
<style>
:root {{ --page:#f9f9f9; --surface:#fff; --ink:#191919; --ink2:#666; --hair:#e7e7e7; --accent:#257de0; --accent-soft:#cce3fd; --ok:#008a17; --warn:#a35a00; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--page); color:var(--ink); font-family:system-ui,-apple-system,"Segoe UI","Noto Sans CJK SC","Microsoft YaHei",sans-serif; line-height:1.65; font-size:14px; }}
.wrap {{ max-width:1240px; margin:0 auto; padding:28px 24px 56px; }}
.hero {{ background:var(--surface); border:1px solid var(--hair); border-radius:14px; padding:24px 28px; margin-bottom:18px; }}
h1 {{ margin:0 0 6px; font-size:26px; }} h2 {{ font-size:18px; margin:0 0 12px; }} h3 {{ font-size:15px; margin:16px 0 8px; }}
.sub {{ color:var(--ink2); margin:0 0 12px; }}
.badge {{ display:inline-block; background:#eef4fb; color:#1757ac; border:1px solid #d6e4f5; border-radius:999px; padding:3px 10px; font-size:12px; margin:0 6px 4px 0; }}
.cards {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; margin-bottom:18px; }}
.card {{ background:var(--surface); border:1px solid var(--hair); border-radius:12px; padding:14px 16px; }}
.card-label {{ color:var(--ink2); font-size:12px; }} .card-value {{ font-size:25px; font-weight:650; margin-top:2px; }} .card-sub {{ color:var(--ink2); font-size:12px; margin-top:2px; }}
section {{ background:var(--surface); border:1px solid var(--hair); border-radius:14px; padding:20px 24px; margin-bottom:18px; }}
.grid2 {{ display:grid; grid-template-columns:1.05fr 0.95fr; gap:20px; align-items:start; }}
table {{ width:100%; border-collapse:collapse; font-size:12.5px; margin:8px 0; }}
th {{ text-align:left; color:var(--ink2); font-weight:600; border-bottom:1px solid #c2c2c2; padding:6px 8px; background:#f7f9fc; }}
td {{ border-bottom:1px solid var(--hair); padding:6px 8px; vertical-align:top; }}
code, .mono {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; }}
pre.hex {{ background:#f7f9fc; border:1px solid var(--hair); border-radius:8px; padding:10px 12px; white-space:pre-wrap; word-break:break-all; font-size:11.5px; color:#1757ac; }}
.muted {{ color:var(--ink2); font-size:12.5px; }} .ok {{ color:var(--ok); font-weight:600; }} .warn {{ color:var(--warn); font-weight:600; }}
.gloss-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px 16px; }}
.gloss {{ border:1px solid var(--hair); border-radius:10px; padding:10px 12px; }} .gloss p {{ margin:4px 0 0; color:var(--ink2); font-size:12.5px; }}
footer {{ color:var(--ink2); font-size:12px; text-align:center; margin-top:22px; }}
@media (max-width: 900px) {{ .cards {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .grid2, .gloss-grid {{ grid-template-columns:1fr; }} }}
@media print {{ body {{ background:#fff; }} section {{ break-inside:avoid; }} }}
</style></head><body><div class="wrap">
<header class="hero">
  <h1>NetLab 计算机网络基础可视化报告</h1>
  <p class="sub">从一个 IP 地址出发，理解子网划分、逐层封装、路由转发与 TCP 可靠传输。全部结果由本地 Python 标准库计算生成，无外部依赖。</p>
  <div><span class="badge">OSI / TCP-IP 分层</span><span class="badge">IPv4 子网与 VLSM</span><span class="badge">ARP 与最长前缀匹配</span><span class="badge">Ethernet / IPv4 / UDP / TCP 封装</span><span class="badge">TCP 握手、挥手与拥塞控制</span><span class="badge">DNS / HTTP</span></div>
</header>
<div class="cards">{cards}</div>

<section>
  <h2>1. 网络分层模型：每层解决什么问题</h2>
  <p class="muted">数据发送时自上而下封装（加首部），接收时自下而上解封装（去首部）。TCP/IP 五层模型把 OSI 的会话层、表示层、应用层合并为应用层。</p>
  <table><thead><tr><th>OSI 层</th><th>TCP/IP 层</th><th>PDU</th><th>典型协议</th><th>设备</th><th>核心职责</th></tr></thead><tbody>{osi_rows}</tbody></table>
</section>

<section>
  <h2>2. IPv4 子网划分与 VLSM</h2>
  <div class="grid2">
    <div>
      <h3>示例：192.168.10.25/26</h3>
      <table><tbody>{subnet_cells}</tbody></table>
    </div>
    <div>
      <h3>等分为 4 个子网：10.0.0.0/16 → /18</h3>
      <table><thead><tr><th>子网</th><th>掩码</th><th>首个可用</th><th>最后可用</th><th>广播</th><th>可用主机</th></tr></thead><tbody>{split_rows}</tbody></table>
    </div>
  </div>
  <h3>VLSM 按需分配：192.168.10.0/24</h3>
  <table><thead><tr><th>名称</th><th>需求主机数</th><th>分配子网</th><th>首个可用</th><th>最后可用</th><th>可用主机</th></tr></thead><tbody>{vlsm_rows}</tbody></table>
  <p class="muted">计算规则：/0~/30 可用主机数 = 2^(32-前缀) − 2（扣除网络地址与广播地址）；/31 用于点对点（2 个地址）；/32 为主机路由（1 个地址）。</p>
</section>

<section>
  <h2>3. 一次通信的分层封装与逐跳转发</h2>
  <h3>3.1 封装：应用数据 → UDP → IPv4 → Ethernet</h3>
  <table><thead><tr><th>层次</th><th>新增首部</th><th>解析结果</th></tr></thead><tbody>{enc_rows}</tbody></table>
  <pre class="hex">以太网帧十六进制（共 {enc['total_bytes']} 字节）：\n{_e(enc['hex'])}</pre>
  <h3>3.2 路由转发：PC-A (192.168.10.10) → Server-B (192.168.30.20)</h3>
  <p class="muted">{_e(route['path']['summary'])} 每跳查询路由表并按最长前缀匹配选路；TTL 每经一台路由器减 1。</p>
  <table><thead><tr><th>路由器</th><th>匹配网络</th><th>前缀</th><th>下一跳</th><th>出接口</th><th>TTL</th><th>是否默认路由</th></tr></thead><tbody>{route_rows}</tbody></table>
  <h3>3.3 ARP：先解析谁的 MAC 地址？</h3>
  <p>{_e(route['arp']['explanation'])}：PC-A 访问 192.168.30.20 时，ARP 目标 IP 为 <code>{_e(route['arp']['arp_target_ip'])}</code>，目标 MAC 为 <code>{_e(route['arp']['arp_target_mac'])}</code>。同网段判断结果：<b>{'是' if route['arp']['destination_in_same_subnet'] else '否'}</b>。</p>
</section>

<section>
  <h2>4. 传输层：TCP 三次握手与四次挥手</h2>
  <h3>4.1 三次握手（ISN：客户端 1000，服务端 5000）</h3>
  <table><thead><tr><th>步骤</th><th>方向</th><th>标志位</th><th>seq</th><th>ack</th><th>状态变化（客户端 / 服务端）</th><th>说明</th></tr></thead><tbody>{hs_rows}</tbody></table>
  <h3>4.2 四次挥手（释放连接）</h3>
  <table><thead><tr><th>步骤</th><th>方向</th><th>标志位</th><th>seq</th><th>ack</th><th>状态变化（客户端 / 服务端）</th></tr></thead><tbody>{td_rows}</tbody></table>
  <p class="muted">{_e(td['summary'])}</p>
  <div class="grid2">
    <div><h3>常见 TCP 状态</h3><table><thead><tr><th>状态</th><th>含义</th></tr></thead><tbody>{state_rows}</tbody></table></div>
    <div><h3>TCP 与 UDP 对比</h3><table><thead><tr><th>对比项</th><th>TCP</th><th>UDP</th></tr></thead><tbody>{udp_rows}</tbody></table></div>
  </div>
</section>

<section>
  <h2>5. TCP 拥塞控制：慢启动 → 拥塞避免 → 超时恢复</h2>
  <p class="muted">初始 cwnd=1 MSS、ssthresh=8 MSS，第 6 轮注入超时丢包。cwnd 小于 ssthresh 时每轮翻倍（慢启动）；达到 ssthresh 后每轮加 1（拥塞避免）；超时后 ssthresh 减半、cwnd 重置为 1。</p>
  <div class="grid2">
    <div>{_cwnd_svg(reno['history'])}</div>
    <div><table><thead><tr><th>轮次</th><th>阶段</th><th>本轮 cwnd</th><th>ssthresh</th><th>事件</th><th>下轮 cwnd</th></tr></thead><tbody>{reno_rows}</tbody></table></div>
  </div>
  <p class="muted">{_e(reno['summary'])}</p>
</section>

<section>
  <h2>6. 应用层速览：DNS 与 HTTP</h2>
  <div class="grid2">
    <div>
      <h3>DNS 解析：www.example.com</h3>
      <p>解析链：{dns_steps} → 最终地址 <b>{_e(dns['address'])}</b>（解析结果：{_e(dns['reason'])}）。</p>
      <p class="muted">DNS 默认使用 UDP 53 端口；响应过大或区域传送时使用 TCP 53。</p>
    </div>
    <div>
      <h3>HTTP 请求报文示例</h3>
      <pre class="hex">{_e(build_http_request("GET", "/index.html", "www.example.com"))}</pre>
      <p class="muted">解析得到：方法 {_e(req['method'])}，路径 {_e(req['path'])}，版本 {_e(req['version'])}，Host {_e(req['headers'].get('Host'))}。</p>
    </div>
  </div>
  <h3>私有地址与特殊地址</h3>
  <table><thead><tr><th>地址块</th><th>地址数量</th><th>用途</th></tr></thead><tbody>{priv_rows}</tbody></table>
</section>

<section>
  <h2>7. 术语速查</h2>
  <div class="gloss-grid">{gloss}</div>
</section>
<footer>NetLab · 计算机网络基础教学工具 · 本报告由 <code>netlab report</code> 使用 Python 标准库生成，结果可复现</footer>
</div></body></html>"""


def generate_dashboard(output_path: str | Path) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(generate_dashboard_html(), encoding="utf-8")
    return path
