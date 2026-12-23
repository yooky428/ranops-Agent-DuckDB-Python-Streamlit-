# NetLab：计算机网络基础教学与可视化工具

NetLab 是一个**以计算机网络基础知识为主、低技术门槛**的教学型项目：用纯 Python 标准库实现子网划分、数据包封装解析、路由转发、TCP 连接与拥塞控制、HTTP/DNS 演示，并生成一份自包含的可视化 HTML 报告。运行时**零第三方依赖**，适合网络入门学习、课堂演示和实验课作业。

> 本项目由原复杂的无线网络治理 / Agent 平台简化而来：移除了 Pandas、DuckDB、Streamlit、LLM、评测流水线等重组件，只保留计算机网络核心知识与最简单的 Python 代码。

---

## 1. 你将学到什么

| 网络知识点 | 对应功能 | 模块 | 命令 |
| --- | --- | --- | --- |
| OSI 七层 vs TCP/IP 五层、封装与解封装 | 分层模型表、每层 PDU/设备/协议 | `data.py` / `report.py` | `netlab report` |
| IPv4 地址、子网掩码、CIDR | 网络地址、广播地址、可用主机范围、/31 与 /32 特例 | `subnet.py` | `netlab subnet 192.168.10.25/26` |
| 等分子网与 VLSM | 子网划分、按主机需求变长分配 | `subnet.py` | `netlab split` / `netlab vlsm` |
| 数据封装与首部格式 | Ethernet / IPv4 / UDP / TCP 首部构建与解析 | `packet.py` | `netlab packet` |
| 校验和 | RFC 1071 反码求和、IPv4 首部校验、TCP/UDP 伪首部校验 | `packet.py` | `netlab packet` |
| 最长前缀匹配与路由转发 | 路由表、默认路由、metric、TTL、逐跳路径、环路检测 | `routing.py` | `netlab route` |
| ARP | 同网段解析目的 MAC，跨网段解析默认网关 MAC | `routing.py` | `netlab arp` |
| TCP 连接管理 | 三次握手、四次挥手、状态变化 | `transport.py` | `netlab tcp` |
| TCP 拥塞控制 | 慢启动、拥塞避免、超时丢包恢复（Reno 简化模型） | `transport.py` | `netlab tcp` |
| 应用层 | HTTP 请求/响应报文、DNS A/CNAME 解析 | `application.py` | `netlab http` / `netlab dns` |

---

## 2. 架构图与界面

![NetLab 架构图](docs/architecture.svg)

报告页面截图（由 `netlab report` 生成的 HTML 实际渲染）：

![NetLab 可视化报告截图](docs/screenshots/dashboard.png)

在线预览示例：[`docs/sample/netlab_dashboard.html`](docs/sample/netlab_dashboard.html)（单文件，无外部脚本/字体/CDN 依赖）。

---

## 3. 快速开始

环境要求：Python **3.11+**，运行时无第三方依赖。

```bash
cd project2

# 方式 A：直接运行（无需安装）
PYTHONPATH=src python -m netlab.cli --help
PYTHONPATH=src python -m netlab.cli subnet 192.168.10.25/26

# 方式 B：安装为命令（推荐）
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
netlab --help

# 生成可视化报告并用浏览器打开
netlab report --output reports/netlab_dashboard.html
```

也可以不安装直接从源码生成报告：

```bash
PYTHONPATH=src python -m netlab.cli report --output docs/sample/netlab_dashboard.html
```

---

## 4. 命令示例

所有命令都支持 `--json`，方便脚本处理或课程作业自动判分。

### 4.1 子网计算

```bash
$ netlab subnet 192.168.10.25/26
输入 CIDR : 192.168.10.25/26
网络地址  : 192.168.10.0/26
子网掩码  : 255.255.255.192（反掩码 0.0.0.63）
广播地址  : 192.168.10.63
可用主机  : 192.168.10.1 ~ 192.168.10.62（共 62 个）
地址总数  : 64；私有地址: 是
```

```bash
$ netlab split 10.0.0.0/16 --count 4
10.0.0.0/16 等分为 4 个子网：
  10.0.0.0/18    掩码 255.255.192.0  可用 10.0.0.1 ~ 10.0.63.254（16382 个）  广播 10.0.63.255
  10.0.64.0/18   掩码 255.255.192.0  可用 10.0.64.1 ~ 10.0.127.254（16382 个） 广播 10.0.127.255
  10.0.128.0/18  掩码 255.255.192.0  可用 10.0.128.1 ~ 10.0.191.254（16382 个）广播 10.0.191.255
  10.0.192.0/18  掩码 255.255.192.0  可用 10.0.192.1 ~ 10.0.255.254（16382 个）广播 10.0.255.255
```

