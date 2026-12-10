"""Self-hosted vLLM on Modal behind the gateway alias lab-selfhost-moe.

  make selfhost-secret     # Modal secret selfhost-vllm <- SELFHOST_API_KEY in local/.env
  make selfhost-download   # weights into the Modal Volume, CPU only (no GPU billed)
  make selfhost-deploy     # prints the endpoint URL; SELFHOST_API_BASE = <url>/v1
  make selfhost-warm       # waits through the cold start before a replay
  make selfhost-stop       # stops the app and any running container

Spend is bounded by Modal, not by this file: set the Workspace budget to $100
on the Usage & Billing page before the first deploy. Here, the container scales
to zero after SCALEDOWN_S without requests and at most one runs at a time.
The endpoint is public; vLLM's --api-key is the only auth on /v1.
"""

from __future__ import annotations

import os
import subprocess

import modal

APP_NAME = "selfhost-moe"

# Same weights as lab-nemotron-lightning: Fireworks serves this repo at BF16.
MODEL_REPO = "nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16"
MODEL_REVISION = "a9904d24bcc1d289a1950fa9d2b978c47cf903b9"
SERVED_NAME = "nemotron-lightning-3p5-30b-a3b"
# vllm/vllm-openai:v0.27.1, the version on the model card.
VLLM_IMAGE = (
    "vllm/vllm-openai@sha256:0a51ea5b4ae2dc5d81890e5173f54203d2a3ae0cfffe51b8fd2afd4391bfd967"
)

# NVIDIA's 1x H100 recipe, with three deliberate departures:
#   --max-model-len 32768: workload prompts are short; frees memory.
#   --generation-config vllm: ignore the checkpoint's top_p 0.95 / temperature 1.0
#     defaults so an omitted field means the same thing as on an OpenAI-style API.
#   no speculative decoding: Fireworks serves without MTP (supportsMtp: false).
# Known difference from Fireworks: the Mamba state cache is float16 with
# stochastic rounding (NVIDIA's memory setting). Suspect it first if quality moves.
VLLM_ARGS = [
    MODEL_REPO,
    "--revision", MODEL_REVISION,
    "--served-model-name", SERVED_NAME,
    "--max-model-len", "32768",
    "--max-num-seqs", "128",
    "--enable-prefix-caching",
    "--async-scheduling",
    "--mamba-backend", "flashinfer",
    "--mamba-ssm-cache-dtype", "float16",
    "--enable-mamba-cache-stochastic-rounding",
    "--mamba-cache-philox-rounds", "5",
    "--reasoning-parser", "nemotron_v3",
    "--tool-call-parser", "qwen3_coder",
    "--enable-auto-tool-choice",
    "--generation-config", "vllm",
    "--host", "0.0.0.0",
    "--port", "8000",
]

MINUTES = 60
SCALEDOWN_S = 15 * MINUTES
# First start reads ~66 GB from the Volume and captures CUDA graphs.
STARTUP_S = 25 * MINUTES
# Billed resources besides the GPU; the gateway's input_cost_per_second assumes these.
CPU = 4.0
MEMORY_MIB = 32768

HF_CACHE = "/root/.cache/huggingface"
VLLM_CACHE = "/root/.cache/vllm"

image = (
    modal.Image.from_registry(
        VLLM_IMAGE,
        # Modal's runtime needs `python` and `pip` on PATH; the vLLM image ships python3.
        setup_dockerfile_commands=[
            "RUN command -v python || ln -s \"$(command -v python3)\" /usr/local/bin/python",
            "RUN python -m pip --version || python -m ensurepip",
        ],
    )
    .entrypoint([])
    .env({"HF_HUB_CACHE": f"{HF_CACHE}/hub", "HF_HUB_DISABLE_TELEMETRY": "1"})
)

hf_cache = modal.Volume.from_name("selfhost-hf-cache", create_if_missing=True)
vllm_cache = modal.Volume.from_name("selfhost-vllm-cache", create_if_missing=True)

app = modal.App(APP_NAME, tags={"purpose": "selfhost-moe"})

# Read at deploy time and baked into the container. "off" drops prefix caching.
_PREFIX_CACHE = os.environ.get("SELFHOST_PREFIX_CACHE", "on")


@app.function(image=image, volumes={HF_CACHE: hf_cache}, cpu=4.0, timeout=90 * MINUTES)
def download() -> None:
    from huggingface_hub import snapshot_download

    path = snapshot_download(MODEL_REPO, revision=MODEL_REVISION)
    hf_cache.commit()
    print(f"weights at {path}")


@app.server(
    image=image,
    gpu="H100",
    cpu=CPU,
    memory=MEMORY_MIB,
    secrets=[modal.Secret.from_name("selfhost-vllm")],
    volumes={HF_CACHE: hf_cache, VLLM_CACHE: vllm_cache},
    min_containers=0,
    max_containers=1,
    target_concurrency=128,
    scaledown_window=SCALEDOWN_S,
    startup_timeout=STARTUP_S,
    port=8000,
    unauthenticated=True,
    env={"SELFHOST_PREFIX_CACHE": _PREFIX_CACHE},
)
class Server:
    @modal.enter()
    def start(self) -> None:
        if not os.environ.get("VLLM_API_KEY"):
            raise RuntimeError("secret selfhost-vllm has no VLLM_API_KEY; refusing to serve open")
        args = list(VLLM_ARGS)
        # Weekend 8 off-arm. Default stays the NVIDIA recipe. Baked in at deploy
        # from SELFHOST_PREFIX_CACHE so a running container cannot flip it.
        if os.environ.get("SELFHOST_PREFIX_CACHE", "on") == "off":
            args = [arg for arg in args if arg != "--enable-prefix-caching"]
        print("vllm serve", " ".join(args))
        self.proc = subprocess.Popen(
            ["vllm", "serve", *args, "--api-key", os.environ["VLLM_API_KEY"]],
            env={**os.environ, "HF_HUB_OFFLINE": "1"},
        )

    @modal.exit()
    def stop(self) -> None:
        self.proc.terminate()
