#!/bin/sh
# M1 演示：切换由协议驱动（UT -> GS -> 卫星），不是脚本改路由。
#
# 与 M0 的区别只有一处：切换的触发变成"往 UT 的 plan 文件写目标卫星"，
# 其余测量装置（双向 telnet、裸 TCP、ICMP、卫星抓包）完全复用。
# 窗口边界由日志时间戳决定：prepare_sent -> switched + 500ms。
#
# 用法：sh demo_m1.sh

set -u

PROJECT=${PROJECT:-ut}
PY=${PYTHON:-python3}
HERE=$(cd -- "$(dirname -- "$0")" && pwd)
OUT=${OUT:-/tmp/ut-m1-report}
SERVER=10.10.0.10
ECHO_PORT=9000

dc() { docker compose -p "$PROJECT" exec -T "$@"; }
logs() { docker compose -p "$PROJECT" logs --no-color --since "$RUN_SINCE" "$@" 2>/dev/null; }

# 采样进程必须脱离 docker exec 的会话，否则容器一回收就没了——这正是窗口里
# 出现 "?" 或 0 样本的来源。启动后逐个等样本到齐，不靠固定 sleep。
wait_lines() {   # <file> <min-lines>
    _n=0
    while [ "$_n" -lt 50 ]; do
        _lines=$(dc hnode_2_ut1 sh -c "wc -l < $1" 2>/dev/null | tr -dc '0-9')
        [ -n "$_lines" ] && [ "$_lines" -ge "$2" ] && return 0
        _n=$((_n + 1)); sleep 0.2
    done
    return 1
}

wait_ack() {
    _n=0
    while [ "$_n" -lt 50 ]; do
        dc hnode_2_ut1 sh -c 'grep -q "ACK MSG" /tmp/tout' 2>/dev/null && return 0
        _n=$((_n + 1)); sleep 0.2
    done
    return 1
}

gateway_for() {
    case "$1" in
        s1) echo "172.31.0.254" ;;
        s2) echo "172.31.1.254" ;;
        s3) echo "172.31.2.254" ;;
    esac
}

satellite_iface() {
    case "$1" in
        s1) echo access1 ;;
        s2) echo access2 ;;
        s3) echo access3 ;;
    esac
}

rm -rf "$OUT"; mkdir -p "$OUT"
# Only this run's log lines take part in the analysis; without it the windows
# from previous runs still sit in `docker logs` and skew every number.
RUN_SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)
step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }

step "① 环境检查"
# Docker 引擎在本环境会自行重启；演示前先把拓扑拉起来，避免"跑起来才发现容器没了"。
OUT_DIR=${OUT_DIR:-$HOME/ut-out}
if [ "$(docker ps -q | wc -l)" -lt 7 ]; then
    printf '容器未全部运行，正在拉起（%s）...\n' "$OUT_DIR"
    ( cd "$OUT_DIR" && docker compose -p "$PROJECT" up -d >/dev/null 2>&1 )
    for _ in $(seq 1 60); do
        [ "$(docker ps -q | wc -l)" -ge 7 ] && break
        sleep 1
    done
    sleep 12
fi
count=$(docker ps -q | wc -l)
printf '运行中的容器: %s\n' "$count"
[ "$count" -ge 7 ] || { echo "拓扑起不来，请检查 $OUT_DIR"; exit 1; }
dc hnode_2_ut1 sh -c 'grep -q . /etc/ut/agent.json && echo "UT agent config 就绪"'

step "② 确认三个 agent 已注册（全量日志）"
docker compose -p "$PROJECT" logs --no-color hnode_2_ut1 2>/dev/null | grep -c "attached" || true
docker compose -p "$PROJECT" logs --no-color rnode_2_gs 2>/dev/null | grep -c "ready" || true

step "③ 启动三条采集流"
# 关掉仰角驱动的自动切换：本演示要的是可控的 5 次切换。
dc hnode_2_ut1 sh -c 'touch /tmp/assignment_off'
dc hnode_2_ut1 sh -c \
    "rm -f /tmp/pong.log; nohup setsid perl /opt/ut/ping_client.pl $SERVER $ECHO_PORT 0.1 3000 /tmp/pong.log >/dev/null 2>&1 </dev/null &"
