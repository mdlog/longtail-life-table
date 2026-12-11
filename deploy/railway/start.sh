#!/bin/sh
# Serves the page on :8080 and, when TUNNEL_TOKEN is set, runs the Cloudflare tunnel that publishes it.
# cloudflared reads TUNNEL_TOKEN from the environment, so the token never appears in a process list.
# If either process stops, the container exits non-zero and Railway restarts it.
set -u

caddy run --config /etc/caddy/Caddyfile --adapter caddyfile &
web=$!
tunnel=""
if [ -n "${TUNNEL_TOKEN:-}" ]; then
	cloudflared --no-autoupdate tunnel run &
	tunnel=$!
else
	echo "start.sh: TUNNEL_TOKEN is not set, serving on :8080 only" >&2
fi

stop() {
	kill $web $tunnel 2>/dev/null
	wait
	exit "$1"
}
trap 'stop 0' TERM INT

while kill -0 "$web" 2>/dev/null && { [ -z "$tunnel" ] || kill -0 "$tunnel" 2>/dev/null; }; do
	sleep 2
done
echo "start.sh: a process stopped, exiting so the container restarts" >&2
stop 1
