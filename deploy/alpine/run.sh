#!/bin/sh
# What the OpenRC services run (as user mcp-mister). Loads the environment
# file, then replaces itself with the server, so supervise-daemon watches the
# server process itself. With no arguments it's `serve --http` (the MCP
# service); mcp-server-misterfpga-track passes `track` (the play tracker).
# Run it by hand to see exactly what a service does:
#   su -s /bin/sh mcp-mister -c /opt/mcp-server-misterfpga/run.sh
#   su -s /bin/sh mcp-mister -c '/opt/mcp-server-misterfpga/run.sh track'
set -eu
ENV_FILE="${MCP_MISTERFPGA_ENV:-/etc/mcp-server-misterfpga/env}"
if [ -r "$ENV_FILE" ]; then
	set -a  # export every variable the file sets
	# shellcheck disable=SC1090
	. "$ENV_FILE"
	set +a
fi
export MISTERFPGA_CONFIG_DIR="${MISTERFPGA_CONFIG_DIR:-/var/lib/mcp-server-misterfpga}"
# The venv beside this script: /opt/mcp-server-misterfpga/venv after install.sh, or the release's own
# under ha-deploy's release mode, where this is /opt/mcp-server-misterfpga/current/run.sh (a link
# to the running release, hence readlink). `python -m`, not the venv's mcp-server-misterfpga script:
# that script names the interpreter by the path the venv was built at, and a release is built in
# one place and run from another.
here=$(dirname "$(readlink -f "$0")")
BIN="$here/venv/bin/python"
if [ "$#" -gt 0 ]; then
	exec "$BIN" -m misterfpga_mcp "$@"
fi
# MCP_SERVE_ARGS is split into words on purpose (e.g. "--dry-run --no-redact")
# shellcheck disable=SC2086
exec "$BIN" -m misterfpga_mcp serve --http ${MCP_SERVE_ARGS:-}
