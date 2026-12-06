# PeerCheck with every check, as a command line tool. GitHub Actions builds the image as
# ghcr.io/aalramadan/peercheck for amd64 and arm64.
FROM python:3.12-slim

WORKDIR /opt/peercheck
# Only the files of the package, since a working clone may also hold submissions, reviews, and reports.
COPY pyproject.toml README.md LICENSE NOTICE.md ./
COPY src src
COPY templates templates
COPY external external
# The editable install keeps src/ beside external/, where the checks find the data of other authors. The CPU build
# of PyTorch keeps the image small.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -e .

# One volume at /cache keeps the models and the DBLP database between runs. Any user may write
# there, for a run with --user.
ENV XDG_CACHE_HOME=/cache HF_HOME=/cache/huggingface
RUN mkdir -m 1777 /cache
# peercheck --gui listens on every address of the container at a fixed port, which docker run -p publishes.
ENV PEERCHECK_GUI_HOST=0.0.0.0 PEERCHECK_GUI_PORT=8765
EXPOSE 8765
# Without a command, PeerCheck checks what the folder mounted at /data holds.
WORKDIR /data
ENTRYPOINT ["peercheck"]
