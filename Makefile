# Makefile do pdf2md
#
# INSTALAÇÃO:
#   make install instala em /usr/local/bin/pdf2md.
#   Como usuário normal, o alvo chama sudo -v e solicita a senha.
#   Para testes/staging, use DESTDIR: a cópia é feita sem sudo.
#
# Build, testes e caches continuam isolados no workspace.
#
# Alvos principais:
#   make setup     cria o venv e instala as dependências
#   make test      executa a suíte pytest
#   make build     gera dist/pdf2md com PyInstaller
#   make install   instala em /usr/local/bin/pdf2md (senha via sudo)

SHELL := /bin/bash
.DEFAULT_GOAL := help

PROJECT_ROOT := $(shell realpath -m -- "$(CURDIR)")
PYTHON ?= python3
VENV ?= $(PROJECT_ROOT)/.venv
PY := $(VENV)/bin/python
PIP := $(PY) -m pip
PYINSTALLER := $(VENV)/bin/pyinstaller
DEPS_STAMP := $(VENV)/.pdf2md-deps

# Mantém caches e artefatos temporários dentro do workspace.
CACHE_DIR := $(PROJECT_ROOT)/.cache
PYTEST_TMP := $(PROJECT_ROOT)/.pytest-tmp
export PIP_CACHE_DIR := $(CACHE_DIR)/pip
export PYINSTALLER_CONFIG_DIR := $(CACHE_DIR)/pyinstaller

PREFIX ?= /usr/local
BINDIR ?= $(PREFIX)/bin
DESTDIR ?=
INSTALL ?= install
SUDO ?= sudo
INSTALL_DIR := $(abspath $(DESTDIR)$(BINDIR))

# Usa sudo apenas para instalação no sistema (sem DESTDIR). Em staging,
# ou quando já se é root, a cópia é feita diretamente.
ifeq ($(DESTDIR),)
  ifeq ($(shell id -u),0)
    PRIVILEGE :=
  else
    PRIVILEGE := $(SUDO)
  endif
else
  PRIVILEGE :=
endif

APP := pdf2md
BIN := $(PROJECT_ROOT)/dist/$(APP)
TARGET := $(INSTALL_DIR)/$(APP)

CONTAINER_ENGINE ?= docker
CONTAINER_IMAGE ?= docker.io/nickolback/pdf2md:latest
CONTAINER_PLATFORMS ?= linux/amd64,linux/arm64
CONTAINER_RUN_FLAGS ?= --read-only --network none \
	--tmpfs /tmp:rw,exec,nosuid,nodev,size=256m \
	--cap-drop ALL --security-opt no-new-privileges

.PHONY: help setup check-python test build install uninstall clean clean-venv distclean \
	container-build container-test container-scan container-clean container-clean-all container-push

help:
	@printf '%s\n' \
		'pdf2md - Makefile' \
		'' \
		'Uso:' \
		'  make setup       Cria o venv e instala requirements-dev.txt' \
		'  make test        Executa a suíte pytest' \
		'  make build       Gera o binário único dist/pdf2md' \
		'  make install     Instala em /usr/local/bin/pdf2md (sudo pede senha)' \
		'  make uninstall   Remove /usr/local/bin/pdf2md (sudo pede senha)' \
		'  make container-build  Gera a imagem $(CONTAINER_IMAGE)' \
		'  make container-test   Testa a imagem em runtime endurecido' \
		'  make container-scan   Escaneia HIGH/CRITICAL com Trivy' \
		'  make container-push   Testa, escaneia e envia multiarch ao Docker Hub' \
		'  make container-clean  Remove imagem do projeto e temporários' \
		'  make container-clean-all  Remove também bases/Trivy e caches' \
		'  make clean       Remove artefatos de build/teste/cache' \
		'  make clean-venv  Remove também o diretório .venv' \
		'' \
		'Variáveis:' \
		'  PYTHON=$(PYTHON)' \
		'  VENV=$(VENV)' \
		'  PREFIX=$(PREFIX)' \
		'  BINDIR=$(BINDIR)' \
		'  DESTDIR=$(DESTDIR)' \
		'  SUDO=$(SUDO)' \
		'  INSTALL_DIR=$(INSTALL_DIR)' \
		'  CONTAINER_ENGINE=$(CONTAINER_ENGINE)' \
		'  CONTAINER_IMAGE=$(CONTAINER_IMAGE)' \
		'  CONTAINER_PLATFORMS=$(CONTAINER_PLATFORMS)' \
		'' \
		'Exemplos:' \
		'  make test' \
		'  make install' \
		'  make install DESTDIR=$$PWD/.stage PREFIX=/usr/local   # teste sem sudo' \
		'  make container-build && make container-scan' \
		'  docker login && make container-push'

