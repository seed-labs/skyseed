# S5 3-UT native run (25° floor)

## Environment

- Repo: `/home/chenhaochang/skyseed-project/skyseed` (WSL ext4)
- Output: `/home/chenhaochang/s5out-multi`
- Venv: `.venv-s4`, editable paths repaired to native repo
- 204-node deployment + 3 UT, 600 s plan

## Bootstrap at 25°

| UT | Site | Satellite | UT elevation | Anchor GS | GS elevation |
|---|---|---|---|---|---|
| ut1 | 26.2, -4.2 | s5-orbit-003-satellite-0005 | 27.29° | 299ae9f9410c | 36.23° |
| ut2 | 50.0, 10.0 | s5-orbit-004-satellite-0007 | 73.30° | 0665ab63790d | 83.19° |
| ut3 | -45.0, 170.0 | s5-orbit-003-satellite-0028 | 67.93° | 1f8a8979d429 | 64.53° |

Anchors are distinct. Planned handovers: ut1=22, ut2=23, ut3=22.

## Native result

Run `run-20261209-143216`; runner wall elapsed ~835 s for the 600 s plan.

| UT | IP | Echoes | Timeouts | Max consecutive | Reconnects | Attachments |
|---|---|---|---|---|---|---|
| ut1 | 192.0.2.10 | 7,701 | 7 | 1 | 6 | 23 |
| ut2 | 192.0.3.10 | 7,574 | 10 | 1 | 9 | 23 |
| ut3 | 192.0.4.10 | 8,169 | 5 | 1 | 3 | 23 |

Server peers remain only GS access addresses; no `192.0.2/3/4.x`.

## Reconnect finding

Reconnects are **not zero**. Native ext4 cut the runner from ~1294 s to ~835 s and
removed 9p I/O stalls, but the remaining reconnects are TCP resets during UT
satellite/anchor route transitions, not filesystem read stalls. The echo client
already keeps one socket across timeouts; the observed reconnects are new TCP
connections after real `OSError` resets.

Maximum consecutive timeout is 1 for all three streams, and all three echoes grow.

Raw metric: `metrics-multi.json`; plan: `../build.json`; run logs:
`runs/run-20261209-143216/`.
