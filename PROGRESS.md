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

## Preflight results (Block 0)

- Docker Engine 29.9.3, Docker Compose v5.7.0, running.
- Free disk on C: about 850 GB.
- git 2.53, Node 24.14, Python 3.12.10 available locally. Go not installed: build in the `golang` image.

## Next

All blocks are done. Remaining manual steps are listed in REPORT.md (setup, push over HTTPS, agents on other machines, server move).

## Known issues

See REPORT.md, section Known issues.
