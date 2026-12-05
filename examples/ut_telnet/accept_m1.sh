#!/bin/sh
# M1 一键验收：正常切换 5 次 + F1 四种注入。
#
#   1. 正常路径：demo_m1.sh（协议驱动，5 次切换，四条指标）
#   2. F1 运行时注入：bad-addr / bad-session / probe-drop
#   3. F1 构建期注入：bad-sig（s2 用错密钥）——脚本自动重建、跑完再还原
#
# F3（COMPLETE 丢失）由单测覆盖；F5/F6 见 README 的"推迟到 M2"清单。
#
# 用法：PYTHON=<venv>/bin/python sh accept_m1.sh

set -u

PY=${PYTHON:-python3}
SKY=$(cd -- "$(dirname -- "$0")/../.." && pwd)
HERE=$(cd -- "$(dirname -- "$0")" && pwd)
OUT_DIR=${OUT_DIR:-$HOME/ut-out}
PROJECT=${PROJECT:-ut}

step() { printf '\n\033[1;35m##### %s #####\033[0m\n' "$*"; }
FAILED=0

run() {  # run <描述> <命令...>
    desc=$1; shift
    log="/tmp/accept-$(echo "$desc" | tr ' /' '__').log"
    if "$@" >"$log" 2>&1; then
        printf '\033[32m[PASS]\033[0m %s\n' "$desc"
    else
        printf '\033[31m[FAIL]\033[0m %s（日志尾部）\n' "$desc"
        tail -n 16 "$log"
        FAILED=$((FAILED + 1))
    fi
}

rebuild() {  # rebuild [额外参数...]
    cd "$SKY" || return 1
    "$PY" new_examples/ut_telnet/build_network.py --output "$OUT_DIR" "$@" >/dev/null || return 1
    cd "$OUT_DIR" || return 1
    docker compose -p "$PROJECT" build >/dev/null 2>&1 || return 1
    docker compose -p "$PROJECT" down --remove-orphans >/dev/null 2>&1
    docker compose -p "$PROJECT" up -d >/dev/null 2>&1
    for _ in $(seq 1 60); do
        [ "$(docker ps -q | wc -l)" -ge 7 ] && break
        sleep 1
    done
    sleep 12
}

step "0. 环境"
printf '仓库: %s\n输出: %s\n' "$SKY" "$OUT_DIR"
[ -d "$OUT_DIR" ] || rebuild || { echo "拓扑构建失败"; exit 1; }

# The Docker engine in this environment restarts on its own; never start the
# acceptance against a stopped topology.
if [ "$(docker ps -q | wc -l)" -lt 7 ]; then
    printf '容器未全部运行，先拉起...\n'
    cd "$OUT_DIR" && docker compose -p "$PROJECT" up -d >/dev/null 2>&1
    for _ in $(seq 1 60); do
        [ "$(docker ps -q | wc -l)" -ge 7 ] && break
        sleep 1
    done
    sleep 12
fi
printf '运行中的容器: %s\n' "$(docker ps -q | wc -l)"

step "1. 正常路径（5 次协议驱动切换）"
run "demo_m1（正常切换）" env PYTHON="$PY" PROJECT="$PROJECT" sh "$HERE/demo_m1.sh"

step "2. F1 运行时注入"
for scenario in bad-addr bad-session probe-drop; do
    run "F1 $scenario" env PROJECT="$PROJECT" sh "$HERE/f1_inject.sh" "$scenario"
done

step "3. F1 构建期注入（bad-sig，自动重建）"
if rebuild --inject-bad-sig-on s2; then
    run "F1 bad-sig" env PROJECT="$PROJECT" sh "$HERE/f1_inject.sh" bad-sig
else
    printf '\033[31m[FAIL]\033[0m 重建（错误密钥）失败\n'
    FAILED=$((FAILED + 1))
fi

step "4. 还原正常拓扑"
rebuild || { printf '\033[31m[FAIL]\033[0m 还原失败\n'; FAILED=$((FAILED + 1)); }

step "结果"
if [ "$FAILED" = 0 ]; then
    printf '\033[1;32m全部通过\033[0m\n'
    exit 0
fi
printf '\033[1;31m%s 项失败\033[0m\n' "$FAILED"
exit 1
