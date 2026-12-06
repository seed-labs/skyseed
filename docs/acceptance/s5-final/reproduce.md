# S5-final 复现摘要

## 产物

- `metrics-b.json`：B 阶段三组指标（UT 地址、服务器来源、TCP echo summary、attachment 计数）。
- `B-验收.md`：B 阶段验收表。
- `S5-里程碑AB-验收.md`：A/B 完整记录与代码改动清单。
- `milestone-a/`：A 阶段三个 agent 的原始日志与 UT `svc` 地址。
- `globe-preview.png` / `globe-3d.html`：S5 全量场景 3D 地球（静态预览 / 可交互 Plotly）。

## 关键命令

A：

```bash
cd examples/s4_handover
SKYSEED_MINIMAL=1 SKYSEED_OUTPUT=$PWD/../../.s5work/minimal python scene.py
SKYSEED_MINIMAL=1 SKYSEED_OUTPUT=$PWD/../../.s5work/minimal python simu.py
SKYSEED_MINIMAL=1 SKYSEED_OUTPUT=$PWD/../../.s5work/minimal python emu.py
SKYSEED_MINIMAL=1 SKYSEED_OUTPUT=$PWD/../../.s5work/minimal \
  SKYSEED_PROJECT=skyseed-min-a python run.py
```

B：

```bash
cd examples/s4_handover
SKYSEED_SHELLS=S5 SKYSEED_PERIOD_S=300 SKYSEED_ANCHORS_PER_ZONE=3 \
SKYSEED_NAT_PREFIX=192.0.2.0/24 SKYSEED_DURATION=600 \
SKYSEED_UT_LAT=26.2 SKYSEED_UT_LON=-4.2 \
SKYSEED_OUTPUT=$PWD/../../.s5out \
python scene.py
# simu.py 同上环境；emu.py 同上环境并构建镜像
SKYSEED_OUTPUT=$PWD/../../.s5out SKYSEED_PROJECT=s5 \
SKYSEED_MAP=0 SKYSEED_REPEAT=0 SKYSEED_AGENTS=1 \
python run.py
```

## 环境

- 204 节点容器 + 1 个 UT、1 个 echo server、1 个 Runner helper。
- 主机 `Docker Desktop` / WSL2；`/mnt/d` 上 Runner 表准备约比实时慢 4–5 倍，
  600 s 计划实际墙钟约 48 min。这是当前验收数据分两段探针的原因。
