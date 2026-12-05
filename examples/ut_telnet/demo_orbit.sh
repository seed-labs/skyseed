#!/bin/sh
# 轨道驱动演示：服务星由仰角算出，脚本不指定任何目标卫星。
#
# 与 demo_m1.sh 的区别：那个用 plan 文件点名切换，这个是"卫星自己飞过来"。
# 切换仍然走同一套 PREPARE/PREPARED/DRAIN 协议，协议链路一行未改。
#
# 用法：sh demo_orbit.sh [观察秒数，默认 240]

set -u

PROJECT=${PROJECT:-ut}
DURATION=${1:-240}
UT_SERVICE=hnode_2_ut1
SERVER=10.10.0.10

dc() { docker compose -p "$PROJECT" exec -T "$@"; }
step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
# 只统计本次运行产生的日志：容器日志里还留着之前的切换记录。
RUN_SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)

step "① 环境"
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

# 重新打开仰角驱动（demo_m1 / f1_inject 会把它关掉）
dc hnode_2_ut1 sh -c 'rm -f /tmp/assignment_off'
dc hnode_2_ut1 sh -c 'rm -f /tmp/handover_target'

step "② 启动 telnet 长会话与探测"
dc hnode_2_ut1 sh -c 'sh /etc/ut/telnet.sh >/dev/null 2>&1 &'
dc hnode_2_ut1 sh -c 'rm -f /tmp/ping.log; (ping -i 0.2 -D -W 1 10.10.0.10 > /tmp/ping.log 2>&1 &)'
sleep 4

step "③ 观察 ${DURATION}s（不写任何 plan 文件，每 5 秒采样一次）"
current=$(dc hnode_2_ut1 ip route show default | awk '{print $3" "$5}')
printf '起始: %s\n' "$current"
elapsed=0
while [ "$elapsed" -lt "$DURATION" ]; do
    sleep 5
    elapsed=$((elapsed + 5))
    route=$(dc hnode_2_ut1 ip route show default | awk '{print $3" "$5}')
    if [ "$route" != "$current" ]; then
        printf '\n\033[1;33m>>> t=%3ss  服务星自动切换: %s\033[0m\n\n' "$elapsed" "$route"
        current=$route
    elif [ $((elapsed % 30)) -eq 0 ]; then
        printf 't=%3ss  %s\n' "$elapsed" "$route"
    fi
done

step "④ 结果"
dc hnode_2_ut1 sh -c 'pkill ping 2>/dev/null; true'

echo "--- UT 的自主切换（仅本次运行）---"
docker compose -p "$PROJECT" logs --no-color --since "$RUN_SINCE" "$UT_SERVICE" 2>/dev/null \
    | grep -E "assignment_change|switched" | tail -n 12

echo
echo "--- GS 侧的标签切换（仅本次运行）---"
docker compose -p "$PROJECT" logs --no-color --since "$RUN_SINCE" rnode_2_gs 2>/dev/null \
    | grep "committed" | tail -n 8

echo
switches=$(docker compose -p "$PROJECT" logs --no-color --since "$RUN_SINCE" "$UT_SERVICE" 2>/dev/null | grep -c "switched" || true)
acks=$(dc hnode_2_ut1 sh -c "tr -d '\r' < /tmp/tout | grep -c 'ACK MSG'" || true)
printf '本次切换次数: %s\n' "$switches"
printf 'telnet ACK: %s（本次会话内的连续编号）\n' "$acks"

if [ "${switches:-0}" -ge 1 ] && [ "${acks:-0}" -ge 40 ]; then
    printf '\n\033[1;32m== 通过：服务星全部由仰角驱动切换，telnet 会话连续 ==\033[0m\n'
    exit 0
fi
printf '\n\033[1;31m== 未达到预期（切换或 ACK 不足）==\033[0m\n'
exit 1
