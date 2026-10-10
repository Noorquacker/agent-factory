# Dispatcher: waits on Nextcloud Talk + Deck with plain HTTP, and only runs Claude Code
# (headless, `claude -p`) when something actually happens. See dispatcher/README.md.
FROM alpine:3.22

# Claude Code on Alpine needs libgcc, libstdc++ and the system ripgrep (USE_BUILTIN_RIPGREP=0).
# It comes from Anthropic's signed apk repo, "stable" channel (about a week behind latest).
RUN apk add --no-cache python3 tini su-exec bash curl git github-cli openssh-client \
        libgcc libstdc++ ripgrep \
 && wget -qO /etc/apk/keys/claude-code.rsa.pub https://downloads.claude.ai/keys/claude-code.rsa.pub \
 && echo "395759c1f7449ef4cdef305a42e820f3c766d6090d142634ebdb049f113168b6  /etc/apk/keys/claude-code.rsa.pub" | sha256sum -c - \
 && echo "https://downloads.claude.ai/claude-code/apk/stable" >> /etc/apk/repositories \
 && apk add --no-cache claude-code \
 && adduser -D -h /home/agent -s /bin/bash agent

ENV USE_BUILTIN_RIPGREP=0 \
    DISABLE_AUTOUPDATER=1 \
    PYTHONUNBUFFERED=1

COPY dispatcher.py /app/dispatcher.py
COPY prompts/ /app/prompts/

# The dispatcher runs as root so agents (uid "agent", spawned via su-exec) can't read its
# environment, which holds Claude's Nextcloud login password.
ENTRYPOINT ["/sbin/tini", "--", "python3", "/app/dispatcher.py"]
