#!/usr/bin/env python3
"""Analyse one run of ``demo.sh``.

Inputs (written by the demo into one directory):

* ``ping.log``     UT -> server ICMP, 100 ms interval, timestamped
* ``pong.log``     UT -> server raw TCP PING/PONG, 100 ms interval
* ``telnet.out``   bidirectional telnet transcript (ACK MSG<n> / ACK TOKEN<k>)
* ``windows.tsv``  one row per handover: index, target satellite, t0, t1
* ``s1.log`` ...   ICMP echo requests on each satellite's access link

Exit code 0 means the run met the bar for its mode.  ``MODE=counterexample``
inverts the window expectation: there the point is to *observe* loss after the
old satellite withdraws before the UT switches.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime
from pathlib import Path

MAX_LOSS_PACKETS = 2          # normal mode, per handover
MAX_RECOVERY_SECONDS = 0.6    # normal mode
PONG_TIMEOUT_MS = 1000        # every PING must be answered within 1 s
WINDOW_MARGIN = 0.2           # capture margin around a window
LOG_MARGIN = 0.5              # added after the UT's "switched" line


def ping_successes(path: Path):
    out = []
    if not path.exists():
        return out
    for line in path.read_text(errors="replace").splitlines():
        match = re.match(r"\[(\d+\.\d+)\].*icmp_seq=(\d+)", line)
        if match:
            out.append((float(match.group(1)), int(match.group(2))))
    return out


def pong_results(path: Path):
    """[(timestamp, seq, status, rtt_ms)] from the raw TCP client."""
    out = []
    if not path.exists():
        return out
    for line in path.read_text(errors="replace").splitlines():
        parts = line.split()
        if len(parts) >= 4:
            try:
                out.append((float(parts[0]), int(parts[1]), parts[2], float(parts[3])))
            except ValueError:
                continue
    return out


def windows_from_logs(directory: Path, margin: float = LOG_MARGIN):
    """Derive handover windows from the UT agent log.

    The scripted M0 demo measured t0/t1 around two shell commands.  Here the
    boundaries come from the protocol itself: ``prepare_sent`` starts the
    window, ``switched`` ends it (plus a margin for in-flight replies).  That
    makes the M1 numbers comparable with M0 without timing the shell.
    """
    starts: dict[str, float] = {}
    ends: dict[str, float] = {}
    targets: dict[str, str] = {}
    path = directory / "ut.log"
    if not path.exists():
        return []
    for line in path.read_text(errors="replace").splitlines():
        # `docker compose logs` prefixes every line with "container  | ".
        if "|" in line:
            line = line.split("|", 1)[1]
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            moment = datetime.fromisoformat(parts[0]).timestamp()
        except ValueError:
            continue
        handover, event = parts[3], parts[4]
        if event == "prepare_sent":
            starts[handover] = moment
            for token in parts[5:]:
                if token.startswith("target="):
                    targets[handover] = token.split("=", 1)[1]
        elif event == "switched":
            ends[handover] = moment

    rows = []
    for index, (handover, start) in enumerate(
            sorted(starts.items(), key=lambda item: item[1]), 1):
        if handover not in ends:
            continue
        rows.append({"index": index, "target": targets.get(handover, "?"),
                     "t0": start, "t1": ends[handover] + margin})
    return rows


def windows(path: Path):
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) == 4:
            rows.append({"index": int(parts[0]), "target": parts[1],
                         "t0": float(parts[2]), "t1": float(parts[3])})
    return rows


def acks(path: Path, kind: str):
    if not path.exists():
        return []
    text = path.read_text(errors="replace").replace("\r", "")
    return [int(value) for value in re.findall(r"ACK " + kind + r"(\d+)", text)]


def loss_in_window(successes, t0: float, t1: float):
    before = [seq for (ts, seq) in successes if ts <= t0]
    after = [seq for (ts, seq) in successes if ts >= t1]
    if not before or not after:
        return None
    low, high = max(before), min(after)
    answered = [seq for (ts, seq) in successes if low < seq < high]
    return max(0, (high - low - 1) - len(answered))


def recovery_seconds(successes, t1: float):
    for ts, _seq in successes:
        if ts >= t1:
            return ts - t1
    return None


def satellite_window_counts(directory: Path, t0: float, t1: float):
    counts = {}
    for satellite in ("s1", "s2", "s3"):
        path = directory / "{}.log".format(satellite)
        count = 0
        if path.exists():
            for line in path.read_text(errors="replace").splitlines():
                match = re.match(r"(\d+\.\d+)\s", line)
                if match and "echo request" in line:
                    stamp = float(match.group(1))
                    if t0 - WINDOW_MARGIN <= stamp <= t1 + WINDOW_MARGIN:
                        count += 1
        counts[satellite] = count
    return counts


def window_pong(pongs, t0: float, t1: float):
    """(failures, worst_rtt_ms) for PINGs sent around the switch."""
    in_window = [p for p in pongs if t0 - WINDOW_MARGIN <= p[0] <= t1 + WINDOW_MARGIN]
    failures = sum(1 for _t, _s, status, _r in in_window if status != "OK")
    worst = max([rtt for _t, _s, _status, rtt in in_window], default=0.0)
    return failures, worst


def main() -> int:
    parser = argparse.ArgumentParser(description="analyse one demo run")
    parser.add_argument("directory", nargs="?", default="/tmp/ut-report")
    parser.add_argument("--mode", default=os.environ.get("MODE", "normal"),
                        choices=["normal", "counterexample", "log-driven"],
                        help="log-driven derives the switch windows from the UT agent log")
    args = parser.parse_args()

    directory = Path(args.directory)
    mode = args.mode
    counterexample = mode == "counterexample"

    successes = ping_successes(directory / "ping.log")
    pongs = pong_results(directory / "pong.log")
    if mode == "log-driven":
        rows = windows_from_logs(directory)
    else:
        rows = windows(directory / "windows.tsv")
    msg_acks = acks(directory / "telnet.out", "MSG")
    token_acks = acks(directory / "telnet.out", "TOKEN")

    # ---------------------------------------------------------------- telnet
    print("=" * 78)
    print("A. 双向 telnet 会话（应用层，含切换时刻的 TOKEN 交互）")
    print("=" * 78)
    sent = max(msg_acks) + 1 if msg_acks else 0
    missing = sorted(set(range(sent)) - set(msg_acks)) if msg_acks else []
    print("  UT 发出 MSG: {} 条；服务器回显 ACK: {} 条；缺失: {}".format(
        sent, len(msg_acks), missing if missing else "无"))
    print("  切换次数: {}；注入 TOKEN: {}；收到 ACK: {}".format(
        len(rows), len(rows), len(token_acks)))

    # ------------------------------------------------------------- raw TCP
    print()
    print("=" * 78)
    print("B. 裸 TCP 往返（每 100ms 一个 PING，要求 1 秒内收到 PONG）")
    print("=" * 78)
    ok = [p for p in pongs if p[2] == "OK"]
    bad = [p for p in pongs if p[2] != "OK"]
    rtts = [r for _t, _s, _st, r in ok]
    print("  PING 总数: {}；成功: {}；超时/异常: {}".format(len(pongs), len(ok), len(bad)))
    if rtts:
        print("  往返时延: 最小 {:.1f} ms / 平均 {:.1f} ms / 最大 {:.1f} ms".format(
            min(rtts), sum(rtts) / len(rtts), max(rtts)))
    if len(pongs) < 50:
        print("  \033[1;33m注意：PING 样本过少，检查 ping_client.pl 是否启动\033[0m")

    # -------------------------------------------------------------- windows
    print()
    print("=" * 78)
    print("C. 切换窗口（ICMP 丢包 + TCP 往返超时）")
    print("=" * 78)
    print("  {:<3} {:<4} {:>6} {:>8} {:>9} {:>8} {:>14}  {}".format(
        "#", "目标", "时长(s)", "丢包", "速率(/s)", "恢复(ms)", "窗口报文 s1/s2/s3", "判定"))

    failures = []
    for row in rows:
        lost = loss_in_window(successes, row["t0"], row["t1"])
        recovery = recovery_seconds(successes, row["t1"])
        failures_pong, worst_rtt = window_pong(pongs, row["t0"], row["t1"])
        counts = satellite_window_counts(directory, row["t0"], row["t1"])
        duration = row["t1"] - row["t0"]
        rate = (lost / duration) if (lost is not None and duration > 0) else None

        if counterexample:
            # Expected: the withdrawal happens first, so both layers must show damage.
            ok_window = (lost is not None and lost >= 3) or failures_pong >= 1
        else:
            ok_window = (lost is not None and lost <= MAX_LOSS_PACKETS
                         and failures_pong == 0
                         and recovery is not None and recovery <= MAX_RECOVERY_SECONDS)
        if not ok_window:
            failures.append(row["index"])
        print("  {:<3} {:<4} {:>6} {:>8} {:>9} {:>8} {:>14}  {}".format(
            row["index"], row["target"],
            "{:.2f}".format(duration),
            "?" if lost is None else lost,
            "?" if rate is None else "{:.0f}".format(rate),
            "?" if recovery is None else "{:.0f}".format(recovery * 1000),
            "{}/{}/{}".format(counts["s1"], counts["s2"], counts["s3"]),
            "符合预期" if ok_window else "不符合预期"))

    print()
    if not rows:
        print("没有切换记录：请先运行 demo.sh")
        return 2

    continuity_ok = bool(msg_acks) and not missing
    interactive_ok = len(token_acks) == len(rows)
    pong_ok = bool(pongs) and not bad

    if counterexample:
        observed = bool(failures) is False
        print("  反例模式：要求至少一个窗口出现丢包或超时（证明旧星提前撤销会造成黑洞）")
        print("  观测结果: {}".format("出现丢包" if not failures else "未出现丢包"))
        verdict = continuity_ok and interactive_ok and not failures
    else:
        print("  判据: 丢包 <= {}，恢复 <= {:.0f} ms，窗口内 PONG 无超时".format(
            MAX_LOSS_PACKETS, MAX_RECOVERY_SECONDS * 1000))
        print("  双向连续性: {}；切换窗口: {}；裸 TCP 往返: {}".format(
            "通过" if continuity_ok else "失败",
            "通过" if not failures else "失败",
            "通过" if pong_ok else "失败"))
        verdict = continuity_ok and interactive_ok and not failures and pong_ok

    print()
    print("== {} ==".format("通过" if verdict else "失败"))
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
