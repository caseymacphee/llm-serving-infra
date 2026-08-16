# Local LiteLLM gateway

Hosted routes only. Same LiteLLM digest and (generated) route config as the cluster, minus `lab-chat` / llama-server.

## What works / what does not

| Route | Local |
|---|---|
| `lab-chat-hosted` (Kimi K2.6) | yes |
| `lab-deepseek-flash` | yes |
| `lab-nemotron-lightning` | yes |
| `lab-caller` / `lab-judge` | yes |
| `lab-chat` (llama-server) | **no** — cluster only |

## Startup

```sh
cp local/.env.example local/.env   # fill provider keys + LITELLM_MASTER_KEY
make local-config                  # regenerates litellm-local.yaml from the chart
make local-up
```

Smoke (after the container is healthy):

```sh
curl http://localhost:4000/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "lab-chat-hosted", "messages": [{"role": "user", "content": "hello"}]}'
```

Teardown: `make local-down`. Logs: `make local-logs`.

Point the app at it:

```sh
LITELLM_BASE_URL=http://localhost:4000/v1 \
LITELLM_API_KEY=$LITELLM_MASTER_KEY \
GATEWAY_IMAGE_DIGEST=sha256:468c25f35f3e5ec4e414974f00deab93337b1b4d9953cabcfd3722e59415f834 \
ROADSIDE_TRACE_EMISSION_MODE=off \
ROADSIDE_VARIANT=v2_hybrid \
make eval-unit
```

`lab-chat` will fail lookup on this gateway — that is expected.

## Digest pin

Pinned **2026-08-16** to the multi-arch index digest of `ghcr.io/berriai/litellm:main-stable`:

```
ghcr.io/berriai/litellm:main-stable@sha256:468c25f35f3e5ec4e414974f00deab93337b1b4d9953cabcfd3722e59415f834
```

The same string is in `local/compose.yaml` and `charts/llm-gateway/values.yaml`. A pod restart or `docker compose up` must not silently change the gateway.

Roll forward:

```sh
docker pull ghcr.io/berriai/litellm:main-stable
docker buildx imagetools inspect ghcr.io/berriai/litellm:main-stable
# take the *index* digest (top-level Digest:), not a linux/arm64 or linux/amd64
# manifest digest — those differ by architecture and would split local vs cluster.
```

Update compose + values.yaml + this README + `GATEWAY_IMAGE_DIGEST` in the same commit.

## Tracing

Default local config **drops** LiteLLM Langfuse callbacks (`tracing_mode: off`). Layer-2 economics are not written. That is deliberate: the cluster Langfuse is unreachable off-LAN, and a run that thought it traced is worse than one that did not.

To send callbacks somewhere reachable (Langfuse Cloud):

```sh
make local-config LANGFUSE=1
# set LANGFUSE_HOST / LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY in local/.env
make local-up
```

If callbacks are configured and the host is down, evals must fail loudly — see roadside-agent preflight.

## Comparability

A benchmark against this gateway is comparable to a cluster run **only if `gateway_hash` matches**. That hash is `sha256` of `{gateway_deployment, gateway_image_digest, gateway_base_url}`. Same digest and same generated routes are necessary but not sufficient — `local` vs `cluster` and `localhost` vs the ingress hostname are different execution contexts and will not compare. Do not assume they are interchangeable.
