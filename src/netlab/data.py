"""计算机网络基础知识速查数据（分层模型、协议对比、TCP 状态等）。"""

from __future__ import annotations

OSI_LAYERS: list[dict[str, str]] = [
    {"layer": "7 应用层", "tcp_ip": "应用层", "pdu": "报文（Message）", "protocols": "HTTP、DNS、SMTP、FTP", "device": "主机/应用", "key": "为应用程序提供网络服务接口"},
    {"layer": "6 表示层", "tcp_ip": "应用层", "pdu": "报文", "protocols": "TLS/SSL 加密、编码转换", "device": "主机", "key": "数据格式、加密与压缩（TCP/IP 中并入应用层）"},
    {"layer": "5 会话层", "tcp_ip": "应用层", "pdu": "报文", "protocols": "RPC、会话管理", "device": "主机", "key": "建立、管理和终止会话"},
    {"layer": "4 传输层", "tcp_ip": "传输层", "pdu": "段（Segment）/ 数据报（Datagram）", "protocols": "TCP、UDP", "device": "主机/防火墙", "key": "端到端进程通信、端口复用、可靠性或低时延"},
    {"layer": "3 网络层", "tcp_ip": "网络层", "pdu": "分组（Packet）", "protocols": "IPv4、IPv6、ICMP、OSPF", "device": "路由器/三层交换机", "key": "逻辑寻址与路由选择（最长前缀匹配）"},
    {"layer": "2 数据链路层", "tcp_ip": "网络接口层", "pdu": "帧（Frame）", "protocols": "Ethernet、ARP、PPP、VLAN", "device": "交换机/网卡", "key": "MAC 寻址、成帧、差错检测与介质访问"},
    {"layer": "1 物理层", "tcp_ip": "网络接口层", "pdu": "比特（Bit）", "protocols": "双绞线、光纤、无线电", "device": "集线器/中继器/线缆", "key": "在物理介质上传输 0/1 信号"},
]

TCP_UDP_COMPARISON: list[dict[str, str]] = [
    {"item": "连接方式", "tcp": "面向连接（三次握手建立、四次挥手释放）", "udp": "无连接，直接发送数据报"},
    {"item": "可靠性", "tcp": "确认、重传、排序、去重，可靠有序", "udp": "尽力而为，不保证到达与顺序"},
    {"item": "首部开销", "tcp": "最小 20 字节（选项可扩展）", "udp": "固定 8 字节"},
    {"item": "流量/拥塞控制", "tcp": "滑动窗口、慢启动、拥塞避免、快重传", "udp": "无（由应用层自行处理）"},
    {"item": "典型应用", "tcp": "HTTP/HTTPS、SSH、SMTP、FTP", "udp": "DNS 查询、DHCP、VoIP、视频直播、QUIC 底层"},
]

TCP_STATES: list[dict[str, str]] = [
    {"state": "CLOSED", "meaning": "无连接"},
    {"state": "LISTEN", "meaning": "服务端等待 SYN"},
    {"state": "SYN_SENT", "meaning": "客户端已发送 SYN，等待 SYN+ACK"},
    {"state": "SYN_RECEIVED", "meaning": "服务端已收到 SYN 并发送 SYN+ACK，等待 ACK"},
    {"state": "ESTABLISHED", "meaning": "连接已建立，可双向数据传输"},
    {"state": "FIN_WAIT_1", "meaning": "主动关闭方已发送 FIN"},
    {"state": "FIN_WAIT_2", "meaning": "主动关闭方收到 ACK，等待对方 FIN"},
    {"state": "CLOSE_WAIT", "meaning": "被动关闭方收到 FIN，等待应用关闭"},
    {"state": "LAST_ACK", "meaning": "被动关闭方已发送 FIN，等待最后 ACK"},
    {"state": "TIME_WAIT", "meaning": "主动关闭方等待 2MSL 后彻底关闭"},
]

PRIVATE_RANGES: list[dict[str, str]] = [
    {"range": "10.0.0.0/8", "addresses": "16,777,216", "usage": "大型企业/数据中心私有网络（RFC 1918）"},
    {"range": "172.16.0.0/12", "addresses": "1,048,576", "usage": "中型企业私有网络（RFC 1918）"},
    {"range": "192.168.0.0/16", "addresses": "65,536", "usage": "家庭与小型办公网络（RFC 1918）"},
    {"range": "127.0.0.0/8", "addresses": "16,777,216", "usage": "本机环回地址（如 127.0.0.1）"},
    {"range": "169.254.0.0/16", "addresses": "65,536", "usage": "链路本地地址（DHCP 失败时自动配置）"},
]

PROTOCOL_NUMBERS: dict[int, str] = {1: "ICMP", 6: "TCP", 17: "UDP", 47: "GRE", 50: "ESP", 51: "AH", 89: "OSPF"}

GLOSSARY: list[dict[str, str]] = [
    {"term": "IP 地址", "explain": "网络层逻辑地址，IPv4 为 32 位，通常写成点分十进制；由网络号 + 主机号组成。"},
    {"term": "子网掩码 / 前缀", "explain": "区分网络号与主机号。/24 等价于 255.255.255.0；可用主机数通常为 2^(32-前缀) - 2。"},
    {"term": "网关", "explain": "主机访问其他网段时默认把数据包交给路由器接口的 IP 地址。"},
    {"term": "ARP", "explain": "同一网段内由 IP 地址查询 MAC 地址；跨网段时主机解析的是默认网关的 MAC。"},
    {"term": "最长前缀匹配", "explain": "路由器在多个匹配路由中选择前缀最长（掩码最长）的一条；/32 主机路由最具体。"},
    {"term": "TTL", "explain": "IPv4 首部中的生存时间，每经过一台路由器减 1，减到 0 丢弃，用于防止路由环路。"},
    {"term": "校验和", "explain": "IPv4 首部、TCP/UDP（含伪首部）使用 16 位反码求和校验，接收端验证传输完整性。"},
    {"term": "封装", "explain": "数据自上而下逐层添加首部：应用数据 → TCP/UDP 段 → IP 分组 → 以太网帧。"},
    {"term": "三次握手", "explain": "SYN → SYN+ACK → ACK，同步双方初始序号并确认双向收发能力。"},
    {"term": "慢启动 / 拥塞避免", "explain": "TCP 慢启动阶段 cwnd 每 RTT 翻倍，达到 ssthresh 后每 RTT 加 1；超时丢包时 ssthresh 减半、cwnd 置 1。"},
]
