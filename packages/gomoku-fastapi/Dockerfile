# syntax=docker/dockerfile:1
#
# Multi-stage build for ``gomoku-fastapi``.
#
# * **tools** — uv (from PyPI) and git; **revision** asks git for the commit.
# * **builder** — lets uv install the free-threaded
#   interpreter the project runs on (CPython 3.14t, ``.python-version``),
#   and syncs the locked workspace into ``/app/.venv``.  The uv cache
#   mount keeps wheel downloads across source-edit invalidations.
# * **runtime** — Debian slim with only the interpreter and the venv.  No
#   build tools, no uv.  Runs as a non-root user (uid 1000) so a host
#   volume mount inherits sensible ownership.  Numba kernels are compiled
#   at build time, so the first move is as fast as later ones.
#
# Build:   docker build -t gomoku-api -f packages/gomoku-fastapi/Dockerfile .
# Run:     docker run --rm -p 8000:8000 gomoku-api
# Website: gomoku-deploy runs the published image with the page and the Rust server.
#
# Behind a TLS-intercepting proxy, pass its CA to every download step:
#   docker build --secret id=extra_ca,src=/path/to/ca.pem ...
#
# Plug-ins (brains, search strategies; docs/WRITING_A_BRAIN.md): PLUGINS lists pip
# requirement specs installed into the venv, separated by spaces.  Local
# packages come from the ``plugins`` build context, mounted at /plugins
# (empty unless given):
#   docker build --build-context plugins=examples \
#     --build-arg PLUGINS=/plugins/greedy-brain ...
#   docker build --build-arg PLUGINS="git+https://host/me/my-brain.git" ...
# The build fails if a plug-in does not load.

ARG UV_VERSION=0.11.32
ARG PYTHON_VERSION=3.14t

# Default ``plugins`` build context: empty.  ``--build-context plugins=DIR``
# (compose: ``additional_contexts``) replaces this stage with DIR.
FROM scratch AS plugins

FROM python:3.14-slim-trixie AS tools
ARG UV_VERSION

# uv from PyPI rather than ghcr.io/astral-sh/uv: PyPI is reachable from
# almost every network (the GHCR blob host is not always), and the pin
# keeps host and container uv in step (``uv --version``).
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export PIP_CERT=/run/secrets/extra_ca; fi; \
    pip install --no-cache-dir "uv==${UV_VERSION}"

# git, for the commit (stage ``revision``) and for plug-ins given as
# ``git+https://`` specs (PLUGINS below).  The runtime image does not get it.  apt
# fetches over HTTPS (the image has ca-certificates), so the extra CA of a
# TLS-intercepting proxy applies to it as to the other downloads (readable
# by all: apt downloads as the unprivileged _apt user).
RUN --mount=type=secret,id=extra_ca,required=false,mode=0444 \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources; \
    ca=""; if [ -f /run/secrets/extra_ca ]; then ca="-o Acquire::https::CAInfo=/run/secrets/extra_ca"; fi; \
    apt-get $ca update \
    && apt-get $ca install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*


# ---------------------------------------------------------------------------
# The commit the server is built from, which it tells its clients.  Given as
# REVISION, or read from the checkout: ``-dirty`` when a file that goes into
# the server differs from the commit, ``unknown`` without Git data (a ZIP
# download, a ``git worktree``).  .git is only mounted here, never copied.
# ---------------------------------------------------------------------------
FROM tools AS revision
ARG REVISION=""
# Not a heredoc: its lines would keep the \r of a checkout with CRLF, which
# sh does not accept.  autocrlf: such line ends are no change either.
RUN --mount=type=bind,target=/src \
    set -eu; cd /src; \
    git="git -c safe.directory=/src -c core.autocrlf=input --no-optional-locks"; \
    revision="${REVISION}"; \
    if [ -z "$revision" ]; then \
        if revision=$($git rev-parse --verify --quiet HEAD 2>/dev/null); then \
            changes=$($git status --porcelain -- pyproject.toml uv.lock gomoku.toml \
                'packages/*/pyproject.toml' packages/gomoku-fastapi/Dockerfile \
                packages/gomoku/src packages/gomoku-brain/src packages/gomoku-fastapi/src); \
            revision="$revision${changes:+-dirty}"; \
        else \
            revision=unknown; \
        fi; \
    fi; \
    echo "revision: $revision"; \
    echo "$revision" > /REVISION


FROM tools AS builder
ARG PYTHON_VERSION

# UV_COMPILE_BYTECODE: .pyc files in the image, no compile cost at start.
# UV_LINK_MODE=copy: no hardlinks across the cache mount boundary.
# UV_PYTHON_INSTALL_DIR: the managed interpreter lands where the runtime
#   stage copies it from; the venv's symlinks point there.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON=${PYTHON_VERSION} \
    UV_PYTHON_PREFERENCE=only-managed

RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv python install "${PYTHON_VERSION}"

WORKDIR /app

# Dependencies first (a cached layer that survives source edits), then the
# workspace members.  ``--package gomoku-fastapi`` installs only what that
# member reaches: gomoku + gomoku-brain, not the CLI.
COPY pyproject.toml uv.lock ./
COPY packages/gomoku/pyproject.toml packages/gomoku/pyproject.toml
COPY packages/gomoku-brain/pyproject.toml packages/gomoku-brain/pyproject.toml
COPY packages/gomoku-cli/pyproject.toml packages/gomoku-cli/pyproject.toml
COPY packages/gomoku-fastapi/pyproject.toml packages/gomoku-fastapi/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv sync --frozen --no-dev --no-install-workspace --package gomoku-fastapi
COPY packages/gomoku/ packages/gomoku/
COPY packages/gomoku-brain/ packages/gomoku-brain/
COPY packages/gomoku-fastapi/ packages/gomoku-fastapi/
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv sync --frozen --no-dev --no-editable --package gomoku-fastapi