dc hnode_2_ut1 sh -c 'rm -f /tmp/ping.log; nohup setsid ping -i 0.1 -D -W 1 10.10.0.10 > /tmp/ping.log 2>&1 </dev/null &'
for satellite in s1 s2 s3; do
    iface=$(satellite_iface "$satellite")
    docker compose -p "$PROJECT" exec -T "rnode_2_$satellite" sh -c \
        "pkill tcpdump 2>/dev/null; nohup setsid tcpdump -i $iface -tt -n -l icmp > /tmp/cap.log 2>/dev/null </dev/null &"
done
dc hnode_2_ut1 sh -c 'nohup setsid sh /etc/ut/telnet.sh >/dev/null 2>&1 </dev/null &'

# 采集与 telnet 都要确认真的在跑，再开始切换：第一个窗口的 "?" 就是这么来的。
wait_lines /tmp/ping.log 10 || { echo "ICMP 采集未启动（/tmp/ping.log）"; exit 1; }
wait_lines /tmp/pong.log 10 || { echo "TCP 采集未启动（/tmp/pong.log）"; exit 1; }
wait_ack || { echo "telnet 会话未建立（/tmp/tout）"; exit 1; }
printf '采集就绪: ICMP %s 条, TCP %s 条\n' \
    "$(dc hnode_2_ut1 sh -c 'wc -l < /tmp/ping.log' | tr -dc '0-9')" \
    "$(dc hnode_2_ut1 sh -c 'wc -l < /tmp/pong.log' | tr -dc '0-9')"

step "④ 协议驱动切换 5 次（每次等 UT 真正 switched）"
index=1
for satellite in s2 s3 s1 s2 s3; do
    before=$(logs hnode_2_ut1 | grep -c "switched" || true)
    dc hnode_2_ut1 sh -c "echo TOKEN$index > /tmp/tin" 2>/dev/null || true
    dc hnode_2_ut1 sh -c "echo $satellite > /tmp/handover_target"
    want=$(gateway_for "$satellite")
    ok=0
    for _ in $(seq 1 100); do
        if dc hnode_2_ut1 ip route show default | grep -q "$want"; then ok=1; break; fi
        sleep 0.2
    done
    after=$(logs hnode_2_ut1 | grep -c "switched" || true)
    printf '#%s -> %s  切换:%s  switched 记录: %s -> %s\n' \
        "$index" "$satellite" "$([ "$ok" = 1 ] && echo 成功 || echo 超时)" "$before" "$after"
    index=$((index + 1))
    sleep 8
done

step "⑤ 停止采集并取回数据"
dc hnode_2_ut1 sh -c 'pkill ping 2>/dev/null; pkill -f ping_client.pl 2>/dev/null; true'
for satellite in s1 s2 s3; do
    docker compose -p "$PROJECT" exec -T "rnode_2_$satellite" pkill tcpdump 2>/dev/null || true
done
sleep 1
dc hnode_2_ut1 cat /tmp/ping.log > "$OUT/ping.log" 2>/dev/null || true
dc hnode_2_ut1 cat /tmp/pong.log > "$OUT/pong.log" 2>/dev/null || true
dc hnode_2_ut1 cat /tmp/tout > "$OUT/telnet.out" 2>/dev/null || true
for satellite in s1 s2 s3; do
    docker compose -p "$PROJECT" exec -T "rnode_2_$satellite" cat /tmp/cap.log > "$OUT/$satellite.log" 2>/dev/null || true
done
logs hnode_2_ut1 > "$OUT/ut.log"
logs rnode_2_gs > "$OUT/gs.log"
for satellite in s1 s2 s3; do
    logs "rnode_2_$satellite" > "$OUT/sat-$satellite.log"
done
printf '数据已保存到 %s\n' "$OUT"

step "⑥ 分析（窗口来自日志：prepare_sent -> switched + 500ms）"
"$PY" "$HERE/analyze.py" --mode=log-driven "$OUT"
