# 3 UT + S5 手动测试指南

前提：Docker Desktop / WSL2 已启动，`.s5out-multi` 下已有 scene、plans、agents 和 33 个节点镜像。
若要重新生成场景与计划：

```bash
cd /home/chenhaochang/skyseed-project/skyseed/examples/s4_handover
export SKYSEED_OUTPUT=/home/chenhaochang/.s5out-multi
PYTHONPATH=$PWD/../..:$PWD/../../src:$PWD python scene.py
PYTHONPATH=$PWD/../..:$PWD/../../src:$PWD python simu.py
```

部署镜像/`docker-compose.runtime.yml` 沿用仓库已有构建；若 `.s5out-multi/seed/deployment` 不存在，可从 `.s5out/seed/deployment` 复制（拓扑相同）。

## 1. 前台启动 3 UT

**终端 1**：

```bash
cd /home/chenhaochang/skyseed-project/skyseed/examples/s4_handover
SKYSEED_OUTPUT=/home/chenhaochang/.s5out-multi \
SKYSEED_PROJECT=s5multi SKYSEED_AGENTS=1 \
python run_multi.py
```

等到日志出现：

```text
Containers ready; starting echo endpoints and access links
Echo server ut1 10.150.13.10 ...
Control link ut1 ...
Data mesh: ...
Started 204 node agents
Runner ready; preparing 3 UT attachments
```

之后 3 个 UT 自动注册并开始 TCP echo。600 s 仿真在本机约 20–30 min 墙钟；
期间可以随时手动测试，按 `Ctrl+C` 结束并清理。

## 2. 可视化工具 A：InternetMap2 live

**终端 2**（必须在终端 1 出现 `Runner ready` 后启动）：

```bash
cd /home/chenhaochang/skyseed-project/skyseed/examples/s4_handover
SKYSEED_OUTPUT=/home/chenhaochang/.s5out-multi \
SKYSEED_PROJECT=s5multi python map_live.py
```

`map_live.py` 启动**一个** live 视图，里面同时有 `ut1/ut2/ut3` 三个节点和三条
`ssut1/2/3` 接入链路：

```text
http://localhost:8080/pro/map
```

三个 UT 节点分别标注 `ut1/ut2/ut3`；点击某个 UT 可看它的 Zone、地址和当前 serving satellite。
可点击卫星/GS 查看接口和链路，Filter 输入 `icmp` 或 `tcp` 观察流量；底部 Log 是抓包记录。

## 3. 可视化工具 B：3D 地球

直接双击打开：

```text
D:\program\Graduation2027\skyseed-project\skyseed\docs\acceptance\s5-3ut\globe-3ut.html
```

或在 PowerShell：

```powershell
Start-Process "D:\program\Graduation2027\skyseed-project\skyseed\docs\acceptance\s5-3ut\globe-3ut.html"
```

三条彩色链路：

- `ut1` 青色：26.2N, 4.2W → `s5-orbit-004-satellite-0028` → `starlink-gateway-299ae9f9410c`
- `ut2` 橙色：40.0N, 74.0W → `s5-orbit-001-satellite-0030` → `starlink-gateway-7471cdf54b56`
- `ut3` 粉色：35.6N, 139.7E → `s5-orbit-001-satellite-0042` → `starlink-gateway-2e95279ba978`

HTML 可旋转；静态预览为同目录 `globe-3ut-preview.png`。
图中的卫星是各 UT 的 **初始 bootstrap 卫星**；运行中 serving satellite 每约 30 s 换一次，
3D 图用于展示“三 UT → 三颗不同卫星 → 三个不同锚点 GS”的拓扑关系，实时换星请看 attachment 日志 / InternetMap2。

## 4. 手动测试命令

查找 3 个 UT 容器：

```bash
docker ps --format '{{.Names}}\t{{.Label "org.seedsecuritylabs.seedemu.meta.nodename"}}' | grep -E 'ut[123]'
```

进入某个 UT：

```bash
UT1=$(docker ps -q --filter label=org.seedsecuritylabs.seedemu.meta.nodename=ut1)
docker exec -it "$UT1" sh
```

UT 内可执行：

```sh
cat /var/log/ut-agent.log
ip -br addr                 # 应看到 svc 192.0.2.10 和 ssut1
ip route
ping -c 4 10.150.13.10      # ut1 的 echo server
tail -f /var/log/tcp-echo.log
```

ut2/ut3 分别把 `ut1` 换成 `ut2`/`ut3`，目标地址为 `10.150.3.10`/`10.150.22.10`。

服务器侧：

```bash
for n in s5multi-echo-ut1 s5multi-echo-ut2 s5multi-echo-ut3; do
  echo "== $n"
  docker exec "$n" ss -tn | grep 9000
  docker exec "$n" tail -3 /var/log/echo-server.log
done
```

应只看到 `10.150.13.254` / `10.150.3.254` / `10.150.22.254` 作为对端，不应出现 `192.0.2/3/4.x`。

观察换星：

```bash
RUN=$(ls -td /home/chenhaochang/.s5out-multi/runs/* | head -1)
watch -n 1 cat "$RUN/ut1/attachment-state.json"
tail -f "$RUN/ut1/attachment.jsonl"
```

三个 UT 的 `attachment-state.json` 分别在 `ut1/`、`ut2/`、`ut3/` 下。

查看当前锚点 GS 与卫星：

```bash
docker ps -q --filter label=org.seedsecuritylabs.seedemu.meta.skyseed.scene_id=starlink-gateway-299ae9f9410c
docker ps -q --filter label=org.seedsecuritylabs.seedemu.meta.skyseed.scene_id=s5-orbit-004-satellite-0028
```

进入后 `ip -br addr`、`ip route`、`iptables-legacy -t nat -L POSTROUTING -n -v` 查看实际状态。

## 5. 停止与清理

- 终端 1 `Ctrl+C`：`run_multi.py` 关闭 3 个 attachment、Runner、204 节点，并删除 3 个 echo server。
- 终端 2 `Ctrl+C`：删除 InternetMap 容器。
- 如仍有残留：

```bash
cd /home/chenhaochang/.s5out-multi/seed/deployment
docker compose -p s5multi down --remove-orphans
docker rm -f $(docker ps -aq --filter name=s5multi-echo) 2>/dev/null || true
docker ps -a --format '{{.Names}}'
```