```bash
$ netlab vlsm 192.168.10.0/24 --requests LAN-A:100,LAN-B:50,WAN:2
从 192.168.10.0/24 按需分配：
  LAN-A    需求  100 台 → 192.168.10.0/25    可用 192.168.10.1 ~ 192.168.10.126（126 个）
  LAN-B    需求   50 台 → 192.168.10.128/26  可用 192.168.10.129 ~ 192.168.10.190（62 个）
  WAN      需求    2 台 → 192.168.10.192/30  可用 192.168.10.193 ~ 192.168.10.194（2 个）
```

### 4.2 封装、校验和与解析

```bash
$ netlab packet --payload "DNS query example.com" --src-port 50000 --dst-port 53
封装完成，共 63 字节
  Ethernet : 00:11:22:33:44:55 → AA:BB:CC:DD:EE:FF  EtherType 0x0800
  IPv4     : 192.168.10.10 → 192.168.30.20  TTL 64  协议 UDP  首部校验 通过
  UDP      : 50000 → 53  长度 29  校验和 0x3E58  校验 通过
  载荷     : DNS query example.com
  十六进制 : ...
```

代码中可分别调用 `build_ipv4_packet` / `parse_ipv4_packet`、`build_udp_datagram` / `parse_udp_datagram`、`build_tcp_segment` / `parse_tcp_segment`、`build_ethernet_frame` / `parse_ethernet_frame`。若篡改任一校验和字段，解析结果中的 `checksum_valid` 会变为 `False`。

### 4.3 路由与 ARP

```bash
$ netlab route
PC-A → Server-B 经 3 台路由器送达（R1 → R2 → R3）。
  R1: 匹配 0.0.0.0/0 (前缀 /0) → 下一跳 R2，出接口 Gi0/1，TTL 64（默认路由）
  R2: 匹配 192.168.30.0/24 (前缀 /24) → 下一跳 R3，出接口 Gi0/1，TTL 63
  R3: 匹配 192.168.30.0/24 (前缀 /24) → 下一跳 direct，出接口 Gi0/1，TTL 62
ARP: 跨网段：对默认网关 IP 发起 ARP，由路由器逐跳转发
  ARP 目标 IP 192.168.10.1 → MAC AA:AA:AA:00:00:01
```

示例拓扑：`PC-A (192.168.10.10) -- R1 --(10.0.12.0/30)-- R2 --(10.0.23.0/30)-- R3 -- Server-B (192.168.30.20)`。`RoutingTable.lookup()` 按最长前缀匹配、同前缀选较小 metric；`simulate_path()` 支持直连交付、无路由、TTL 过期与路由环路检测。

### 4.4 TCP 握手、挥手与拥塞控制

```bash
$ netlab tcp --rounds 10 --loss-round 6
TCP 三次握手：
  1. client → server  SYN  seq=1000 ack=0  状态: SYN_SENT / LISTEN
  2. server → client  SYN+ACK  seq=5000 ack=1001  状态: SYN_SENT / SYN_RECEIVED
  3. client → server  ACK  seq=1001 ack=5001  状态: ESTABLISHED / ESTABLISHED
TCP 四次挥手：
  1. client → server  FIN+ACK ...  状态: FIN_WAIT_1 / ESTABLISHED
  ...
  4. client → server  ACK ...  状态: TIME_WAIT / CLOSED
TCP Reno 拥塞控制：
  第 1~5 轮：cwnd = 1, 2, 4, 8, 9（第 4 轮达到 ssthresh=8 后进入拥塞避免）
  第 6 轮：超时丢包，ssthresh 减半为 5，cwnd 重置为 1
  第 7~10 轮：cwnd = 1, 2, 4, 5, 6
```

### 4.5 DNS 与 HTTP

```bash
$ netlab dns www.example.com
DNS 解析 www.example.com（结果：a_record）
  1. 查询 www.example.com 的 A 记录 → CNAME example.com
  2. 查询 example.com 的 A 记录 → 93.184.216.34
最终地址：93.184.216.34

$ netlab http
GET /index.html HTTP/1.1
Host: www.example.com
User-Agent: NetLab/1.0
Connection: close

解析结果：GET /index.html HTTP/1.1，Host=www.example.com
```

### 4.6 生成可视化报告

```bash
netlab report --output reports/netlab_dashboard.html
netlab report --output reports/netlab_dashboard.html --json
```

