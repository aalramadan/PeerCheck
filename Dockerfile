# PeerCheck with every check, as a command line tool. GitHub Actions builds the image as
# ghcr.io/aalramadan/peercheck for amd64 and arm64.

# Hallucinator releases its CLI for Linux only on x86-64, therefore the image compiles the copy of its source in
# external/ on each architecture. MuPDF in the CLI needs fontconfig and libclang.
FROM rust:1-slim-bookworm AS hallucinator
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential pkg-config libclang-dev libfontconfig1-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY external/hallucinator/hallucinator-rs .
RUN cargo build --release --locked -p hallucinator-cli

FROM python:3.12-slim

# Java runs the SIGSOFT checker, and Perl with poppler runs banal, the format analyzer of HotCRP.
RUN apt-get update \
    && apt-get install -y --no-install-recommends default-jre-headless perl poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/peercheck
# Only the files of the package, since a working clone may also hold submissions, reviews, and reports.
COPY pyproject.toml README.md LICENSE NOTICE.md ./
COPY src src
COPY templates templates
COPY external external
# The editable install keeps src/ beside external/, where the checks find the tools of other authors. The CPU build
# of PyTorch keeps the image small.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -e .

COPY --from=hallucinator /src/target/release/hallucinator-cli /opt/hallucinator/hallucinator-cli
ENV PEERCHECK_HALLUCINATOR=/opt/hallucinator/hallucinator-cli

# One volume at /cache keeps the models and the DBLP database between runs. Any user may write
# there, for a run with --user.
ENV XDG_CACHE_HOME=/cache HF_HOME=/cache/huggingface
RUN mkdir -m 1777 /cache
# peercheck --gui listens on every address of the container at a fixed port, which docker run -p publishes.
ENV PEERCHECK_GUI_HOST=0.0.0.0 PEERCHECK_GUI_PORT=8765
EXPOSE 8765
WORKDIR /data
ENTRYPOINT ["peercheck"]
CMD ["--help"]
