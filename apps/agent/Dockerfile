# Container of the coding agent (007 US5); the closed network comes from container/compose.yaml.
FROM docker.io/library/node:24.23.0-trixie@sha256:7d914ef53d195fe50cf52f47cf5c3db456b81979a83ebee005f89c88ec2a63e6

# The kernel headers of the base carry critical CVEs and nothing here runs on them; C code cannot be compiled.
RUN dpkg --purge --force-depends linux-libc-dev

WORKDIR /opt/agent
COPY container/package.json container/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force && ln -s /opt/agent/node_modules/.bin/opencode /usr/local/bin/opencode

# Owned by root, so the agent cannot change its own guards.
COPY plugins ./plugins
COPY config/opencode.json config/AGENTS.md /etc/opencode/
RUN mkdir -p /etc/agent-xdg/opencode /etc/opencode /workspace && touch /etc/agent-xdg/opencode/.gitignore

# Nothing of the repository or of the user configures the agent.
ENV XDG_CONFIG_HOME=/etc/agent-xdg \
    OPENCODE_DISABLE_PROJECT_CONFIG=1 \
    OPENCODE_DISABLE_AUTOUPDATE=1 \
    OPENCODE_DISABLE_MODELS_FETCH=1 \
    OPENCODE_DISABLE_LSP_DOWNLOAD=1 \
    OPENCODE_DISABLE_EXTERNAL_SKILLS=1 \
    OPENCODE_DISABLE_CLAUDE_CODE=1

WORKDIR /workspace
USER 1000:1000
CMD ["opencode"]
