"""传输层基础：TCP 连接建立/释放、拥塞控制（慢启动 / 拥塞避免 / 超时恢复）。"""

from __future__ import annotations

from typing import Any


def simulate_handshake(client_isn: int = 1000, server_isn: int = 5000, client_port: int = 50000, server_port: int = 80) -> dict[str, Any]:
    """TCP 三次握手：SYN → SYN+ACK → ACK。"""
    cport, sport = client_port, server_port
    steps = [
        {"step": 1, "from": "client", "to": "server", "src_port": cport, "dst_port": sport, "flags": ["SYN"],
         "seq": client_isn, "ack": 0, "client_state": "SYN_SENT", "server_state": "LISTEN",
         "note": "客户端选择初始序号 ISN(c)，请求建立连接"},
        {"step": 2, "from": "server", "to": "client", "src_port": sport, "dst_port": cport, "flags": ["SYN", "ACK"],
         "seq": server_isn, "ack": client_isn + 1, "client_state": "SYN_SENT", "server_state": "SYN_RECEIVED",
         "note": "服务端确认客户端 SYN（ack = ISN(c)+1），并发送自己的 ISN(s)"},
        {"step": 3, "from": "client", "to": "server", "src_port": cport, "dst_port": sport, "flags": ["ACK"],
         "seq": client_isn + 1, "ack": server_isn + 1, "client_state": "ESTABLISHED", "server_state": "ESTABLISHED",
         "note": "客户端确认服务端 SYN，双方进入 ESTABLISHED，可以开始发送数据"},
    ]
    return {
        "steps": steps,
        "final_state": "ESTABLISHED",
        "client_next_seq": client_isn + 1,
        "server_next_seq": server_isn + 1,
        "summary": "三次握手完成：SYN → SYN+ACK → ACK，双方同步初始序号并进入 ESTABLISHED。",
    }


def simulate_teardown(client_seq: int = 1001, server_seq: int = 5001, client_port: int = 50000, server_port: int = 80) -> dict[str, Any]:
    """TCP 四次挥手：FIN → ACK → FIN → ACK（简化教学模型）。"""
    cport, sport = client_port, server_port
    steps = [
        {"step": 1, "from": "client", "to": "server", "src_port": cport, "dst_port": sport, "flags": ["FIN", "ACK"],
         "seq": client_seq, "ack": server_seq, "client_state": "FIN_WAIT_1", "server_state": "ESTABLISHED",
         "note": "客户端没有数据要发送，请求关闭客户端到服务端方向"},
        {"step": 2, "from": "server", "to": "client", "src_port": sport, "dst_port": cport, "flags": ["ACK"],
         "seq": server_seq, "ack": client_seq + 1, "client_state": "FIN_WAIT_2", "server_state": "CLOSE_WAIT",
         "note": "服务端确认 FIN；此时连接处于半关闭，服务端仍可发送剩余数据"},
        {"step": 3, "from": "server", "to": "client", "src_port": sport, "dst_port": cport, "flags": ["FIN", "ACK"],
         "seq": server_seq, "ack": client_seq + 1, "client_state": "FIN_WAIT_2", "server_state": "LAST_ACK",
         "note": "服务端数据发送完毕，请求关闭服务端到客户端方向"},
        {"step": 4, "from": "client", "to": "server", "src_port": cport, "dst_port": sport, "flags": ["ACK"],
         "seq": client_seq + 1, "ack": server_seq + 1, "client_state": "TIME_WAIT", "server_state": "CLOSED",
         "note": "客户端确认 FIN，进入 TIME_WAIT（等待 2MSL），服务端关闭"},
    ]
    return {
        "steps": steps,
        "final_state": "CLOSED",
        "summary": "四次挥手完成：FIN → ACK → FIN → ACK，主动关闭方在 TIME_WAIT 等待 2MSL 后关闭。",
    }


def simulate_reno(
    *, rounds: int = 10, initial_cwnd: int = 1, ssthresh: int = 8, loss_round: int | None = 6
) -> dict[str, Any]:
    """TCP Reno 简化拥塞控制（单位 MSS）：
    - cwnd < ssthresh：慢启动，每轮 cwnd 翻倍；
    - cwnd >= ssthresh：拥塞避免，每轮 cwnd + 1；
    - 发生超时丢包：ssthresh = max(cwnd // 2, 2)，cwnd 重置为 1，重新慢启动。
    """
    if rounds < 1 or initial_cwnd < 1 or ssthresh < 1:
        raise ValueError("rounds、initial_cwnd、ssthresh 必须 >= 1")
    cwnd = initial_cwnd
    history: list[dict[str, Any]] = []
    for r in range(1, rounds + 1):
        phase = "slow_start" if cwnd < ssthresh else "congestion_avoidance"
        if loss_round is not None and r == loss_round:
            old_cwnd = cwnd
            ssthresh = max(cwnd // 2, 2)
            cwnd = 1
            history.append({"round": r, "phase": phase, "cwnd": old_cwnd, "ssthresh": ssthresh, "event": "timeout_loss",
                            "next_cwnd": cwnd})
            continue
        old_cwnd = cwnd
        if cwnd < ssthresh:
            cwnd = min(cwnd * 2, max(ssthresh, cwnd + 1))
        else:
            cwnd = cwnd + 1
        history.append({"round": r, "phase": phase, "cwnd": old_cwnd, "ssthresh": ssthresh, "event": "acked", "next_cwnd": cwnd})
    return {
        "unit": "MSS",
        "initial_cwnd": initial_cwnd,
        "initial_ssthresh": ssthresh,
        "loss_round": loss_round,
        "history": history,
        "final_cwnd": cwnd,
        "summary": (
            f"共模拟 {rounds} 轮：慢启动阶段 cwnd 每轮翻倍，达到 ssthresh 后进入拥塞避免（每轮 +1）；"
            + (f"第 {loss_round} 轮发生超时丢包后 ssthresh 减半、cwnd 重置为 1。" if loss_round else "未注入丢包。")
        ),
    }


def sliding_window_snapshot(next_seq: int, acked: int, total_packets: int, window_size: int) -> dict[str, Any]:
    """给出某一时刻发送窗口的可发送/在途/已确认分组示意（序号从 1 开始）。"""
    if not (1 <= acked <= next_seq <= total_packets + 1) or window_size < 1:
        raise ValueError("参数需满足 1 <= acked <= next_seq <= total+1 且 window_size >= 1")
    window_end = min(acked + window_size - 1, total_packets)
    in_flight = list(range(acked, next_seq))
    usable = max(window_end - next_seq + 1, 0)
    sendable = list(range(next_seq, next_seq + usable))
    return {
        "acked": list(range(1, acked)),
        "in_flight": in_flight,
        "sendable": sendable,
        "window_range": [acked, window_end],
        "window_size": window_size,
        "explanation": f"窗口 [acked={acked}, acked+W-1={window_end}]：在途 {len(in_flight)} 个，还可发送 {len(sendable)} 个。",
    }
