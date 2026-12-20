# The image of the Docker sandboxes: PyTorch with CUDA, the usual research Python stack, uv, git
# and build tools, and the Claude Code and Codex CLIs. Build it with `make image`.
#
# The orchestrator mounts into every container (see src/etal/backend.py):
#   /opt/etal/kit   the agent kit (`etal`, `etal_gpu.py`), read-only; on PATH here, the
#                   orchestrator adds it to PYTHONPATH
#   /home/agent     the home directory shared by all agents: the CLIs' logins and sessions, caches
# and runs the container as the user who runs the orchestrator, which `make image` makes the
# `agent` user of the image (AGENT_UID, AGENT_GID).

# The CUDA version must be supported by the node's NVIDIA driver; pick another tag if it is not.
ARG BASE=pytorch/pytorch:2.16.0-cuda13.2-cudnn9-runtime
FROM node:24-slim AS node
FROM ${BASE}

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential ca-certificates curl git git-lfs less procps unzip util-linux wget \
    && rm -rf /var/lib/apt/lists/*

RUN PIP_BREAK_SYSTEM_PACKAGES=1 python3 -m pip install --no-cache-dir \
        numpy pandas scipy matplotlib seaborn plotly scikit-learn \
        datasets transformers accelerate safetensors einops tqdm pillow

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && npm install -g @anthropic-ai/claude-code @openai/codex

ARG AGENT_UID=1000
ARG AGENT_GID=1000
RUN groupadd --non-unique --gid "$AGENT_GID" agent \
    && useradd --non-unique --uid "$AGENT_UID" --gid "$AGENT_GID" --create-home \
        --shell /bin/bash agent

# pip's fallback for a user who cannot write the image's site-packages is a `--user` install.
# PYTHONUSERBASE keeps those inside the container instead of the home that all agents share.
ENV PATH=/opt/etal/kit:/tmp/python-user/bin:$PATH \
    PYTHONUSERBASE=/tmp/python-user \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

USER agent
WORKDIR /home/agent

# Fail the build rather than the first agent if something above did not work out.
RUN python3 -c "import torch, numpy, pandas, matplotlib, plotly, sklearn, datasets" \
    && git --version && uv --version && setsid --version && claude --version && codex --version