# Valida a versão antes de criar o ambiente.
check-python:
	@$(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || { \
		echo "erro: Python 3.11+ é necessário (encontrado: $$($(PYTHON) --version 2>&1))" >&2; \
		exit 1; \
	}

$(PY):
	@echo "Criando ambiente virtual em $(VENV)..."
	$(PYTHON) -m venv "$(VENV)"
	$(PIP) install --upgrade pip

$(DEPS_STAMP): requirements.txt requirements-dev.txt | $(PY)
	@echo "Instalando dependências de runtime, teste e build..."
	$(PIP) install -r requirements-dev.txt
	@touch "$@"

setup: check-python $(DEPS_STAMP)
	@echo "Ambiente pronto: $$($(PY) --version)"

test: setup
	@status=0; \
	$(PY) -m pytest -q --basetemp="$(PYTEST_TMP)" || status=$$?; \
	rm -rf "$(PYTEST_TMP)"; \
	exit $$status

build: setup
	$(PYINSTALLER) --clean --noconfirm --onefile --name $(APP) \
		--collect-all pymupdf4llm \
		--collect-all pymupdf \
		--collect-all tabulate \
		--copy-metadata pymupdf \
		--copy-metadata pymupdf4llm \
		pdf2md.py

# Permite que "make install" use um binário já atualizado sem recompilar.
$(BIN): pdf2md.py $(DEPS_STAMP)
	@$(MAKE) --no-print-directory build

container-build:
	$(CONTAINER_ENGINE) build -t "$(CONTAINER_IMAGE)" .

container-test: container-build
	CONTAINER_ENGINE="$(CONTAINER_ENGINE)" \
	CONTAINER_RUN_FLAGS="$(CONTAINER_RUN_FLAGS)" \
	./scripts/test-container.sh "$(CONTAINER_IMAGE)"

container-scan: container-build
	CLEANUP_IMAGE=1 CONTAINER_ENGINE="$(CONTAINER_ENGINE)" \
	./scripts/scan-container.sh "$(CONTAINER_IMAGE)"

container-clean:
	@rm -rf "$(PROJECT_ROOT)/.container-test" "$(PROJECT_ROOT)"/.container-scan.*
	@$(CONTAINER_ENGINE) image rm -f "$(CONTAINER_IMAGE)" >/dev/null 2>&1 || true
	@$(CONTAINER_ENGINE) network rm pdf2md_default >/dev/null 2>&1 || true
	@echo "Imagem do projeto e temporários removidos."

container-clean-all: container-clean
	@for image in \
		cgr.dev/chainguard/python:latest-dev \
		cgr.dev/chainguard/python:latest \
		cgr.dev/chainguard/glibc-dynamic:latest \
		aquasec/trivy:latest; do \
		$(CONTAINER_ENGINE) image rm -f "$$image" >/dev/null 2>&1 || true; \
	done
	@rm -rf "$(CACHE_DIR)/trivy" "$(PROJECT_ROOT)/.trivy-cache"
	@$(CONTAINER_ENGINE) builder prune -af >/dev/null 2>&1 || true
	@echo "Imagens de build/scan e caches de container removidos."

container-push: container-test container-scan
	@test -n "$(CONTAINER_IMAGE)" || { echo "erro: CONTAINER_IMAGE não definido" >&2; exit 1; }
	@echo "Publicando $(CONTAINER_IMAGE) para $(CONTAINER_PLATFORMS)..."
	$(CONTAINER_ENGINE) buildx build \
		--platform "$(CONTAINER_PLATFORMS)" \
		-t "$(CONTAINER_IMAGE)" \
		--push .
	@$(MAKE) --no-print-directory container-clean-all

install: $(BIN)
	@test -n "$(BINDIR)" || { echo "erro: BINDIR não definido" >&2; exit 1; }
ifneq ($(PRIVILEGE),)
	@echo "Instalando em $(TARGET)."
	@echo "O sudo solicitará a senha do usuário."
	@$(PRIVILEGE) -v || exit 1
endif
	@if [ ! -d "$(INSTALL_DIR)" ]; then \
		$(PRIVILEGE) $(INSTALL) -d -m 0755 "$(INSTALL_DIR)"; \
	fi
	$(PRIVILEGE) $(INSTALL) -m 0755 "$(BIN)" "$(TARGET)"
	@echo "Instalado: $(TARGET)"
	@if [ -z "$(DESTDIR)" ]; then \
		"$(TARGET)" --version; \
		echo "Execute 'hash -r' ou abra um novo shell para atualizar o PATH."; \
	else \
		echo "Staging (sem sudo): $(TARGET)"; \
	fi

uninstall:
	@if [ ! -e "$(TARGET)" ]; then \
		echo "Nada a remover em $(TARGET)"; \
		exit 0; \
	fi
ifneq ($(PRIVILEGE),)
	@echo "Removendo $(TARGET). O sudo solicitará a senha se necessário."
	@$(PRIVILEGE) -v || exit 1
endif
	@$(PRIVILEGE) rm -f "$(TARGET)"
	@echo "Removido: $(TARGET)"

clean:
	rm -rf "$(PROJECT_ROOT)/build" "$(PROJECT_ROOT)/dist" \
		"$(PROJECT_ROOT)/pdf2md.spec" "$(PROJECT_ROOT)/__pycache__" \
		"$(PROJECT_ROOT)/.pytest_cache" "$(PROJECT_ROOT)/.pytest-tmp" \
		"$(CACHE_DIR)" "$(PROJECT_ROOT)/.container-test" \
		"$(PROJECT_ROOT)"/.container-scan.*
	@find . -maxdepth 2 -type f -name '*.py[co]' -delete 2>/dev/null || true
	@echo "Artefatos de build/teste/cache removidos."

clean-venv:
	rm -rf "$(VENV)"
	@echo "Ambiente virtual removido: $(VENV)"

distclean: clean clean-venv
