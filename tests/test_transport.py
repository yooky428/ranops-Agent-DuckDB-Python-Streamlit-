from __future__ import annotations

import pytest

from netlab.transport import simulate_handshake, simulate_reno, simulate_teardown, sliding_window_snapshot


def test_three_way_handshake() -> None:
    hs = simulate_handshake(client_isn=1000, server_isn=5000)
    steps = hs["steps"]
    assert len(steps) == 3
    assert steps[0]["flags"] == ["SYN"] and steps[0]["seq"] == 1000 and steps[0]["ack"] == 0
    assert steps[1]["flags"] == ["SYN", "ACK"] and steps[1]["seq"] == 5000 and steps[1]["ack"] == 1001
    assert steps[2]["flags"] == ["ACK"] and steps[2]["seq"] == 1001 and steps[2]["ack"] == 5001
    assert steps[0]["client_state"] == "SYN_SENT" and steps[1]["server_state"] == "SYN_RECEIVED"
    assert steps[2]["client_state"] == steps[2]["server_state"] == "ESTABLISHED"
    assert hs["final_state"] == "ESTABLISHED"
    assert hs["client_next_seq"] == 1001 and hs["server_next_seq"] == 5001


def test_four_way_teardown() -> None:
    td = simulate_teardown(client_seq=1001, server_seq=5001)
    steps = td["steps"]
    assert len(steps) == 4
    assert steps[0]["flags"] == ["FIN", "ACK"] and steps[0]["client_state"] == "FIN_WAIT_1"
    assert steps[1]["flags"] == ["ACK"] and steps[1]["server_state"] == "CLOSE_WAIT" and steps[1]["client_state"] == "FIN_WAIT_2"
    assert steps[2]["flags"] == ["FIN", "ACK"] and steps[2]["server_state"] == "LAST_ACK"
    assert steps[3]["flags"] == ["ACK"] and steps[3]["client_state"] == "TIME_WAIT" and steps[3]["server_state"] == "CLOSED"
    assert steps[1]["ack"] == 1002 and steps[3]["ack"] == 5002
    assert td["final_state"] == "CLOSED"


def test_reno_congestion_control() -> None:
    result = simulate_reno(rounds=10, initial_cwnd=1, ssthresh=8, loss_round=6)
    history = result["history"]
    assert [h["cwnd"] for h in history] == [1, 2, 4, 8, 9, 10, 1, 2, 4, 5]
    assert history[0]["phase"] == "slow_start" and history[2]["phase"] == "slow_start"
    assert history[3]["phase"] == "congestion_avoidance"  # cwnd == ssthresh 时进入拥塞避免
    assert history[5]["event"] == "timeout_loss" and history[5]["ssthresh"] == 5 and history[5]["next_cwnd"] == 1
    assert history[6]["phase"] == "slow_start" and history[6]["cwnd"] == 1
    assert history[6]["next_cwnd"] == 2 and history[7]["next_cwnd"] == 4
    assert history[8]["next_cwnd"] == 5 and history[9]["next_cwnd"] == 6  # 第 9 轮达到 ssthresh=5，第 10 轮进入拥塞避免
    assert result["final_cwnd"] == 6
    with pytest.raises(ValueError):
        simulate_reno(rounds=0)


def test_reno_without_loss_and_sliding_window() -> None:
    no_loss = simulate_reno(rounds=6, initial_cwnd=1, ssthresh=8, loss_round=None)
    assert [h["cwnd"] for h in no_loss["history"]] == [1, 2, 4, 8, 9, 10]
    assert all(h["event"] == "acked" for h in no_loss["history"])

    snap = sliding_window_snapshot(next_seq=6, acked=4, total_packets=10, window_size=4)
    assert snap["acked"] == [1, 2, 3]
    assert snap["in_flight"] == [4, 5]  # 已发送未确认
    assert snap["sendable"] == [6, 7]  # 窗口 [4,7]，还可发送 6、7
    assert snap["window_range"] == [4, 7]
    with pytest.raises(ValueError):
        sliding_window_snapshot(next_seq=3, acked=5, total_packets=10, window_size=4)
