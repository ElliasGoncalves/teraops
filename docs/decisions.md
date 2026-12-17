# Decisions

Short record of non-obvious decisions taken during the build. Format: decision, then reason.

## D-01 Toolchains: local Python and Node, Go in a container
Python 3.12 and Node 24 are already installed on the build machine, so API tests run in a project-local
virtual environment (`api/.venv`) and web tests with the local Node. Go is not installed, so the agent is
built and tested in the official `golang` image. Reason: no global installs, fast feedback loop.

## D-02 API conventions follow the ClassOne API Standard
A copy of the ClassOne API Standard exists on the build machine. TeraOps follows its conventions
(`/v1` prefix, `{"error": {code, message, request_id, retryable}}` error envelope, `X-Request-ID`,
ISO 8601 UTC timestamps with `Z`, typed id prefixes, `limit`/`cursor`/`next_cursor` lists, `429` with
`Retry-After`) without copying any of its files, because that standard is proprietary and this repository is
MIT. TeraOps does not claim a conformance level: its browser authentication is cookie sessions, not bearer
keys with scopes. Details in `docs/api.md`.
