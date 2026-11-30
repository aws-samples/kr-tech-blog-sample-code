FROM public.ecr.aws/lambda/microvms:al2023-minimal

# OS setup
RUN dnf install -y tar gzip findutils shadow-utils ca-certificates \
 && dnf clean all \
 && useradd -m -u 1000 app

# Codex
RUN curl -fsSL https://chatgpt.com/codex/install.sh -o /tmp/install-codex.sh \
 && CODEX_NON_INTERACTIVE=1 CODEX_RELEASE=0.172.0 CODEX_INSTALL_DIR=/opt/bma/bin CODEX_HOME=/opt/bma/codex \
    sh /tmp/install-codex.sh \
 && chmod -R a+rX /opt/bma \
 && rm /tmp/install-codex.sh

# CloudWatch agent
RUN arch=$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/') \
 && curl -fsSL -o /tmp/cwagent.rpm \
    https://amazoncloudwatch-agent.s3.amazonaws.com/amazon_linux/${arch}/latest/amazon-cloudwatch-agent.rpm \
 && rpm -i /tmp/cwagent.rpm \
 && rm /tmp/cwagent.rpm

# uv and Python
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/
ARG UV_DEFAULT_INDEX
ARG UV_INDEX
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_PYTHON_BIN_DIR=/usr/local/bin
RUN uv python install --default

# Application. The layout of /opt/bma is the same as the layout of this directory.
WORKDIR /opt/bma
ENV UV_COMPILE_BYTECODE=1 UV_NO_PROGRESS=1 \
    UV_DEFAULT_INDEX=${UV_DEFAULT_INDEX} UV_INDEX=${UV_INDEX}
COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev
COPY lifecycle/ lifecycle/
COPY otel/ otel/
COPY plugins/ plugins/
# Git, Node.js and Codex Security. The npm package carries the built plugin,
# so no OpenAI login is needed to install it.
ARG NODE_VERSION=24.22.3
ARG CODEX_SECURITY_VERSION=0.11.0
RUN dnf install -y git && dnf clean all \
 && arch=$(uname -m | sed 's/x86_64/x64/;s/aarch64/arm64/') \
 && curl -fsSL https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${arch}.tar.gz \
    | tar -xz -C /usr/local --strip-components=1 \
 && npm install --global --ignore-scripts @openai/codex-security@${CODEX_SECURITY_VERSION} \
 && ln -s "$(npm root --global)/@openai/codex-security/_bundled_plugin" /opt/bma/plugins/codex-security
# Scripts the pr-security-review skill runs to fetch the source and publish results
COPY scan/ scan/
RUN chmod 0755 scan/*.sh
USER app

EXPOSE 8080
CMD ["uv", "run", "--no-sync", "opentelemetry-instrument", "python", "-u", "lifecycle/server.py"]
