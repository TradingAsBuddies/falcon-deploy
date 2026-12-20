#!/bin/sh
# Runs inside natsio/nats-box. Idempotent: creates only what is missing.
set -eu
N="nats --server nats://127.0.0.1:4222 --user operator --password ${NATS_PW_OPERATOR}"

i=0
until $N server check connection >/dev/null 2>&1; do
  i=$((i + 1)); [ "$i" -ge 30 ] && { echo "NATS not reachable"; exit 1; }; sleep 2
done

add() { name=$1; shift; $N stream info "$name" >/dev/null 2>&1 || $N stream add "$name" "$@" --defaults; }
add FALCON_ORDERS  --subjects 'falcon.orders.>'  --storage file --retention limits --max-age 90d --max-bytes 256MB --dupe-window 2m --discard old --replicas 1
add FALCON_FILLS   --subjects 'falcon.fills.>'   --storage file --retention limits --max-age 90d --max-bytes 256MB --dupe-window 2m --discard old --replicas 1
add FALCON_SIGNALS --subjects 'falcon.signals.>' --storage file --retention limits --max-age 30d --max-bytes 512MB --dupe-window 2m --discard old --replicas 1
add FALCON_MD      --subjects 'falcon.md.>'      --storage file --retention limits --max-age 1d  --max-bytes 1GB   --max-msgs-per-subject 500 --discard old --replicas 1

$N consumer info FALCON_ORDERS das-broker >/dev/null 2>&1 || \
  $N consumer add FALCON_ORDERS das-broker --filter 'falcon.orders.das.>' --pull --ack explicit \
    --deliver new --max-deliver 3 --wait 10s --defaults

$N kv info falcon-ctl >/dev/null 2>&1 || { $N kv add falcon-ctl --history 10; $N kv put falcon-ctl halt false; }
echo "falcon bus streams ready"
