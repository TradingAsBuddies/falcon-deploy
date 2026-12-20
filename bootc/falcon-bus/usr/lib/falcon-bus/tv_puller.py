#!/usr/bin/env python3
"""Falcon TradingView puller: SQS (fed by API Gateway) -> NATS JetStream.

Env: TV_TOKEN, QUEUE_URL, NATS_URL, NATS_PASSWORD, AWS_REGION, MAX_AGE_S (default 60).
AWS credentials come from the instance role. Logs never include message bodies.
"""
import asyncio
import hmac
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone

import boto3
import nats

TOKEN = os.environ["TV_TOKEN"].encode()
QUEUE_URL = os.environ["QUEUE_URL"]
MAX_AGE_S = int(os.environ.get("MAX_AGE_S", "60"))
SIDES = {"buy", "sell", "short", "cover", "long", "flat"}
KNOWN = {"ticker", "side", "setup", "price", "timeframe", "time"}
log = logging.getLogger("tv-puller")


def timeframe(raw):
    s = str(raw).upper()
    if s.isdigit():
        return f"{s}m"
    return {"D": "1d", "1D": "1d", "W": "1w", "1W": "1w"}.get(s, s.lower())


def subject_symbol(sym):
    return re.sub(r"[^A-Za-z0-9_-]", "_", sym)


def to_envelope(alert, sent_ms):
    if not hmac.compare_digest(str(alert.pop("token", "")).encode(), TOKEN):
        raise PermissionError("bad token")
    sym = str(alert.get("ticker", "")).upper()
    side = str(alert.get("side", "")).lower()
    if not sym or side not in SIDES:
        raise ValueError("missing ticker or side")
    sent = datetime.fromtimestamp(sent_ms / 1000, timezone.utc)
    env = {
        "v": 1, "id": str(uuid.uuid7()), "type": "signal",
        "ts": alert.get("time") or sent.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "source": "tradingview",
        "asset": {"type": "stock", "symbol": sym},
        "body": {
            "side": side, "setup": alert.get("setup", "tradingview"),
            "price": float(alert["price"]), "timeframe": timeframe(alert.get("timeframe", "")),
            "details": {k: v for k, v in alert.items() if k not in KNOWN},
        },
    }
    return f"falcon.signals.tradingview.stock.{subject_symbol(sym)}", env


async def handle(js, msg):
    """True: delete from SQS. False: leave it; SQS redelivers after the visibility timeout."""
    mid = msg["MessageId"]
    sent_ms = int(msg["Attributes"]["SentTimestamp"])
    if time.time() - sent_ms / 1000 > MAX_AGE_S:
        log.warning("dropped stale alert %s", mid)
        return True
    try:
        subject, env = to_envelope(json.loads(msg["Body"]), sent_ms)
    except PermissionError:
        log.warning("dropped alert with bad token %s", mid)
        return True
    except (ValueError, KeyError, TypeError, AttributeError):
        log.warning("dropped malformed alert %s", mid)
        return True
    try:
        # SQS MessageId as Nats-Msg-Id: a redelivery after a good publish is stored once
        await js.publish(subject, json.dumps(env).encode(), headers={"Nats-Msg-Id": mid})
    except Exception:
        log.exception("publish failed, SQS will redeliver %s", mid)
        return False
    return True


async def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    nc = await nats.connect(os.environ["NATS_URL"], user="tv-puller",
                            password=os.environ["NATS_PASSWORD"], name="tv-puller",
                            max_reconnect_attempts=-1)
    js = nc.jetstream()
    sqs = boto3.client("sqs")
    log.info("polling %s", QUEUE_URL.rsplit("/", 1)[-1])
    while True:
        resp = await asyncio.to_thread(
            sqs.receive_message, QueueUrl=QUEUE_URL, MaxNumberOfMessages=10,
            WaitTimeSeconds=20, MessageSystemAttributeNames=["SentTimestamp"])
        for msg in resp.get("Messages", []):
            if await handle(js, msg):
                await asyncio.to_thread(sqs.delete_message, QueueUrl=QUEUE_URL,
                                        ReceiptHandle=msg["ReceiptHandle"])


if __name__ == "__main__":
    asyncio.run(main())
