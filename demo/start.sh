#!/bin/sh
# PostgreSQL has no network port here. Only this container can reach it, through a socket.
set -e
rm -f "$PGDATA/postmaster.pid"
pg_ctl start --wait --silent --log=/tmp/postgres.log \
  -o "-c listen_addresses='' -c unix_socket_directories=/tmp -c fsync=off -c autovacuum=off -c shared_buffers=32MB -c max_connections=10"
exec /opt/app/bin/uvicorn demo.app:app --host 0.0.0.0 --port "${PORT:-8080}"
