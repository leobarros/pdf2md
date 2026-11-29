#!/usr/bin/env bash
# Escaneia a imagem pdf2md com Trivy (HIGH/CRITICAL corrigíveis).
#
# Requer Docker ou Podman. A imagem do Trivy é fixada por digest para
# reprodutibilidade; pode ser sobrescrita via TRIVY_IMAGE.
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
IMAGE="${1:-docker.io/nickolback/pdf2md:latest}"
ENGINE="${CONTAINER_ENGINE:-docker}"
TRIVY_IMAGE="${TRIVY_IMAGE:-aquasec/trivy:latest@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb}"
VOLUME_SUFFIX="${VOLUME_SUFFIX:-}"
CACHE_DIR="$ROOT/.cache/trivy"
CLEANUP_IMAGE="${CLEANUP_IMAGE:-0}"
WORK_DIR="$(mktemp -d "$ROOT/.container-scan.XXXXXX")"
cleanup() {
    rm -rf "$WORK_DIR"
    if [ "$CLEANUP_IMAGE" = "1" ]; then
        "$ENGINE" image rm -f "$IMAGE" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

if ! command -v "$ENGINE" >/dev/null 2>&1; then
    echo "erro: engine '$ENGINE' não encontrado no PATH" >&2
    exit 2
fi
if ! "$ENGINE" image inspect "$IMAGE" >/dev/null 2>&1; then
    echo "erro: imagem '$IMAGE' não encontrada; execute make container-build" >&2
    exit 2
fi

mkdir -p "$CACHE_DIR"
"$ENGINE" save "$IMAGE" -o "$WORK_DIR/image.tar"
cp "$ROOT/requirements.txt" "$WORK_DIR/requirements.txt"

run_trivy() {
    "$ENGINE" run --rm \
        --user "$(id -u):$(id -g)" \
        -v "$WORK_DIR:/scan${VOLUME_SUFFIX}" \
        -v "$CACHE_DIR:/cache${VOLUME_SUFFIX}" \
        -e TRIVY_CACHE_DIR=/cache \
        "$TRIVY_IMAGE" "$@"
}

echo "== Vulnerabilidades da imagem (HIGH/CRITICAL, corrigíveis) =="
status_image=0
run_trivy image --input /scan/image.tar \
    --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed \
    --no-progress --exit-code 1 || status_image=$?

echo
echo "== Vulnerabilidades das dependências Python (HIGH/CRITICAL, corrigíveis) =="
status_requirements=0
run_trivy fs --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed \
    --no-progress --exit-code 1 /scan || status_requirements=$?

if [ "$status_image" -ne 0 ] || [ "$status_requirements" -ne 0 ]; then
    echo "Falha: vulnerabilidades HIGH/CRITICAL corrigíveis encontradas." >&2
    exit 1
fi

echo "OK: nenhuma vulnerabilidade HIGH/CRITICAL corrigível encontrada."
