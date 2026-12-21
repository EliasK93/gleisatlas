#!/bin/bash
# The server's jobs, started by the systemd timers (docs/server.md):
#   job.sh collector   every 15 minutes, skipped while the nightly job runs
#   job.sh nightly     the data update, then a fresh API
#   job.sh sitecheck   site, data age and disk, every 5 minutes
# Each pings its healthchecks.io check (HC_* in the env file; empty means no ping). The lock keeps
# the nightly update alone: it takes it exclusively, collector and sitecheck share it.
set -eu

SRV=/srv/gleisatlas
LOCK=$SRV/lock
cd "$SRV/current" # compose.yaml and the .env of the live release
. "$SRV/env"

ping() { # url, suffix: a lost ping must not fail the job
	[ -n "$1" ] || return 0
	curl -fsS -m 10 --retry 3 -o /dev/null "$1$2" || echo "ping $2 failed" >&2
}

pinged() { # url, function: /start, then success or /fail by the function's exit status
	ping "$1" /start
	set +e
	(set -e; "$2")
	status=$?
	set -e
	if [ "$status" -eq 0 ]; then ping "$1" ""; else ping "$1" /fail; fi
	return "$status"
}

collect() {
	docker compose run --rm collector
}

api_ready() { # the first request also starts the API's warm-up
	curl -fsS -m 30 --retry 20 --retry-all-errors --retry-delay 3 -o /dev/null \
		http://127.0.0.1:8000/datenstand
}

nightly() {
	flock -x -w 900 9 || { echo "a collector run held the lock for 15 minutes" >&2; return 1; }
	docker compose restart api # frees its memory for the update; it warms up again only after
	ok=1
	if docker compose run --rm update; then
		rm -rf "$SRV/data/raw" # processed months are never read again
	else
		ok=0
		echo "update failed, refreshing the timetable alone" >&2
		docker compose run --rm update python -m pipeline.gtfs || true
	fi
	docker compose restart api
	api_ready
	[ "$ok" -eq 1 ]
}

sitecheck() {
	code=$(curl -sS -m 20 -o /dev/null -w '%{http_code}' https://gleisatlas.de/ || true)
	[ "$code" = 200 ] || { echo "the site answered ${code:-nothing}" >&2; return 1; }
	if flock -s -n 9; then
		day=$(curl -fsS -m 30 https://gleisatlas.de/api/datenstand |
			sed -n 's/.*"letzter_tag":"\([0-9-]*\)".*/\1/p')
		[ -n "$day" ] || { echo "no letzter_tag in /api/datenstand" >&2; return 1; }
		today=$(TZ=Europe/Berlin date +%F)
		age=$((($(date -ud "$today" +%s) - $(date -ud "$day" +%s)) / 86400))
		[ "$age" -le 3 ] || { echo "the last data day $day is $age days old" >&2; return 1; }
	else
		echo "nightly job running, API check skipped"
	fi
	used=$(df --output=pcent "$SRV" | tail -n 1 | tr -dc 0-9)
	[ "$used" -lt 80 ] || { echo "disk of $SRV is $used % full" >&2; return 1; }
}

exec 9>>"$LOCK"
case "${1:-}" in
collector)
	# a success ping all the same, or a nightly run longer than the check's grace would alert
	flock -s -n 9 || { echo "nightly job running, skipped"; ping "${HC_COLLECTOR:-}" ""; exit 0; }
	pinged "${HC_COLLECTOR:-}" collect
	;;
nightly) pinged "${HC_NIGHTLY:-}" nightly ;;
sitecheck) pinged "${HC_SITE:-}" sitecheck ;;
*)
	echo "usage: job.sh collector|nightly|sitecheck" >&2
	exit 2
	;;
esac