# Plug-ins, after the locked sync so changing them rebuilds only this
# layer.  ``uv pip install`` keeps what the sync installed (gomoku-brain is
# not on PyPI; the venv's copy satisfies a plug-in's dependency on it) and
# resolves a plug-in's other dependencies from the index.
ARG PLUGINS=""
RUN --mount=type=bind,from=plugins,target=/plugins \
    --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then \
        export SSL_CERT_FILE=/run/secrets/extra_ca GIT_SSL_CAINFO=/run/secrets/extra_ca; \
    fi; \
    if [ -n "${PLUGINS}" ]; then \
        uv pip install --python /app/.venv/bin/python ${PLUGINS}; \
    fi


# ---------------------------------------------------------------------------
# Runtime: interpreter + venv, nothing else.
# ---------------------------------------------------------------------------
FROM debian:trixie-slim AS runtime
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="gomoku-api" \
      org.opencontainers.image.source="https://github.com/dominik-skorka/gomoku" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION:-unknown}"

# Non-root user.  uid 1000 matches the typical first-user uid on the host
# so bind-mounted volumes don't end up root-owned.
RUN useradd --uid 1000 --user-group --create-home --shell /bin/bash app

COPY --from=builder /opt/python /opt/python
COPY --from=builder --chown=app:app /app/.venv /app/.venv
# Ship the repository's configuration so the API serves the same brains and
# aliases as the CLI.  Mount another file over /app/gomoku.toml to
# change it without rebuilding.
COPY --chown=app:app gomoku.toml /app/gomoku.toml

WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    GOMOKU_CONFIG=/app/gomoku.toml \
    GOMOKU_BUILD_VERSION=${VERSION} \
    GOMOKU_BUILD_REVISION_FILE=/app/REVISION

# Numba uses a compiled kernel only on the CPU (name and features) it was
# compiled for, and this image runs on other machines than the one that builds
# it.  So the build and the server both compile for any CPU of the platform.
ENV NUMBA_CPU_NAME=generic \
    NUMBA_CPU_FEATURES=""

USER app

# Compile the Numba kernels at build time instead of on the first request
# (about 8 s otherwise, paid again by every new container).  Running the
# brains under the shipped config exercises the kernels the API uses,
# and Numba caches them next to the installed sources.
#
# Numba discards a cache whose recorded source timestamp differs from the
# file's current one, and image layers keep timestamps only to whole
# seconds, so the sources' sub-second timestamps are dropped *before*
# compiling; otherwise the finished image would invalidate every entry.
# scripts/check_image_kernels.sh checks that a server compiles nothing.
RUN python - <<'PY'
import os
import sysconfig

site = sysconfig.get_paths()["purelib"]
for root, _dirs, files in os.walk(site):
    for name in files:
        if name.endswith(".py"):
            path = os.path.join(root, name)
            st = os.stat(path)
            os.utime(path, (int(st.st_atime), int(st.st_mtime)))

import warnings

from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.settings import GomokuSettings
from gomoku_brain import BRAINS, PluginWarning, load_plugins, resolve_brain
from gomoku_brain.evaluate import evaluate_board

# A plug-in that does not load fails the build instead of a running server
# quietly missing a brain or a strategy.
with warnings.catch_warnings():
    warnings.simplefilter("error", PluginWarning)
    loaded = load_plugins()
print("plug-ins:", ", ".join(loaded) or "none")

settings = GomokuSettings()
# One position does not reach every kernel: the empty board reaches one for the
# opening, and the last two, positions 1 and 5 of `gomoku bench`, further ones.
positions = [
    [],
    [(7, 7), (7, 8), (8, 7), (6, 8), (9, 6), (8, 8), (6, 6), (5, 5), (9, 9), (6, 9)],
    [(7, 5), (4, 8), (10, 4), (8, 4), (4, 5), (5, 7), (8, 8), (5, 8), (5, 6), (3, 8), (2, 8), (5, 9), (3, 4), (6, 7)],
    [(4, 6), (6, 10), (5, 8), (10, 9), (9, 6), (6, 9), (6, 5), (7, 9), (8, 9), (6, 11), (6, 8)],
]
for moves in positions:
    board = Board(size=15)
    stone = Stone.BLACK
    for r, c in moves:
        board = board.place_stone(Move(row=r, col=c), stone)
        stone = stone.opponent()
    evaluate_board(board, stone)
    for name in ("threat", "alphabeta", "mcts"):
        brain_type, kwargs = resolve_brain(name, settings.brains)
        if brain_type == "mcts":
            kwargs["iterations"] = 200
        BRAINS[brain_type].brain_cls(**kwargs).get_move(board, stone)
PY

# After the slow step above, so that a new commit does not repeat it.
COPY --from=revision /REVISION /app/REVISION

EXPOSE 8000

# Liveness probe.  A slim image has no curl, but Python is right there.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

# uvicorn directly: the ``gomoku-api`` console script deliberately binds to
# 127.0.0.1 so dev runs aren't exposed to the LAN.
# * --http h11: httptools has not declared free-threading support, and
#   importing it would switch the GIL back on (see gomoku_fastapi.main.run).
# * --proxy-headers: behind the edge proxy, X-Forwarded-For becomes the
#   client address, so per-IP rate limits see real clients.  Trusted from
#   any address (FORWARDED_ALLOW_IPS) because on the website the API is
#   reachable through the proxy alone (gomoku-deploy); set it to 127.0.0.1
#   where clients connect directly.
ENV FORWARDED_ALLOW_IPS="*"
CMD ["uvicorn", "gomoku_fastapi.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--http", "h11", "--proxy-headers", "--no-server-header"]
