#!/bin/sh
set -eu

# ==============================================================================
# QNAP / Docker Updater for Miele Local Server
# Repository: https://github.com/ExcaliburDk/miele-local-server
# ==============================================================================

PATH="$PATH:/share/CACHEDEV1_DATA/.qpkg/container-station/bin:/usr/local/bin"

REPO_OWNER="${REPO_OWNER:-ExcaliburDk}"
REPO_NAME="${REPO_NAME:-miele-local-server}"
BRANCH="${BRANCH:-main}"

HOST_PORT="${HOST_PORT:-5001}"
CONTAINER_PORT="${CONTAINER_PORT:-5001}"

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
if [ -n "${PROJECT_DIR:-}" ]; then
    :
elif [ -f "$SCRIPT_DIR/Dockerfile" ]; then
    PROJECT_DIR="$SCRIPT_DIR"
elif [ -d "/share/Container/miele-local" ]; then
    PROJECT_DIR="/share/Container/miele-local"
else
    PROJECT_DIR="$SCRIPT_DIR"
fi

WORK_DIR="${WORK_DIR:-/tmp/miele-local-update.$$}"
ARCHIVE_FILE="$WORK_DIR/source.tar.gz"
DOCKER_HOME="$WORK_DIR/docker-home"
mkdir -p "$DOCKER_HOME/.docker"

cleanup() {
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT INT TERM

fail() {
    echo "ERROR: $*" >&2
    exit 1
}

SUDO=""
if HOME="$DOCKER_HOME" DOCKER_CONFIG="$DOCKER_HOME/.docker" docker info >/dev/null 2>&1; then
    SUDO=""
elif command -v sudo >/dev/null 2>&1 && sudo docker info >/dev/null 2>&1; then
    SUDO="sudo"
else
    fail "Docker is not available for this user (checked PATH=$PATH)"
fi

docker_cmd() {
    if [ -n "$SUDO" ]; then
        sudo docker "$@"
    else
        HOME="$DOCKER_HOME" DOCKER_CONFIG="$DOCKER_HOME/.docker" docker "$@"
    fi
}

# Auto-detect existing container name so Compose / Container Station and standalone installs match
if [ -z "${CONTAINER_NAME:-}" ]; then
    if docker_cmd ps -a --format '{{.Names}}' | grep -qx "miele-local"; then
        CONTAINER_NAME="miele-local"
    elif docker_cmd ps -a --format '{{.Names}}' | grep -qx "Miele-Local-Server"; then
        CONTAINER_NAME="Miele-Local-Server"
    else
        CONTAINER_NAME="miele-local"
    fi
fi

IMAGE_NAME="${IMAGE_NAME:-miele-local:latest}"

# Auto-detect existing /data mount (volume name or bind path) from running/stopped container or volume list
if [ -z "${DATA_VOLUME:-}" ]; then
    INSPECT_SRC="$(docker_cmd inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{if .Name}}{{.Name}}{{else}}{{.Source}}{{end}}{{end}}{{end}}' "$CONTAINER_NAME" 2>/dev/null || true)"
    if [ -n "$INSPECT_SRC" ]; then
        DATA_VOLUME="$INSPECT_SRC"
    elif docker_cmd volume ls --format '{{.Name}}' | grep -qx "miele-local-data"; then
        DATA_VOLUME="miele-local-data"
    elif docker_cmd volume ls --format '{{.Name}}' | grep -qx "miele-local-server-data"; then
        DATA_VOLUME="miele-local-server-data"
    else
        DATA_VOLUME="miele-local-data"
    fi
fi

echo "=========================================================="
echo " Updating Miele Local Server"
echo " Repository:  $REPO_OWNER/$REPO_NAME ($BRANCH)"
echo " Container:   $CONTAINER_NAME (Image: $IMAGE_NAME)"
echo " Data Mount:  $DATA_VOLUME"
echo " Host Port:   $HOST_PORT -> Container Port: $CONTAINER_PORT"
echo " Project Dir: $PROJECT_DIR"
echo "=========================================================="

if [ "${SKIP_DOWNLOAD:-0}" != "1" ] && command -v curl >/dev/null 2>&1 && command -v tar >/dev/null 2>&1; then
    mkdir -p "$WORK_DIR/unpacked"
    TAR_URL="https://github.com/$REPO_OWNER/$REPO_NAME/archive/refs/heads/$BRANCH.tar.gz"
    echo "Downloading latest source from GitHub..."
    if curl -fsSL "$TAR_URL" -o "$ARCHIVE_FILE"; then
        tar -xzf "$ARCHIVE_FILE" -C "$WORK_DIR/unpacked" --strip-components=1
        if [ -f "$WORK_DIR/unpacked/Dockerfile" ]; then
            echo "Updating project files in $PROJECT_DIR..."
            mkdir -p "$PROJECT_DIR"
            rm -f "$PROJECT_DIR/qnap-update.sh" 2>/dev/null || true
            cp -a "$WORK_DIR/unpacked"/. "$PROJECT_DIR"/
            chmod +x "$PROJECT_DIR/qnap-update.sh" "$PROJECT_DIR/entrypoint.sh" 2>/dev/null || true
        fi
    else
        echo "Warning: Could not download GitHub archive, building from local $PROJECT_DIR..."
    fi
fi

[ -f "$PROJECT_DIR/Dockerfile" ] || fail "Dockerfile not found in $PROJECT_DIR"

echo "Building Docker image: $IMAGE_NAME..."
if ! docker_cmd build --no-cache -t "$IMAGE_NAME" "$PROJECT_DIR"; then
    if [ -z "$SUDO" ] && command -v sudo >/dev/null 2>&1; then
        echo "Retrying Docker commands with sudo..."
        SUDO="sudo"
        docker_cmd build --no-cache -t "$IMAGE_NAME" "$PROJECT_DIR"
    else
        exit 1
    fi
fi

for old_name in "$CONTAINER_NAME" "miele-local" "Miele-Local-Server"; do
    if docker_cmd ps -a --format '{{.Names}}' | grep -qx "$old_name"; then
        echo "Stopping and removing container: $old_name..."
        docker_cmd stop "$old_name" >/dev/null 2>&1 || true
        docker_cmd rm "$old_name" >/dev/null 2>&1 || true
    fi
done

case "$DATA_VOLUME" in
    /*)
        mkdir -p "$DATA_VOLUME"
        ;;
    *)
        docker_cmd volume create "$DATA_VOLUME" >/dev/null
        ;;
esac

echo "Starting container $CONTAINER_NAME on port $HOST_PORT..."
docker_cmd run -d \
    --name "$CONTAINER_NAME" \
    --restart unless-stopped \
    --user 0:0 \
    -p "$HOST_PORT:$CONTAINER_PORT" \
    -e EXTERNAL_PORT="$HOST_PORT" \
    -e HOME_NAME="${HOME_NAME:-Miele Local Server}" \
    -v "$DATA_VOLUME:/data" \
    "$IMAGE_NAME" >/dev/null

sleep 2
docker_cmd ps --filter "name=^/${CONTAINER_NAME}$" --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
echo "Web UI:   http://<QNAP-IP>:$HOST_PORT/"
echo "API Docs: http://<QNAP-IP>:$HOST_PORT/docs"
