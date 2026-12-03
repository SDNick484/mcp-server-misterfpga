# Optional: the MCP server as a non-root container. The primary deploy is deploy/alpine/ (OpenRC).
#   docker build -f deploy/docker/Dockerfile -t mcp-server-misterfpga .
#   docker run --rm -it -v misterfpga-data:/data mcp-server-misterfpga check --host <mister ip> \
#     --ssh --ssh-key /data/mister_ed25519                      # once per MiSTer (copy the key into /data first)
#   docker run -d --name misterfpga -p 127.0.0.1:8716:8716 -v misterfpga-data:/data -e MCP_HTTP_BIND=0.0.0.0 \
#     -e CF_ACCESS_TEAM_DOMAIN=... -e CF_ACCESS_AUD=... mcp-server-misterfpga
# Binding 0.0.0.0 inside the container requires the Cloudflare Access settings (remote.py refuses otherwise).
# The container needs TCP 7497 (Zaparoo Core) and TCP 22 (SSH) to each MiSTer. There is no discovery, so
# bridge networking is enough. `track` (the play tracker) also needs the MQTT broker: run a second container
# with the same /data volume and `track` as its command.
FROM python:3.12-alpine AS builder
RUN apk add --no-cache build-base linux-headers
WORKDIR /build
COPY . .
RUN pip wheel --no-cache-dir --wheel-dir=/wheels .

FROM python:3.12-alpine
RUN addgroup -S mcp && adduser -S -G mcp -u 10001 mcp \
    && mkdir /data && chown mcp:mcp /data
COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels
USER 10001
WORKDIR /home/mcp
# config.json (the MiSTers, pinned host keys, written by `check`), the SSH private key it points to, and
# track-state.json. Save backups go to /data/backups unless MISTERFPGA_BACKUP_DIR points elsewhere.
ENV MISTERFPGA_CONFIG_DIR=/data \
    MISTERFPGA_BACKUP_DIR=/data/backups
VOLUME /data
EXPOSE 8716
# 200 while the server is up (the Access check does not apply to health routes).
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:8716/healthz || exit 1
ENTRYPOINT ["mcp-server-misterfpga"]
CMD ["serve", "--http"]
