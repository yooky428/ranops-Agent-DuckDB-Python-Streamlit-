# 数据字典：协议字段与网络术语参考

本文件是 NetLab 的“数据字典”，与 `src/netlab/` 中的实现保持一致。所有内容均为计算机网络基础概念，适合入门学习与实验对照。

## 1. IPv4 首部（固定 20 字节，`packet.py`）

| 字段 | 长度 | 说明 |
| --- | ---: | --- |
| Version | 4 bit | IP 版本号，IPv4 固定为 4（`0x4`） |
| IHL | 4 bit | 首部长度，以 4 字节为单位；无选项时 IHL=5（20 字节） |
| DSCP / ECN | 8 bit | 区分服务与显式拥塞通知（教学实现按 TOS 字节处理） |
| Total Length | 16 bit | 首部 + 数据总长度（字节），教学实现限制 ≤ 65535 |
| Identification | 16 bit | 标识字段，用于分片重组 |
| Flags | 3 bit | DF（不分片，`0x2`）、MF（还有分片，`0x1`） |
| Fragment Offset | 13 bit | 片偏移，以 8 字节为单位 |
| TTL | 8 bit | 生存时间，每经一台路由器减 1；到 0 丢弃（防环） |
| Protocol | 8 bit | 上层协议：1=ICMP、6=TCP、17=UDP、47=GRE、50=ESP、51=AH、89=OSPF |
| Header Checksum | 16 bit | 仅覆盖 IPv4 首部的 RFC 1071 校验和 |
| Source Address | 32 bit | 源 IPv4 地址（全程不变，除非经过 NAT） |
| Destination Address | 32 bit | 目的 IPv4 地址（全程不变，除非经过 NAT） |

**校验和计算**：把首部按 16 位分组做反码求和，再取反；发送端填入校验和字段。接收端对包含校验和字段的整个首部再次计算，结果应为 0（`checksum(header) == 0`）。

## 2. UDP 首部（固定 8 字节）

| 字段 | 长度 | 说明 |
| --- | ---: | --- |
| Source Port | 16 bit | 源端口（0~65535） |
| Destination Port | 16 bit | 目的端口（如 DNS 53、DHCP 67/68） |
| Length | 16 bit | UDP 首部 + 数据总长度（最小 8） |
| Checksum | 16 bit | 覆盖伪首部 + UDP 首部 + 数据；IPv4 中为 0 表示未启用校验和，计算结果为 0 时写 `0xFFFF` |

**伪首部**：源 IP（4B）+ 目的 IP（4B）+ 保留 0（1B）+ 协议号（1B，UDP=17）+ UDP 长度（2B）。

## 3. TCP 首部（固定 20 字节，选项可扩展）与标志位

| 字段 | 长度 | 说明 |
| --- | ---: | --- |
| Source Port / Destination Port | 各 16 bit | 源端口、目的端口 |
| Sequence Number | 32 bit | 字节流序号（握手阶段为初始序号 ISN） |
| Acknowledgment Number | 32 bit | 期望收到的下一个序号（ACK 置位时有效） |
| Data Offset | 4 bit | 首部长度，以 4 字节为单位，最小 5 |
| Reserved | 3 bit | 保留位，置 0 |
| Flags | 9 bit（教学实现 6 bit） | URG、ACK、PSH、RST、SYN、FIN；实现中另保留 ECE/CWR/NS 位位置 |
| Window | 16 bit | 接收窗口大小（流量控制，单位字节） |
| Checksum | 16 bit | 覆盖伪首部（协议号 6）+ TCP 首部 + 数据 |
| Urgent Pointer | 16 bit | 紧急指针（URG 置位时有效） |

| 标志位 | 值 | 含义 |
| --- | ---: | --- |
| FIN | `0x01` | 请求释放连接 |
| SYN | `0x02` | 同步序号，建立连接 |
| RST | `0x04` | 复位连接 |
| PSH | `0x08` | 尽快交给应用层 |
| ACK | `0x10` | 确认号有效 |
| URG | `0x20` | 紧急指针有效 |

### 3.1 三次握手与四次挥手（`transport.py`）

