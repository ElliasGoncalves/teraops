# Progress

Status of the TeraOps build, block by block. Update after every block.

| Block | Title | Status |
|---|---|---|
| 0 | Preflight | done |
| 1 | Skeleton and docs | done |
| 2 | Infrastructure | done |
| 3 | API core | pending |
| 4 | Devices and agent protocol | pending |
| 5 | Go agent | pending |
| 6 | Web PWA | pending |
| 7 | Alerts | pending |
| 8 | Energy | pending |
| 9 | HiveOS | pending |
| 10 | Simulator and end-to-end | pending |
| 11 | Hardening and docs | pending |
| 12 | Final report | pending |

## Preflight results (Block 0)

- Docker Engine 29.9.3, Docker Compose v5.7.0, running.
- Free disk on C: about 850 GB.
- git 2.53, Node 24.14, Python 3.12.10 available locally. Go not installed: build in the `golang` image.

## Next

Block 3: API core (FastAPI app, models, migrations, auth with TOTP, setup, sessions, step-up, audit).

## Known issues

None yet.
