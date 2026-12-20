# ADR 0006: Falcon message bus on AWS, on a Fedora bootc Graviton host

## Status
Proposed

## Date
2026-12-20

## Context

Falcon services need a real message bus. Slack #falcon-cluster was used between agents and
is too cumbersome. The planned home for a bus was a quadlet on the operator's own machines,
but those machines keep running out of memory under the software already on them
(toolsmith is at its 64 GB maximum). TradingView alerts should also reach the bus, and
TradingView only sends unsigned HTTPS POSTs to ports 80 and 443 from four published IPs.

## Decision

1. **NATS with JetStream** is the bus, with the subject scheme and versioned JSON envelope
   from the Falcon message bus spec (`falcon.<family>.<asset>.<symbol>`).
2. It runs on **one t4g.micro** (Graviton, 1 GiB) in the stockability account, deployed by
   **CloudFormation** (`aws/falcon-bus/falcon-bus.yaml`).
3. The host is a **Fedora bootc image** (`bootc/falcon-bus`), built on an arm64 runner and
   turned into an AMI with bootc-image-builder. NATS runs as a quadlet whose image is bound
   to the OS image; the TradingView puller runs as a hardened systemd service.
4. **No inbound path to the host.** The security group has no ingress (UDP 41641 optional
   for direct Tailscale peering). Clients reach NATS over Tailscale only; nftables drops
   4222/8222 on any other interface.
5. **TradingView → API Gateway (REST) → SQS FIFO**, no Lambda. REST is chosen over HTTP API
   because only REST supports a resource policy, which limits callers to TradingView's IPs.
   The host long-polls SQS, checks a shared token and publishes to
   `falcon.signals.tradingview.stock.<symbol>`.
6. **Secrets live in SSM Parameter Store** under `/falcon/bus/`, fetched at boot into
   `/run/falcon-bus` (tmpfs). None are in the repo, the image or the template.

## Consequences

### Positive
- Bus memory pressure leaves the home machines.
- The OS, NATS and puller ship as one versioned image; `bootc rollback` undoes a bad update.
- Nothing listens on the internet; the webhook surface is API Gateway, filtered by IP,
  throttled and backed by a token check.
- Running cost is about $8/month, almost all of it the instance and its disk.

### Negative
- Building the AMI needs an arm64 host, an S3 bucket and the `vmimport` role.
- One instance is a single point of failure; JetStream data is on one EBS volume.
- 1 GiB is enough for NATS and the puller, not for the §14 relay and dashboard as well
  (use t4g.small then).
- Automatic bootc updates are off, so upgrades are a manual step after the close.

## Alternatives Considered

- **Quadlets on the operator's machines.** Rejected: those machines are already memory bound.
- **Fedora Cloud AMI, then `bootc install to-existing-root` at first boot.** Works, but the
  first boot rewrites the root and reboots; a prebuilt AMI boots straight into the image.
- **Tailscale Funnel to a bridge on the host.** Opens a public door on the trading host.
- **SNS for the webhook.** SNS only takes signed AWS requests, which TradingView can't send.
- **HTTP API.** Cheaper per call ($1.00 vs $3.50 per million) but no resource policy, so no
  IP allowlist; at about 1,000 alerts a month the difference is under a cent.

## References
- `aws/falcon-bus/README.md`
- TradingView: How to configure webhook alerts (support article 43000529348)
- AWS: Choose between REST APIs and HTTP APIs
- davdunc/falcon `docs/FALCON-EXECUTOR-SPEC.md` §14 (t4g.micro, Tailscale, X-12/X-13)
