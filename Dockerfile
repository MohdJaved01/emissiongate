# The EmissionGate image (ADR-0028): the engine, OpenTofu and the AWS provider, ready to run with no
# network, as a non-root user, on a read-only root filesystem. For linux/amd64 and linux/arm64.
#
#   mkdir -p out
#   docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
#     --tmpfs /tmp --user "$(id -u):$(id -g)" -v "$PWD/estate:/estate:ro" -v "$PWD/out:/work" \
#     IMAGE gate --ci --estate-dir /estate --base BASE_SHA --head HEAD_SHA
#
# Telemetry and prices are optional, in /work/data or EG_DATA_DIR. Without telemetry, utilisation is
# assumed and shown as a range; without prices, the cost is reported as unknown.
# Always pass --ci for a pull request, and mount its checkout at /estate, never at /work: without --ci
# the engine reads .env and policy.yaml from the working directory. scripts/check_image.sh runs this.
#
# Downloads are pinned: the base image by digest, OpenTofu and the provider by SHA-256 for each
# architecture, Python packages by the hashes in requirements/. The one exception is git, from Debian's
# signed repository at its current version. There is no `# syntax=` line on purpose: it would fetch a
# build frontend by a mutable tag, and the frontend interprets every pin below.
# tests/security/test_image.py checks that all this stays so.

FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS base

# --- OpenTofu and the provider mirror -------------------------------------------------------------
FROM base AS fetch-amd64
ADD --checksum=sha256:fd5382d25a14f19fd03c6190407bd1e940492b81cbf72c00a6d0743a0eba7068 \
    https://github.com/opentofu/opentofu/releases/download/v1.13.13/tofu_1.13.13_linux_amd64.zip /fetch/tofu.zip
ADD --checksum=sha256:165a8e11567121976a305d34aad552e5ee0a1f971b74f005e0afd0492b0062be \
    https://github.com/opentofu/terraform-provider-aws/releases/download/v6.75.0/terraform-provider-aws_6.75.0_linux_amd64.zip /fetch/aws.zip

FROM base AS fetch-arm64
ADD --checksum=sha256:166c14e6ac6f13425a17f6167a2871f319ce6064c010d80b20138cc9047da235 \
    https://github.com/opentofu/opentofu/releases/download/v1.13.13/tofu_1.13.13_linux_arm64.zip /fetch/tofu.zip
ADD --checksum=sha256:3bbc7c2777b9cd86aa56a8c5c7fe6c2eb5db3fcfdca3b4b4325e369ba59e0062 \
    https://github.com/opentofu/terraform-provider-aws/releases/download/v6.75.0/terraform-provider-aws_6.75.0_linux_arm64.zip /fetch/aws.zip

FROM fetch-${TARGETARCH} AS tools
ARG TARGETARCH
# The mirror holds the provider unpacked, so tofu links to it instead of copying 800 MB each run.
RUN set -eux; \
    mirror="/out/opt/tofu-providers/registry.opentofu.org/hashicorp/aws/6.75.0/linux_${TARGETARCH}"; \
    mkdir -p "$mirror" /out/usr/local/bin /out/usr/share/doc/opentofu; \
    python -m zipfile -e /fetch/tofu.zip /fetch/tofu; \
    python -m zipfile -e /fetch/aws.zip "$mirror"; \
    mv /fetch/tofu/tofu /out/usr/local/bin/tofu; \
    mv /fetch/tofu/LICENSE /out/usr/share/doc/opentofu/LICENSE; \
    chmod 0755 /out/usr/local/bin/tofu "$mirror/terraform-provider-aws"; \
    test -s "$mirror/LICENSE"

# --- The engine, from the lock ----------------------------------------------------------------------
FROM base AS engine
WORKDIR /src
COPY requirements/ requirements/
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --require-hashes --only-binary :all: -r requirements/runtime.txt \
 && python -m venv /build \
 && /build/bin/pip install --require-hashes --only-binary :all: -r requirements/build.txt
COPY pyproject.toml README.md LICENSE NOTICE THIRD_PARTY.md ./
COPY src/ src/
RUN /build/bin/pip wheel --no-deps --no-build-isolation -w /dist . \
 && /opt/venv/bin/pip install --no-deps /dist/*.whl \
 && /opt/venv/bin/pip check \
 && rm -rf /opt/venv/bin/pip* /opt/venv/lib/python3.13/site-packages/pip*

# --- The image ---------------------------------------------------------------------------------------
FROM base
LABEL org.opencontainers.image.title="EmissionGate" \
      org.opencontainers.image.description="Carbon at merge time: a deterministic gate for infrastructure pull requests" \
      org.opencontainers.image.source="https://github.com/MohdJaved01/emissiongate"
# git reads the pull request's commits. Nothing is installed at run time, so pip and ensurepip go.
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y -q pip \
 && rm -rf /usr/local/lib/python3.13/ensurepip \
 && groupadd --gid 65532 emissiongate \
 && useradd --uid 65532 --gid 65532 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin emissiongate \
 && install -d -o emissiongate -g emissiongate /work \
 && git config --system safe.directory /estate \
 && git config --system --add safe.directory /src
COPY --from=tools /out/ /
COPY --from=engine /opt/venv /opt/venv
# The notices of the Go modules inside the two binaries, which their archives do not carry (ADR-0059).
COPY third_party/go-notices.txt /usr/share/doc/emissiongate/
# git refuses a repository owned by another user, so only the mount points for a checkout are named safe:
# /estate, and /src, where pre-commit mounts it.
# HOME is a tmpfs: with a read-only root, /tmp and /work are the only places to write.
ENV PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin \
    HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EG_TOFU_BIN=/usr/local/bin/tofu \
    EG_TOFU_PLUGIN_DIR=/opt/tofu-providers
USER 65532:65532
WORKDIR /work
ENTRYPOINT ["emissiongate"]
CMD ["--help"]