| 阶段 | 方向 | 标志位 | seq | ack | 关键状态 |
| --- | --- | --- | ---: | ---: | --- |
| 握手 1 | 客户端 → 服务端 | SYN | ISN(c) | 0 | 客户端 `SYN_SENT` |
| 握手 2 | 服务端 → 客户端 | SYN+ACK | ISN(s) | ISN(c)+1 | 服务端 `SYN_RECEIVED` |
| 握手 3 | 客户端 → 服务端 | ACK | ISN(c)+1 | ISN(s)+1 | 双方 `ESTABLISHED` |
| 挥手 1 | 主动方 → 被动方 | FIN+ACK | c_seq | s_seq | 主动方 `FIN_WAIT_1` |
| 挥手 2 | 被动方 → 主动方 | ACK | s_seq | c_seq+1 | 被动方 `CLOSE_WAIT`，主动方 `FIN_WAIT_2` |
| 挥手 3 | 被动方 → 主动方 | FIN+ACK | s_seq | c_seq+1 | 被动方 `LAST_ACK` |
| 挥手 4 | 主动方 → 被动方 | ACK | c_seq+1 | s_seq+1 | 主动方 `TIME_WAIT`（2MSL），被动方 `CLOSED` |

### 3.2 TCP Reno 拥塞控制参数

| 参数/阶段 | 规则（单位 MSS） |
| --- | --- |
| 慢启动 `cwnd < ssthresh` | 每个 RTT `cwnd` 翻倍（教学实现封顶到 `ssthresh`） |
| 拥塞避免 `cwnd >= ssthresh` | 每个 RTT `cwnd + 1` |
| 超时丢包 | `ssthresh = max(cwnd // 2, 2)`，`cwnd = 1`，重新慢启动 |

示例（`ssthresh=8`、第 6 轮丢包）：`cwnd` 序列为 `1, 2, 4, 8, 9, 10, (丢包→1), 2, 4, 5, 6`。

## 4. Ethernet 帧与 ARP

| 字段 | 长度 | 说明 |
| --- | ---: | --- |
| Destination MAC | 6 字节 | 目的 MAC（本链路下一跳，逐跳变化） |
| Source MAC | 6 字节 | 源 MAC |
| EtherType | 2 字节 | `0x0800`=IPv4，`0x0806`=ARP，`0x86DD`=IPv6 |
| Payload | 46~1500 字节（标准 Ethernet） | 教学实现不强制最小帧长，直接承载 IPv4 分组 |
| FCS | 4 字节 | 帧校验序列（由网卡处理，教学实现未编码） |

**ARP 选择规则**：源主机比较目的 IP 与自身子网。目的 IP 在同一网段时，ARP 请求目的 IP 对应的 MAC；跨网段时，ARP 请求默认网关的 MAC，后续由路由器逐跳转发（每跳重新解封装/封装链路层帧）。

## 5. IPv4 地址、子网与 VLSM

| 项目 | 公式/范围 | 示例 |
| --- | --- | --- |
| 网络地址 | IP AND 子网掩码 | `192.168.10.25/26` → `192.168.10.0` |
| 广播地址 | 网络地址 OR 反掩码 | `192.168.10.63` |
| 可用主机范围 | 网络地址 +1 ~ 广播地址 −1 | `192.168.10.1` ~ `192.168.10.62` |
| 地址总数 | `2^(32 − prefix)` | `/26` → 64 |
| 可用主机数（/0~/30） | `2^(32 − prefix) − 2` | `/26` → 62 |
| /31（RFC 3021） | 点对点链路，2 个可用地址 | `10.0.0.0`、`10.0.0.1` |
| /32 | 主机路由，1 个地址 | `10.0.0.7/32` |
| 等分子网 | 前缀增加 `log2(count)`，`count` 为 2 的幂 | `/16` 分 4 个 → `/18` |
| VLSM | 按主机需求从大到小排序分配，子网起点按块大小对齐 | 100 台→/25，50 台→/26，20 台→/27，2 台→/30 |

**私有地址（RFC 1918）与特殊地址**

| 地址块 | 地址数量 | 用途 |
| --- | ---: | --- |
| `10.0.0.0/8` | 16,777,216 | 大型企业/数据中心私有网络 |
| `172.16.0.0/12` | 1,048,576 | 中型企业私有网络 |
| `192.168.0.0/16` | 65,536 | 家庭与小型办公网络 |
| `127.0.0.0/8` | 16,777,216 | 本机环回地址（如 127.0.0.1） |
| `169.254.0.0/16` | 65,536 | 链路本地地址（DHCP 失败时自动配置） |

