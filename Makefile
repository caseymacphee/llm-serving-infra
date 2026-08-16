.PHONY: local-config local-config-check local-up local-down local-logs

# Multi-arch index digest of ghcr.io/berriai/litellm:main-stable, pinned 2026-08-16.
# Roll forward: docker pull + docker inspect, then update compose.yaml AND
# charts/llm-gateway/values.yaml in the same commit. Never restart onto a moving tag.
LITELLM_IMAGE ?= ghcr.io/berriai/litellm:main-stable@sha256:468c25f35f3e5ec4e414974f00deab93337b1b4d9953cabcfd3722e59415f834

# LANGFUSE=1 keeps LiteLLM Langfuse callbacks in the generated config.
LANGFUSE ?=

GENERATE = uv run --with pyyaml python local/generate-config.py

local-config:
	$(GENERATE) $(if $(LANGFUSE),--langfuse,)

local-config-check:
	$(GENERATE) --self-test
	$(GENERATE) --check $(if $(LANGFUSE),--langfuse,)

local-up: local-config-check
	@test -f local/.env || (echo "FATAL: local/.env missing. cp local/.env.example local/.env and fill keys."; exit 1)
	docker compose -f local/compose.yaml --env-file local/.env up -d
	@echo "gateway: http://localhost:4000  (hosted routes only — no lab-chat)"

local-down:
	docker compose -f local/compose.yaml --env-file local/.env down

local-logs:
	docker compose -f local/compose.yaml --env-file local/.env logs -f
