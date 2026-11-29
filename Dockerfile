#
# pdf2md em container leve, multi-arquitetura (amd64/arm64).
#
# Builder: Chainguard Python (dev) para gerar um binário PyInstaller.
# Runtime: Chainguard glibc-dynamic, distroless, sem shell e sem gerenciador
# de pacotes. O GNU split é copiado do builder com as bibliotecas necessárias.
#
# As imagens podem ser substituídas por tags/digests atualizados:
#   docker build --build-arg BUILDER_IMAGE=... --build-arg RUNTIME_IMAGE=...
#
# Arquiteturas suportadas: linux/amd64 e linux/arm64 (64 bits).
# NÃO há suporte a 32 bits: o PyMuPDF não publica wheels Linux i386/armv7 e
# as imagens Chainguard são apenas amd64/arm64. Veja README.md.

ARG BUILDER_IMAGE=cgr.dev/chainguard/python:latest-dev@sha256:1689a3c901b8161dc118eca7fce9c0705fdd92c7b2ee373a27d229fcabe79fee
ARG RUNTIME_IMAGE=cgr.dev/chainguard/glibc-dynamic:latest@sha256:92f18a7d6956f570a5ebe603c65a7d44ed936f25bed1e392456fbeb74a5ab53a

FROM ${BUILDER_IMAGE} AS builder

USER root

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /src

# coreutils fornece o GNU split; binutils auxilia o PyInstaller na análise
# das bibliotecas do binário.
RUN apk add --no-cache coreutils=9.12-r8 binutils=2.47-r4

# O pacote glibc da Chainguard não inclui o script ldd. O PyInstaller precisa
# dele para resolver bibliotecas; o loader glibc oferece a mesma informação
# via --list, então criamos um shim mínimo no estágio de build.
RUN loader="$(ls /usr/lib/ld-linux-*.so.* | head -n 1)" && \
    printf '#!/bin/sh\nexec "%s" --list "$@"\n' "$loader" > /usr/local/bin/ldd && \
    chmod +x /usr/local/bin/ldd

COPY requirements.txt requirements-dev.txt ./
RUN python -m pip install --no-cache-dir -r requirements-dev.txt

COPY pdf2md.py ./

RUN pyinstaller --clean --noconfirm --onefile --name pdf2md \
    --distpath /out/dist \
    --workpath /out/work \
    --specpath /out/spec \
    --collect-all pymupdf4llm \
    --collect-all pymupdf \
    --collect-all tabulate \
    --copy-metadata pymupdf \
    --copy-metadata pymupdf4llm \
    pdf2md.py

# Prepara o GNU split e suas bibliotecas dinâmicas para o runtime distroless.
RUN install -d /out/coreutils/lib && \
    cp -a /usr/bin/coreutils /out/coreutils/split && \
    cp -a \
        /usr/lib/libcrypto.so.4 \
        /usr/lib/libbrotli*.so.1* \
        /usr/lib/libselinux.so.1 \
        /usr/lib/libacl.so.1* \
        /usr/lib/libattr.so.1* \
        /usr/lib/libpcre2-8.so.0* \
        /usr/lib/libz.so.1* \
        /out/coreutils/lib/


FROM ${RUNTIME_IMAGE} AS runtime

ARG UID=65532
ARG GID=65532

LABEL org.opencontainers.image.title="pdf2md" \
      org.opencontainers.image.description="Conversor incremental de PDFs extensos para Markdown fatiado" \
      org.opencontainers.image.vendor="pdf2md"

ENV HOME=/tmp \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PATH=/usr/local/bin:/usr/bin:/bin \
    PYTHONUTF8=1 \
    TMPDIR=/tmp

WORKDIR /work

COPY --from=builder /out/dist/pdf2md /usr/local/bin/pdf2md
COPY --from=builder /out/coreutils/split /usr/local/bin/split
COPY --from=builder /out/coreutils/lib/ /usr/lib/
COPY THIRD_PARTY_NOTICES.md /usr/share/licenses/pdf2md/THIRD_PARTY_NOTICES.md

USER ${UID}:${GID}
STOPSIGNAL SIGINT

ENTRYPOINT ["/usr/local/bin/pdf2md"]