## 6. 路由与最长前缀匹配

- 路由器对每个到达分组提取目的 IP，在所有匹配的路由中选择**前缀最长**的一条；前缀相同时选择 **metric 最小** 的一条。
- `0.0.0.0/0` 为默认路由，前缀最短，仅在没有更具体匹配时使用。
- 直连路由（`next_hop=None`）表示目的网络直接连接在出接口上，可直连交付。
- 每经过一台路由器 TTL 减 1；TTL 减到小于 0 时丢弃分组（`ttl_expired`）。
- 教学拓扑：`PC-A (192.168.10.10) → R1 → R2 → R3 → Server-B (192.168.30.20)`；R1 用默认路由，R2 用 `192.168.30.0/24` 具体路由，R3 直连交付。

## 7. 应用层：HTTP 与 DNS

| 项目 | 说明 |
| --- | --- |
| HTTP 请求行 | `方法 路径 HTTP/1.1`（如 `GET /index.html HTTP/1.1`） |
| 常见方法 | GET、POST、PUT、DELETE、HEAD |
| 常见首部 | `Host`（必需，HTTP/1.1）、`User-Agent`、`Connection`、`Content-Length`、`Content-Type` |
| 常见状态码 | 200 OK、301/302 重定向、400 错误请求、403 禁止、404 未找到、500 服务器内部错误 |
| DNS 作用 | 把域名解析为 IP 地址；常用记录类型 A（IPv4）、AAAA（IPv6）、CNAME（别名）、NS、MX |
| DNS 传输 | 默认 UDP 53 端口；响应过大或区域传送时使用 TCP 53 |
| CNAME 解析 | 遇到 CNAME 继续查询目标域名，直到得到 A 记录；需检测环路与最大深度 |

## 8. TCP 与 UDP 对比

| 对比项 | TCP | UDP |
| --- | --- | --- |
| 连接方式 | 面向连接（三次握手、四次挥手） | 无连接，直接发送 |
| 可靠性 | 确认、重传、排序、去重，可靠有序 | 尽力而为，不保证到达与顺序 |
| 首部开销 | 最小 20 字节 | 固定 8 字节 |
| 流量/拥塞控制 | 滑动窗口、慢启动、拥塞避免、快重传 | 无（由应用层处理） |
| 典型应用 | HTTP/HTTPS、SSH、SMTP、FTP | DNS 查询、DHCP、VoIP、视频直播、QUIC 底层 |

## 9. TCP 状态速查

`CLOSED`（无连接）→ `LISTEN`（服务端等待 SYN）→ `SYN_SENT` / `SYN_RECEIVED` → `ESTABLISHED`（已建立）→ `FIN_WAIT_1` / `FIN_WAIT_2` / `CLOSE_WAIT` / `LAST_ACK` → `TIME_WAIT`（等待 2MSL）→ `CLOSED`。

## 10. 与代码的对应关系

| 主题 | 代码文件 | 主要函数/类 |
| --- | --- | --- |
| 数据字典/术语 | `src/netlab/data.py` | `OSI_LAYERS`、`TCP_UDP_COMPARISON`、`TCP_STATES`、`PRIVATE_RANGES`、`GLOSSARY` |
| 子网与 VLSM | `src/netlab/subnet.py` | `parse_subnet`、`split_subnets`、`vlsm_allocate`、`same_subnet` |
| 封装与解析 | `src/netlab/packet.py` | `checksum`、`build_ipv4_packet`、`parse_ipv4_packet`、`build_udp_datagram`、`build_tcp_segment`、`encapsulate_udp_demo` |
| 路由与 ARP | `src/netlab/routing.py` | `RoutingTable.lookup`、`demo_topology`、`simulate_path`、`arp_target_for` |
| 传输层 | `src/netlab/transport.py` | `simulate_handshake`、`simulate_teardown`、`simulate_reno`、`sliding_window_snapshot` |
| 应用层 | `src/netlab/application.py` | `build_http_request`、`parse_http_request`、`resolve_dns` |
| 命令行/报告 | `src/netlab/cli.py`、`report.py` | `main`、`generate_dashboard` |
