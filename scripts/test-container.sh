#!/usr/bin/env bash
# Testa a imagem e remove a imagem/temporários ao final, inclusive em falha.
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
IMAGE="${1:-docker.io/nickolback/pdf2md:latest}"
ENGINE="${CONTAINER_ENGINE:-docker}"
RUN_FLAGS="${CONTAINER_RUN_FLAGS:---read-only --network none --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m --cap-drop ALL --security-opt no-new-privileges}"
WORK_DIR="$ROOT/.container-test"

cleanup() {
    rm -rf "$WORK_DIR"
    "$ENGINE" image rm -f "$IMAGE" >/dev/null 2>&1 || true
}
trap cleanup EXIT

rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR"
printf 'linha um\nlinha dois\n%.0s' {1..300} > "$WORK_DIR/manual.md"

read -r -a flags <<< "$RUN_FLAGS"

"$ENGINE" run --rm "$IMAGE" --version
"$ENGINE" run --rm "$IMAGE" -h >/dev/null
"$ENGINE" run --rm "${flags[@]}" \
    -u "$(id -u):$(id -g)" \
    -v "$WORK_DIR:/work" -w /work \
    "$IMAGE" split manual.md --split-size 1K --quiet
test -f "$WORK_DIR/manual_part_00.md"
echo "Imagem testada e removida: $IMAGE"
