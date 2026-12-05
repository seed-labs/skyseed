#!/bin/sh
# UT 切换卫星时的两个判据：
#   A. 双向 telnet 会话（应用层）：每 400ms 一行 MSG，服务器回显 ACK；
#   B. 裸 TCP 往返（无 telnet 协商）：每 100ms 一个 PING，服务器回 PONG。
#
# 用法：
#   sh demo.sh                       # 正常切换 5 次
#   ORDER=gs-first sh demo.sh        # 先改 GS 的标签
#   MODE=counterexample sh demo.sh   # 反例：旧星在 UT 切换前就撤销交付
#
# 前置：docker compose -p ut up -d，7 个容器运行中。

set -u

PROJECT=${PROJECT:-ut}
ORDER=${ORDER:-ut-first}
MODE=${MODE:-normal}
PY=${PYTHON:-python3}
HERE=$(cd -- "$(dirname -- "$0")" && pwd)
OUT=${OUT:-/tmp/ut-report}
UT_SERVICE=hnode_2_ut1
SERVER=10.10.0.10
ECHO_PORT=9000

dc() { docker compose -p "$PROJECT" exec -T "$@"; }

# M0 用 ip route 直接改数据面；M1 的三个 agent 同时在维护交付路由和标签。
# 两者混跑会互相覆盖——实测单窗口丢 250 个包——所以默认拒绝启动。
AGENT_NODES="hnode_2_ut1 rnode_2_gs rnode_2_s1 rnode_2_s2 rnode_2_s3"

# 只检查 argv 的前两项（可执行文件 + 脚本路径）。
# 直接匹配整条 cmdline 会连"命令行里提到 agent 路径"的 shell 一起匹配上——
# 包括这条检测命令自己，于是永远判定为"有 agent"，还可能误杀 PID 1。
AGENT_SCAN='for p in /proc/[0-9]*; do pid=${p#/proc/}; [ "$pid" = 1 ] && continue; [ "$pid" = "$$" ] && continue; case "$(tr "\0" "\n" < "$p/cmdline" 2>/dev/null | head -n 2)" in *agents/ut_client.py*|*agents/sat_agent.py*|*agents/gs_service.py*) echo "$pid";; esac; done'

agents_alive() {
    for node in $AGENT_NODES; do
        [ -n "$(dc "$node" sh -c "$AGENT_SCAN" 2>/dev/null)" ] && printf '%s ' "$node"
    done
}

# 采样进程必须活过 docker exec 的会话：不脱离会话时它们会被一起回收，
# 表现为窗口里 "?" 或 0 样本。
wait_lines() {   # <file> <min-lines>
    _n=0
    while [ "$_n" -lt 50 ]; do
        _lines=$(dc "$UT_SERVICE" sh -c "wc -l < $1" 2>/dev/null | tr -dc '0-9')
        [ -n "$_lines" ] && [ "$_lines" -ge "$2" ] && return 0
        _n=$((_n + 1)); sleep 0.2
    done
    return 1
}

wait_ack() {     # 等 telnet 会话真的收到回显，而不是固定 sleep
    _n=0
    while [ "$_n" -lt 50 ]; do
        dc "$UT_SERVICE" sh -c 'grep -q "ACK MSG" /tmp/tout' 2>/dev/null && return 0
        _n=$((_n + 1)); sleep 0.2
    done
    return 1
}

satellite_iface() {
    case "$1" in
        s1) echo access1 ;;
        s2) echo access2 ;;
        s3) echo access3 ;;
    esac
}

rm -rf "$OUT"; mkdir -p "$OUT"

step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }

step "① 环境检查（模式: $MODE，顺序: $ORDER）"
count=$(docker ps -q | wc -l)
printf '运行中的容器: %s\n' "$count"
[ "$count" -ge 7 ] || { echo "容器不足，请先 docker compose -p $PROJECT up -d"; exit 1; }

