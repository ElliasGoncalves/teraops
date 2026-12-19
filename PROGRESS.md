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
| 19 | Fix-up 2: pre-push review (read-only) | in progress |

## Preflight results (Block 0)

- Docker Engine 29.9.3, Docker Compose v5.7.0, running.
- Free disk on C: about 850 GB.
- git 2.53, Node 24.14, Python 3.12.10 available locally. Go not installed: build in the `golang` image.

## Next

Fix-up round 1 (blocks 13-17) is done: all suites and the smoke test pass (API 150, web 45, Go 39, simulator 15,
smoke 21/21) and REPORT.md lists the changes. The main stack runs with the simulator for review in the browser.
Next: the manual steps in REPORT.md, then the next review round.

## Known issues

See REPORT.md, section Known issues.
