#!/bin/sh
set -eu

agent_id="${AGENT_ID:?AGENT_ID is required}"
case "$agent_id" in
  *[!0-9]*|'') echo "invalid AGENT_ID" >&2; exit 2 ;;
esac

config="/tmp/haproxy.cfg"
cat > "$config" <<CONFIG
global
  maxconn 128
  log stdout format raw local0

defaults
  mode tcp
  timeout connect 5s
  timeout client 1h
  timeout server 1h

frontend hermes-dashboard
  bind /sockets/agent-${agent_id}.sock user root group root mode 660
  default_backend hermes-dashboard

backend hermes-dashboard
  server agent 127.0.0.1:9120

frontend hermes-webapp
  bind /sockets/agent-${agent_id}-webapp.sock user root group root mode 660
  default_backend hermes-webapp

backend hermes-webapp
  server agent abns@ns8-hermes-webapp
CONFIG

exec /usr/sbin/haproxy -W -db -f "$config"