alive=$(agents_alive)
if [ -n "$alive" ]; then
    printf '检测到 M1 agent 仍在运行: %s\n' "$alive"
    case "${M0_AGENTS:-refuse}" in
        stop)
            printf 'M0_AGENTS=stop：停掉 agent，把数据面交给本脚本\n'
            for node in $AGENT_NODES; do
                dc "$node" sh -c "for pid in \$($AGENT_SCAN); do kill \"\$pid\" 2>/dev/null; done; true"
            done
            sleep 2
            alive=$(agents_alive)
            [ -z "$alive" ] || { echo "agent 停不掉: $alive"; exit 1; }
            printf '本次运行结束后用 docker compose -p %s restart 恢复 M1\n' "$PROJECT"
            ;;
        *)
            cat <<'EOF'
拒绝运行：M0 的脚本切换会和 M1 agent 抢数据面，实测会造成整窗口丢包。

  · 想跑协议驱动切换（M1）：sh demo_m1.sh
  · 坚持跑本次脚本切换（M0）：M0_AGENTS=stop sh demo.sh

M0_AGENTS=stop 会杀掉 UT/GS/卫星上的 agent 进程；跑完用
  docker compose -p ut restart
恢复 M1 部署。
EOF
            exit 1
            ;;
    esac
fi

printf 'UT 业务地址: '; dc "$UT_SERVICE" sh -c 'ip -o -4 addr show svc | awk "{print \$4}"'

# 复位到 s1，让每次运行从同一个初态开始（上一次运行可能停在别的卫星上）。
printf '复位到 s1 ...\n'
"$PY" "$HERE/handover_cli.py" --to s1 --order "$ORDER" > /tmp/reset.sh
sh /tmp/reset.sh
sleep 2
printf '   当前默认路由: '; dc "$UT_SERVICE" sh -c 'ip route show default' | head -n 1

###############################################################################
step "② 启动两条采集流"
# A. 应用层：每 100ms 一个裸 TCP PING/PONG（计数足够覆盖整轮演示，收尾时统一 kill）
dc "$UT_SERVICE" sh -c \
    "rm -f /tmp/pong.log; nohup setsid perl /opt/ut/ping_client.pl $SERVER $ECHO_PORT 0.1 3000 /tmp/pong.log >/dev/null 2>&1 </dev/null &"
# B. 网络层：每 100ms 一次 ICMP，用于窗口丢包统计
dc "$UT_SERVICE" sh -c 'rm -f /tmp/ping.log; nohup setsid ping -i 0.1 -D -W 1 10.10.0.10 > /tmp/ping.log 2>&1 </dev/null &'
for satellite in s1 s2 s3; do
    iface=$(satellite_iface "$satellite")
    docker compose -p "$PROJECT" exec -T "rnode_2_$satellite" sh -c \
        "pkill tcpdump 2>/dev/null; nohup setsid tcpdump -i $iface -tt -n -l icmp > /tmp/cap.log 2>/dev/null </dev/null &"
done
sleep 1
# 没有样本就没有窗口判据：等采集真的起来再往下走，而不是睡固定秒数。
wait_lines /tmp/ping.log 10 || { echo "ICMP 采集未启动（/tmp/ping.log），检查 iputils-ping"; exit 1; }
wait_lines /tmp/pong.log 10 || { echo "TCP 采集未启动（/tmp/pong.log），检查 perl 与 echo_server"; exit 1; }
printf '   采集就绪: ICMP %s 条, TCP %s 条\n' \
    "$(dc "$UT_SERVICE" sh -c 'wc -l < /tmp/ping.log' | tr -dc '0-9')" \
    "$(dc "$UT_SERVICE" sh -c 'wc -l < /tmp/pong.log' | tr -dc '0-9')"

