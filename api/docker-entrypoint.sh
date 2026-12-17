#!/bin/sh
# Apply database migrations, then start the API.
set -e
alembic upgrade head
exec uvicorn teraops.main:create_app --factory --host 0.0.0.0 --port 8000 --no-proxy-headers \
  --no-server-header --log-level info
