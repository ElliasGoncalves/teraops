# Progress

Status of the TeraOps build, block by block. Update after every block.

| Block | Title | Status |
|---|---|---|
| 0 | Preflight | done |
| 1 | Skeleton and docs | done |
| 2 | Infrastructure | done |
| 3 | API core | done |
| 4 | Devices and agent protocol | done |
| 5 | Go agent | done |
| 6 | Web PWA | done |
| 7 | Alerts | done |
| 8 | Energy | done |
| 9 | HiveOS | done |
| 10 | Simulator and end-to-end | done |
| 11 | Hardening and docs | done |
| 12 | Final report | done |
| 13 | Fix-up 1: backend fixes (tariff, field errors, projection, recovery codes, sessions, setup timezone) | done |
| 14 | Fix-up 1: GPU power limit is temporary, command results in dialogs, GPU service labels | done |
| 15 | Fix-up 1: update descriptions and source column | done |
| 16 | Fix-up 1: web layout and charts | done |
| 17 | Fix-up 1: simulator mirrors the GPU server, nginx header buffers | done |
| 18 | Fix-up 2: Settings and card rows aligned (equal heights, actions at the bottom) | done |
| 19 | Fix-up 2: pre-push review (read-only) | done |
| 20 | Round 3: deployment fixes (POSIX sh scripts, agent build under sudo) | done |
| 21 | Round 3: agent physical disk collector | in progress |
| 22 | Round 3: disks in API, alerts and UI | not started |

## Preflight results (Block 0)

- Docker Engine 29.9.3, Docker Compose v5.7.0, running.
- Free disk on C: about 850 GB.
- git 2.53, Node 24.14, Python 3.12.10 available locally. Go not installed: build in the `golang` image.

## Next

Fix-up round 2 (blocks 18-19) is done: all suites and the smoke test pass (API 150, web 48, Go 39, simulator 15,
smoke 21/21). The pre-push review is in `.runtime/prepush-review.md` (not tracked). Waiting for a decision before
the first push: older commits contain synthetic test and example addresses (see REPORT.md, Fix-up round 2);
either accept them or rewrite history. Nothing has been pushed and there is no remote.

## Known issues

See REPORT.md, section Known issues.