报告为单个 HTML 文件，包含：分层模型表、子网与 VLSM 示例、UDP→IPv4→Ethernet 封装解析与十六进制帧、三跳路由路径、ARP 选择、TCP 握手/挥手与状态表、Reno 拥塞窗口 SVG 折线图、DNS/HTTP 示例、TCP vs UDP 对比与术语速查。

---

## 5. 项目结构

```text
project2/
├── README.md
├── pyproject.toml                 # 无运行时依赖；dev 依赖 pytest / ruff；注册 netlab 命令
├── .github/workflows/ci.yml       # GitHub Actions：ruff + pytest + 生成示例报告
├── src/netlab/
│   ├── subnet.py                  # CIDR 解析、等分子网、VLSM、同网段判断、二进制
│   ├── packet.py                  # Ethernet / IPv4 / UDP / TCP 封装解析与校验和
│   ├── routing.py                 # 路由表、最长前缀匹配、逐跳转发、ARP 选择
│   ├── transport.py               # TCP 握手/挥手、Reno 拥塞控制、滑动窗口快照
│   ├── application.py             # HTTP 请求/响应、DNS A/CNAME 解析
│   ├── data.py                    # OSI/TCP-IP、TCP vs UDP、TCP 状态、私有地址、术语
│   ├── report.py                  # 自包含 HTML 可视化报告与内联 SVG 图表
│   └── cli.py                     # argparse 命令行入口
├── tests/                         # 29 个 pytest 单元测试
│   ├── test_subnet.py
│   ├── test_packet.py
│   ├── test_routing.py
│   ├── test_transport.py
│   ├── test_application.py
│   └── test_report_cli.py
└── docs/
    ├── architecture.svg           # 架构图
    ├── PROTOCOL_REFERENCE.md      # 数据字典：协议字段、公式与命令对应关系
    ├── screenshots/dashboard.png  # 可视化报告实拍截图
    └── sample/netlab_dashboard.html  # 示例报告（可直接用浏览器打开）
```

模块依赖方向：`data / subnet / packet / routing / transport / application → cli / report`，无循环依赖。

---

## 6. 测试与质量检查

```bash
pip install -e ".[dev]"
ruff check src tests
pytest -q
```

本次交付验证结果：

- `pytest -q`：**29 passed**
- `ruff check src tests`：**All checks passed**
- GitHub Actions 在 Python 3.11 与 3.12 上执行同样检查，并生成示例报告。

测试重点：

- 子网：`/24`、`/26`、`/30`、`/31`、`/32`、`/0`、非法输入、等分子网、VLSM 对齐与空间不足、同网段判断；
- 封装：校验和自校验、IPv4/UDP/TCP/Ethernet 往返解析、首部篡改检测、非法输入；
- 路由：最长前缀匹配、metric 平局、三跳路径、直连交付、ARP 同网段/跨网段、无路由、TTL 过期、路由环路；
- 传输层：三次握手序号与状态、四次挥手、Reno 窗口序列、滑动窗口快照；
- 应用层：HTTP 构建/解析、DNS CNAME 链、NXDOMAIN、CNAME 环、最大深度；
- 报告/CLI：7 个章节、自包含（无外链/无脚本）、全部子命令 JSON 输出与错误退出码。

---

## 7. 数据字典与术语

见 [`docs/PROTOCOL_REFERENCE.md`](docs/PROTOCOL_REFERENCE.md)，包含：

- IPv4 首部字段、TCP 首部字段与标志位、UDP 首部、Ethernet 帧字段；
- IPv4 地址/子网/VLSM 公式与私有地址表；
- TCP 三次握手/四次挥手状态表、Reno 拥塞控制规则；
- 路由与最长前缀匹配、ARP 规则；
- HTTP 方法/首部/状态码与 DNS 记录类型；
- 每个主题对应的源码文件与函数。

---

## 8. 简化边界（教学模型，不是完整协议栈）

1. **仅 IPv4**：未实现 IPv6、NAT、VLAN、MPLS、组播与 IP 分片重组（首部保留分片字段解析）。
2. **静态路由**：没有动态路由协议（OSPF/BGP）报文交互与收敛过程，只演示路由表查找与逐跳转发。
3. **TCP 为教学简化模型**：握手/挥手演示序号与状态变化；Reno 模型只包含慢启动、拥塞避免与超时恢复，不包含快重传/快恢复、SACK、时间戳选项和真实定时器。
4. **报文为字节级构造**：Ethernet 帧未添加前导码与 FCS；TCP 选项与窗口缩放未实现；HTTP/DNS 为文本/记录表演示，不发起真实网络请求。
5. **不抓取真实流量**：没有原始套接字、抓包或内核协议栈交互；所有示例均为确定性、可重复的计算结果。
