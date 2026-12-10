.PHONY: local-config local-config-check local-up local-down local-logs \
	selfhost-check selfhost-secret selfhost-download selfhost-deploy selfhost-warm \
	selfhost-logs selfhost-stop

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

# Self-hosted vLLM on Modal behind lab-selfhost-moe; see selfhost/modal_app.py.
# Modal's Workspace budget is the spending cap; set it before the first deploy.
MODAL = uvx --from modal==1.6.4 modal
SELFHOST_APP = selfhost/modal_app.py
LOCAL_ENV = set -a; . local/.env; set +a

selfhost-check:
	uv run --with modal==1.6.4 python -c "import importlib.util as u; s = u.spec_from_file_location('m', '$(SELFHOST_APP)'); s.loader.exec_module(u.module_from_spec(s)); print('modal app imports')"

selfhost-secret:
	@$(LOCAL_ENV); test -n "$$SELFHOST_API_KEY" || (echo "FATAL: SELFHOST_API_KEY empty in local/.env"; exit 1); \
		$(MODAL) secret create selfhost-vllm VLLM_API_KEY="$$SELFHOST_API_KEY" --force > /dev/null && echo "secret selfhost-vllm set"

selfhost-download: selfhost-check
	$(MODAL) run $(SELFHOST_APP)::download

selfhost-deploy: selfhost-check
	$(MODAL) deploy $(SELFHOST_APP)

selfhost-deploy-nocache: selfhost-check
	SELFHOST_PREFIX_CACHE=off $(MODAL) deploy $(SELFHOST_APP)

selfhost-warm:
	@$(LOCAL_ENV); test -n "$$SELFHOST_API_BASE" || (echo "FATAL: SELFHOST_API_BASE empty in local/.env"; exit 1); \
		health="$${SELFHOST_API_BASE%/v1}/health"; \
		for i in $$(seq 1 60); do \
			code=$$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$$health"); \
			[ "$$code" = 200 ] && echo "ready after ~$$((i * 30))s" && exit 0; \
			echo "health $$code, waiting"; sleep 30; \
		done; echo "FATAL: not ready after 30 min"; exit 1

selfhost-logs:
	$(MODAL) app logs selfhost-moe -f

selfhost-stop:
	$(MODAL) app stop -y selfhost-moe