###############################################################################
step "③ 建立双向 telnet 会话（服务器把每行回显成 ACK）"
dc "$UT_SERVICE" sh -c 'nohup setsid sh /etc/ut/telnet.sh >/dev/null 2>&1 </dev/null &'
wait_ack || { echo "telnet 会话未建立（/tmp/tout），检查 busybox telnetd 与 /etc/ut/telnet.sh"; exit 1; }
printf '会话开头:\n'
dc "$UT_SERVICE" sh -c 'head -n 8 /tmp/tout | tr -d "\r"' 2>/dev/null | tail -n 4

###############################################################################
if [ "$MODE" = "counterexample" ]; then
    step "④ 反例：旧卫星在 UT 切换之前撤销交付，GRACE 未生效"
    old_satellite=s1
    old_label=$("$PY" "$HERE/handover_cli.py" --show-labels | awk '$1 == "s1" {print $2}')
    printf '撤销 s1 上标签 %s 的交付路由，等待 1.0s（模拟 GRACE 已到期，但 UT 还没切）\n' "$old_label"
    t0=$(date +%s.%N)
    dc "$UT_SERVICE" sh -c "echo TOKEN1 > /tmp/tin" 2>/dev/null || true
    dc rnode_2_s1 sh -c "ip -f mpls route del $old_label" || true
    sleep 1
    printf 'UT 仍在 access1 上发包，但下行已无交付 → 观察丢包\n'
    printf '现在才执行切换（s1 -> s2）\n'
    "$PY" "$HERE/handover_cli.py" --to s2 --order "$ORDER" > /tmp/handover.sh
    sh /tmp/handover.sh
    t1=$(date +%s.%N)
    printf '%s %s %s %s\n' 1 s2 "$t0" "$t1" >> "$OUT/windows.tsv"
    # 恢复 s1 的交付，便于后续复跑
    dc rnode_2_s1 sh -c "ip -f mpls route replace $old_label via inet 172.31.0.2 dev access1" || true
    sleep 8
else
    step "④ 逐次切换 5 次，每次注入一个 TOKEN"
    index=1
    for satellite in s2 s3 s1 s2 s3; do
        t0=$(date +%s.%N)
        dc "$UT_SERVICE" sh -c "echo TOKEN$index > /tmp/tin" 2>/dev/null || true

        printf '\n--> #%s %s\n' "$index" "$satellite"
        "$PY" "$HERE/handover_cli.py" --to "$satellite" --order "$ORDER" --explain > /tmp/handover.sh
        grep '^#' /tmp/handover.sh
        sh /tmp/handover.sh
        t1=$(date +%s.%N)

        printf '   UT 默认路由: '; dc "$UT_SERVICE" sh -c 'ip route show default' | head -n 1
        printf '   GS 标签路由: '; dc rnode_2_gs ip route get 192.0.2.10 | head -n 1
        printf '%s %s %s %s\n' "$index" "$satellite" "$t0" "$t1" >> "$OUT/windows.tsv"
        index=$((index + 1))
        sleep 8
    done
fi

###############################################################################
step "⑤ 停止采集并取回数据"
dc "$UT_SERVICE" sh -c 'pkill ping 2>/dev/null; pkill -f ping_client.pl 2>/dev/null; true'
for satellite in s1 s2 s3; do
    docker compose -p "$PROJECT" exec -T "rnode_2_$satellite" pkill tcpdump 2>/dev/null || true
done
sleep 1
dc "$UT_SERVICE" cat /tmp/ping.log > "$OUT/ping.log" 2>/dev/null || true
dc "$UT_SERVICE" cat /tmp/pong.log > "$OUT/pong.log" 2>/dev/null || true
dc "$UT_SERVICE" cat /tmp/tout > "$OUT/telnet.out" 2>/dev/null || true
for satellite in s1 s2 s3; do
    docker compose -p "$PROJECT" exec -T "rnode_2_$satellite" cat /tmp/cap.log > "$OUT/$satellite.log" 2>/dev/null || true
done
printf '数据已保存到 %s\n' "$OUT"

###############################################################################
step "⑥ 分析"
"$PY" "$HERE/analyze.py" "$OUT"
