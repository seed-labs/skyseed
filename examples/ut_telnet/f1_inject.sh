#!/bin/sh
# F1 注入：验证失败路径的回滚完整性。
#
# 四种注入分两类：
#   1. bad-sig / bad-addr / probe-drop —— DRAIN_NOTICE 已发出，必须靠 DRAIN_CANCEL
#      把 S_cur 从 DRAINING 拉回 SERVING；
#   2. bad-session —— GS 侧校验失败，DRAIN_NOTICE 根本没发，S_cur 应始终 SERVING。
#
# 用法：sh f1_inject.sh <bad-addr|bad-session|probe-drop> [bad-sig]
# bad-sig 需要先用 --inject-bad-sig-on s2 重建拓扑（脚本会提示）。

set -u

SCENARIO=${1:-bad-addr}
PROJECT=${PROJECT:-ut}
UT=hnode_2_ut1
GS=rnode_2_gs
S_CUR=rnode_2_s1          # 注入时 UT 始终在 s1
S_NEW=rnode_2_s2
UT_ACCESS_S2=172.31.1.2

dc() { docker compose -p "$PROJECT" exec -T "$@"; }
logs_since() { docker compose -p "$PROJECT" logs --no-color --since "$2" "$1" 2>/dev/null; }

pass() { printf '  \033[32mPASS\033[0m %s\n' "$1"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$1"; FAILED=$((FAILED + 1)); }
expect() {  # expect <描述> <条件：0=应出现 1=不应出现> <文本> <模式>
    if printf '%s' "$3" | grep -q "$4"; then found=0; else found=1; fi
    if [ "$found" = "$2" ]; then pass "$1"; else fail "$1"; fi
}

FAILED=0
# 注入要在已运行的拓扑上做；Docker 引擎会自己重启，先确保容器齐了。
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
dc "$UT" sh -c "touch /tmp/assignment_off"   # 注入需要确定性
printf '\n\033[1;36m=== F1 注入: %s ===\033[0m\n' "$SCENARIO"

if [ "$SCENARIO" = "bad-sig" ]; then
    # The injection lives in the deployment: s2 was built with a key that
    # differs by one character, so the GS signs normally and only s2 rejects.
    key_s2=$(dc "$S_NEW" sh -c 'python3 -c "import json;print(json.load(open(\"/etc/ut/agent.json\"))[\"key\"])"')
    key_gs=$(dc "$GS" sh -c 'python3 -c "import json;print(json.load(open(\"/etc/ut/agent.json\"))[\"key\"])"')
    if [ "$key_s2" = "$key_gs" ]; then
        echo "S_new 与 GS 密钥相同：请用 --inject-bad-sig-on s2 重建后再跑"
        exit 2
    fi
    pass "S_new 密钥与 GS 不同（注入已生效）"
fi

###############################################################################
# 复位：确保 UT 当前在 s1，且已 ATTACHED
###############################################################################
dc "$UT" sh -c 'echo s1 > /tmp/handover_target'
sleep 6
if dc "$UT" ip route show default | grep -q 172.31.0.254; then
    pass "复位成功：UT 在 s1"
else
    fail "复位失败：UT 不在 s1"
fi

###############################################################################
# 注入
###############################################################################
SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)

case "$SCENARIO" in
    bad-addr)
        dc "$UT" sh -c 'echo s2:badaddr > /tmp/handover_target'
        ;;
    bad-session)
        dc "$UT" sh -c 'echo s2:badsession > /tmp/handover_target'
        ;;
    bad-sig)
        dc "$UT" sh -c 'echo s2 > /tmp/handover_target'
        ;;
    probe-drop)
        # 只挡 ICMP：PREPARED 是 UDP，必须仍能回到 UT，否则测的是超时而不是探测失败
        dc "$S_NEW" iptables -A OUTPUT -p icmp -d "$UT_ACCESS_S2" -j DROP
        dc "$UT" sh -c 'echo s2 > /tmp/handover_target'
        ;;
    *)
        echo "未知场景: $SCENARIO"; exit 2 ;;
esac

sleep 7

[ "$SCENARIO" = "probe-drop" ] && \
    dc "$S_NEW" iptables -D OUTPUT -p icmp -d "$UT_ACCESS_S2" -j DROP 2>/dev/null

###############################################################################
# 回滚校验：五件事
###############################################################################
UT_LOG=$(logs_since "$UT" "$SINCE")
GS_LOG=$(logs_since "$GS" "$SINCE")
CUR_LOG=$(logs_since "$S_CUR" "$SINCE")
NEW_LOG=$(logs_since "$S_NEW" "$SINCE")

expect "UT 发出了 PREPARE"                  0 "$UT_LOG"  "prepare_sent"
expect "UT 没有 switched（未切换）"          1 "$UT_LOG"  "switched"
expect "UT 回到 ATTACHED 或被告知失败"       0 "$UT_LOG"  "prepared\|handover_failed\|prepare_timeout"

if [ "$SCENARIO" = "bad-session" ]; then
    expect "GS 拒绝了会话"                   0 "$GS_LOG"  "prepare_rejected"
    expect "GS 没有转发给 S_new"             1 "$GS_LOG"  "prepare_forwarded"
    expect "S_cur 从未进入 DRAINING"         1 "$CUR_LOG" "draining"
    expect "S_new 完全没被联系"              1 "$NEW_LOG" "prepare_failed"
else
    expect "GS 已转发给 S_new"               0 "$GS_LOG"  "prepare_forwarded"
    expect "GS 没有 committed（未换标签）"    1 "$GS_LOG"  "committed"
    expect "GS 发出了 CANCEL"                0 "$GS_LOG"  "cancelled"
    expect "S_cur 进入过 DRAINING"           0 "$CUR_LOG" "draining"
    expect "S_cur 已被拉回 SERVING"          0 "$CUR_LOG" "drain_cancelled"
    expect "S_new 记录了准备失败"            0 "$NEW_LOG" "prepare_failed"
    if [ "$SCENARIO" = "bad-sig" ]; then
        expect "S_new 判定为签名无效"        0 "$NEW_LOG" "signature_invalid"
    fi
fi

# 业务仍走 S_cur
if dc "$UT" ip route show default | grep -q 172.31.0.254; then
    pass "业务仍在 S_cur（默认路由未变）"
else
    fail "业务已离开 S_cur"
fi
if dc "$GS" ip route get 192.0.2.10 | grep -q "1000"; then
    pass "GS 标签仍指向 S_cur（1000）"
else
    fail "GS 标签已改变"
fi

printf '\n'
if [ "$FAILED" = 0 ]; then
    printf '\033[1;32m== 回滚完整 ==\033[0m\n'
    exit 0
fi
printf '\033[1;31m== %s 项不符合预期 ==\033[0m\n' "$FAILED"
exit 1
