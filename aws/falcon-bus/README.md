# falcon-bus on AWS

One Graviton instance running a Fedora bootc image with NATS + JetStream, plus a
TradingView webhook path that never calls in to it:

```
TradingView ──POST──▶ API Gateway (REST, TradingView IPs only, 5 req/s)
                         │ direct SQS integration, no Lambda
                         ▼
                      SQS falcon-tv.fifo ──(5 failures)──▶ falcon-tv-dlq.fifo
                         ▲ long poll (outbound)
  t4g.micro · Fedora bootc ── tv-puller ──▶ NATS JetStream ◀── Falcon services over Tailscale
```

Full design, subjects and message shapes: the *Falcon message bus spec* doc, and
[ADR 0006](../../docs/adr/0006-falcon-bus-on-aws-bootc.md).

## Files

| Path | What |
|---|---|
| `aws/falcon-bus/falcon-bus.yaml` | CloudFormation: SQS FIFO + DLQ, REST API, IAM, security group, instance |
| `bootc/falcon-bus/Containerfile` | Fedora bootc 44 image: NATS quadlet, puller, Tailscale, nftables |
| `.github/workflows/falcon-bus-image.yml` | Builds the image on an arm64 runner; pushes to GHCR from `main` |

## 1. Secrets in SSM Parameter Store

Nothing secret is in this repo or the template. Create these once, in the stack's region
(hex values, so env files need no quoting). One name per secret, as in ADR 0005.

```bash
R=us-east-2
put() { aws ssm put-parameter --region "$R" --type SecureString --overwrite --name "$1" --value "$2" >/dev/null; }

put /falcon/bus/tv-token "$(openssl rand -hex 32)"
for u in operator risk-gate das-broker strategies distill tv-puller dashboard; do
  put "/falcon/bus/nats-password/$u" "$(openssl rand -hex 24)"
done
# Tailscale admin: tagged (tag:falcon-bus), pre-approved, single-use auth key
put /falcon/bus/tailscale-authkey 'tskey-auth-REPLACE_ME'
```

`/falcon/bus/queue-url` is written by the stack. Read the token back when you set up the
TradingView alert:

```bash
aws ssm get-parameter --region us-east-2 --with-decryption --name /falcon/bus/tv-token --query Parameter.Value --output text
```

## 2. Build the image and the AMI

The workflow builds `ghcr.io/tradingasbuddies/falcon-bus-bootc:44` on merge to `main`.
Make the GHCR package public (it holds no secrets) or the instance can't `bootc upgrade`
without a pull secret.

The AMI is built on an **arm64** host (a temporary Graviton instance or an arm64 Fedora box)
with bootc-image-builder. It needs an S3 bucket and the `vmimport` service role:

```bash
sudo podman pull ghcr.io/tradingasbuddies/falcon-bus-bootc:44
sudo podman run --rm -it --privileged --pull=newer \
  --security-opt label=type:unconfined_t \
  -v "$HOME/.aws:/root/.aws:ro" --env AWS_PROFILE=stockability \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type ami --rootfs xfs \
  --aws-ami-name "falcon-bus-bootc-44-$(date +%Y%m%d)" \
  --aws-bucket YOUR_BIB_BUCKET --aws-region us-east-2 \
  ghcr.io/tradingasbuddies/falcon-bus-bootc:44
```

## 3. Deploy the stack

```bash
aws cloudformation deploy --region us-east-2 \
  --template-file aws/falcon-bus/falcon-bus.yaml --stack-name falcon-bus \
  --parameter-overrides AmiId=ami-REPLACE VpcId=vpc-REPLACE SubnetId=subnet-REPLACE \
  --capabilities CAPABILITY_IAM

aws cloudformation describe-stacks --region us-east-2 --stack-name falcon-bus \
  --query 'Stacks[0].Outputs' --output table
```

Paste `WebhookUrl` into the TradingView alert. The alert message template is in the spec.

## 4. Check it

On the tailnet (`tailscale ssh falcon-bus`):

```bash
systemctl status falcon-bus-secrets falcon-tailscale-up falcon-nats falcon-bus-streams falcon-tv-puller
journalctl -u falcon-tv-puller -f
free -m
```

Puller path without TradingView (from a machine with your AWS profile):

```bash
aws sqs send-message --region us-east-2 --queue-url "$QUEUE_URL" --message-group-id test \
  --message-body '{"token":"REAL_TOKEN","setup":"test","side":"buy","ticker":"SPY","price":601.85,"timeframe":"5"}'
```

IP allowlist: from your laptop, `curl -X POST "$WEBHOOK_URL" -d '{}'` must return 403.

## Updates

`bootc-fetch-apply-updates.timer` is masked so the host never reboots itself during a
session. After the close: `sudo bootc upgrade && sudo systemctl reboot`. Roll back with
`sudo bootc rollback`.

## Memory on a t4g.micro (1 GiB)

| Part | Cap or typical |
|---|---|
| Fedora bootc base, systemd, cloud-init | about 200 MB (estimate) |
| tailscaled | about 50 MB (estimate) |
| NATS | capped at 192 MB (`GOMEMLIMIT` 160 MiB) |
| tv-puller (Python + boto3) | capped at 128 MB |
| zram swap | from `zram-generator-defaults` |

That leaves headroom for NATS and the puller alone. If the §14 relay and the dashboard move
onto this host too, use `InstanceType=t4g.small` (2 GiB). Check `free -m` in the first week.

## Cost (list prices, us-east-2, Dec 2026)

| Item | Monthly |
|---|---|
| t4g.micro on demand ($0.0084/h) | about $6 |
| 20 GB gp3 | about $1.60 |
| API Gateway REST, 1,000 alerts ($3.50 per million) | under $0.01 |
| SQS, about 132,000 requests (inside the 1 million free) | $0 |
