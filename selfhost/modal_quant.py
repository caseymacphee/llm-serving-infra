"""4-bit Nemotron on Modal for the Weekend 9 quality check.

This is not the concurrency-sweep deploy. `modal_app.py` keeps the BF16
recipe and is not imported here, so deploying this file does not change it.

The engine flags match that recipe. The only change is the weights: a GPTQ
W4A16 compressed-tensors checkpoint of the same BF16 repo
(`aleada/Nemotron-3.5-Lightning-30B-A3B-W4A16` @ `5eba1f60`). The served
name stays `nemotron-lightning-3p5-30b-a3b` so the local gateway alias
`lab-selfhost-moe` can point at this endpoint by `SELFHOST_API_BASE` alone.
The `$ref` hook stays on that alias.

  uvx --from modal==1.6.4 modal run selfhost/modal_quant.py::download
  uvx --from modal==1.6.4 modal deploy selfhost/modal_quant.py
  uvx --from modal==1.6.4 modal app stop selfhost-moe-quant --yes
"""

from __future__ import annotations

import os
import subprocess

import modal

APP_NAME = "selfhost-moe-quant"

MODEL_REPO = "aleada/Nemotron-3.5-Lightning-30B-A3B-W4A16"
MODEL_REVISION = "5eba1f6084f91300fb83b6e132da8a8979efcbb9"
SERVED_NAME = "nemotron-lightning-3p5-30b-a3b"
VLLM_IMAGE = (
    "vllm/vllm-openai@sha256:0a51ea5b4ae2dc5d81890e5173f54203d2a3ae0cfffe51b8fd2afd4391bfd967"
)

# Copied from modal_app.py. Do not add flags here to chase throughput.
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
STARTUP_S = 25 * MINUTES
CPU = 4.0
MEMORY_MIB = 32768

HF_CACHE = "/root/.cache/huggingface"
VLLM_CACHE = "/root/.cache/vllm"

image = (
    modal.Image.from_registry(
        VLLM_IMAGE,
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

app = modal.App(APP_NAME, tags={"purpose": "selfhost-moe-quant"})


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
)
class Server:
    @modal.enter()
    def start(self) -> None:
        if not os.environ.get("VLLM_API_KEY"):
            raise RuntimeError("secret selfhost-vllm has no VLLM_API_KEY; refusing to serve open")
        print("vllm serve", " ".join(VLLM_ARGS))
        self.proc = subprocess.Popen(
            ["vllm", "serve", *VLLM_ARGS, "--api-key", os.environ["VLLM_API_KEY"]],
            env={**os.environ, "HF_HUB_OFFLINE": "1"},
        )

    @modal.exit()
    def stop(self) -> None:
        self.proc.terminate()
