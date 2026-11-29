# pdf2md

CLI em Python para converter PDFs extensos (manuais com milhares de páginas e
centenas de megabytes) em Markdown limpo, estruturado e fatiado para ingestão
em LLMs, NotebookLM, Obsidian e bases de conhecimento.

O foco do projeto é **previsibilidade de memória** e **operação segura**:
o PDF é aberto uma vez, o conteúdo é convertido em lotes de páginas, a saída é
gravada incrementalmente e o fatiamento usa o GNU `split` em uma área de
staging antes de publicar os arquivos finais.

## Estrutura do projeto

```text
pdf2md/
├── pdf2md.py              # domínio + infraestrutura + CLI (arquivo único)
├── test_pdf2md.py         # suíte pytest
├── requirements.txt       # dependências de runtime fixadas
├── requirements-dev.txt   # pytest + PyInstaller fixados
├── Makefile               # setup, testes, build e instalação em /usr/local
├── Dockerfile             # imagem Chainguard multi-arquitetura
├── docker-compose.yml     # execução segura via Docker/Podman Compose
├── compose.podman.yml     # override rootless para Podman
├── scripts/
│   ├── scan-container.sh  # scan Trivy + limpeza
│   └── test-container.sh  # smoke test + limpeza automática
├── .github/workflows/
│   ├── container.yml      # CI multi-arquitetura + scan
│   └── dockerhub-description.yml  # README -> Docker Hub
├── THIRD_PARTY_NOTICES.md # licenças dos componentes da imagem
├── AGENTS.md              # políticas permanentes do projeto
└── README.md
```

O `pdf2md.py` mantém as camadas separadas por classes/funções:

| Componente | Responsabilidade |
| --- | --- |
| `PageSpec` | parsing compacto e validação de `--pages` |
| `sanitize_markdown` | remoção de HTML residual, normalização e proteção de código |
| `DocumentHeaderDetector` | detecção única de headings por tamanho de fonte |
| `PdfToMarkdownConverter` | conversão incremental PDF → Markdown |
| `LinuxSplitter` | validação do ambiente e chamada segura ao `split` |
| `build_parser` / `main` | interface CLI e tradução de erros em exit codes |

## Requisitos

- Python 3.11 ou superior (validado em Debian 13).
- Linux com GNU coreutils apenas para `--split-size`.
- Nenhuma dependência de UI (argparse puro, sem Rich/Typer).
- PyMuPDF (`pymupdf`) e `pymupdf4llm` para conversão.

## Política de instalação

Build, testes e caches permanecem isolados no workspace. A única exceção
autorizada é a instalação do executável em:

```text
/usr/local/bin/pdf2md
```

O alvo `make install` usa `sudo` quando executado por um usuário normal e
solicita a senha. Nenhuma outra alteração no sistema é realizada. As regras
permanentes estão registradas em [AGENTS.md](AGENTS.md).

Para testes, use um `DESTDIR` local; nesse caso o Makefile **não** chama
`sudo` e nada é copiado para `/usr/local`.

## Instalação para desenvolvimento

O suporte a `venv` deve ser fornecido pelo ambiente. Este projeto não executa
instalação de pacotes do sistema.

```bash
cd /caminho/para/pdf2md
python3 -m venv .venv
source .venv/bin/activate
PIP_CACHE_DIR="$PWD/.cache/pip" python -m pip install --upgrade pip
PIP_CACHE_DIR="$PWD/.cache/pip" python -m pip install -r requirements-dev.txt
```

Para instalar apenas o runtime:

```bash
PIP_CACHE_DIR="$PWD/.cache/pip" pip install -r requirements.txt
```

## Instalação e build com Makefile

O [Makefile](Makefile) automatiza a criação do ambiente, os testes, o build e
a instalação do binário.

```bash
# Lista todos os alvos e variáveis
make help

# Cria o .venv e instala requirements-dev.txt
make setup

# Executa a suíte com temporários dentro do projeto
make test

# Gera dist/pdf2md
make build

# Instala em /usr/local/bin/pdf2md; o sudo solicita a senha
make install

# Staging de teste (sem sudo e sem tocar em /usr/local)
make install DESTDIR="$PWD/.stage" PREFIX=/usr/local

# Remoção e limpeza
make uninstall      # remove /usr/local/bin/pdf2md via sudo
make clean          # remove build/, dist/, caches
make clean-venv     # remove o .venv
make distclean      # clean + clean-venv
```

Variáveis úteis:

| Variável | Padrão | Uso |
| --- | --- | --- |
| `PYTHON` | `python3` | interpretador usado para criar o venv |
| `VENV` | `$(CURDIR)/.venv` | diretório do ambiente virtual |
| `PREFIX` | `/usr/local` | prefixo de instalação |
| `BINDIR` | `$(PREFIX)/bin` | diretório final do executável |
| `DESTDIR` | vazio | raiz de staging; quando preenchido, não usa sudo |
| `SUDO` | `sudo` | comando de elevação usado na instalação |

O alvo `install` recompila automaticamente se `dist/pdf2md` estiver ausente ou
desatualizado em relação a `pdf2md.py` e às dependências. Execute
**`make install` sem `sudo`**: o próprio Makefile chama `sudo -v`, solicita a
senha e copia o binário. `sudo make install` também funciona, mas não solicita
a senha novamente e pode compilar como root; por isso não é o fluxo
recomendado.

## Uso

### Qual comando usar?

| Você tem | O que quer fazer | Comando |
| --- | --- | --- |
| `manual.pdf` | converter em Markdown | `pdf2md manual.pdf` |
| `manual.pdf` | converter e fatiar | `pdf2md manual.pdf --split-size 8M` |
| `manual.md` | fatiar um Markdown existente | `pdf2md split manual.md --split-size 8M` |
| `manual.md` | fatiar em outro diretório | `pdf2md split manual.md --split-size 8M --output-dir partes` |

Regra prática: **entrada `.pdf` usa o modo de conversão; entrada `.md` usa
`pdf2md split`**. Para a ajuda completa, use `pdf2md -h`; para as opções de
fatiamento de Markdown, use `pdf2md split -h`.

Executar o comando sem argumentos é um atalho para a ajuda:

```bash
pdf2md          # equivale a pdf2md -h
pdf2md split    # equivale a pdf2md split -h
```

```bash
# Conversão simples: gera manual.md ao lado do PDF
pdf2md manual.pdf

# Teste rápido das 100 primeiras páginas, sem limpeza
pdf2md manual.pdf --pages 0-99 --no-clean

# Conversão com limpeza explícita e arquivo de saída
pdf2md manual.pdf -o manual.md --clean

# Lotes menores para reduzir ainda mais o pico de RAM
pdf2md manual.pdf --batch-size 16

# Fatiamento em partes de até 8 MB (ideal para upload no NotebookLM)
pdf2md manual.pdf --split-size 8M

# Fatiar e manter também o Markdown monolítico
pdf2md manual.pdf --split-size 8M --keep-full

# Fatiar um Markdown JÁ EXISTENTE (não é PDF)
pdf2md split azure_entra_id.md --split-size 8M

# Fatiar um .md existente em outro diretório
pdf2md split azure_entra_id.md --split-size 8M --output-dir partes

# Substituir saída e partes de execuções anteriores
pdf2md manual.pdf --split-size 8M --overwrite

# Silenciar o progresso (erros e resumo continuam)
pdf2md manual.pdf --quiet
```

### Já tenho um `.md`: como fatiar?

Use o subcomando **`split`**. Ele não abre nem converte PDF; ele apenas divide
um Markdown existente com o GNU `split`.

```bash
pdf2md split azure_entra_id.md --split-size 1M
```

Resultado no mesmo diretório:

```text
azure_entra_id_part_00.md
azure_entra_id_part_01.md
azure_entra_id_part_02.md
...
```

O arquivo `azure_entra_id.md` **nunca é removido** no modo `split`.

Opções:

| Opção | Efeito |
| --- | --- |
| `--split-size 1M` | tamanho máximo aproximado de cada parte (obrigatório) |
| `-o DIR`, `--output-dir DIR` | diretório das partes; criado se necessário |
| `--prefix PREFIXO` | prefixo literal; padrão `<stem>_part_` |
| `--overwrite` | substitui partes anteriores com o mesmo prefixo |
| `-q`, `--quiet` | silencia o progresso, mantendo o resumo |

Exemplos:

```bash
# Partes em ./partes/, mantendo o nome padrão
pdf2md split azure_entra_id.md --split-size 1M --output-dir partes

# Nomes personalizados: capitulo_00.md, capitulo_01.md, ...
pdf2md split azure_entra_id.md --split-size 1M --prefix capitulo_

# Ajuda específica do subcomando
pdf2md split --help
```

> **Erro comum:** `pdf2md azure_entra_id.md --split-size 1M` está no modo de
> conversão, que espera um PDF. Para um `.md` existente, use
> `pdf2md split azure_entra_id.md --split-size 1M`.

### Progresso e estatísticas

Em terminal interativo, a conversão exibe uma única barra verde atualizada no
lugar, no estilo Oh My Bash:

```text
Convertendo [████████████░░░░░░░░░░░░] 52.5% | 384/732 páginas | 01:01 | ETA 00:49
```

O progresso não imprime mais uma linha por lote. Em pipes, arquivos de log ou
ambientes sem TTY, são emitidos apenas marcos de 25%; `--quiet` remove o
progresso por completo. A detecção de cores respeita `NO_COLOR` e `TERM=dumb`;
`FORCE_COLOR=1` força ANSI quando necessário.

Ao final, o resumo em `stdout` mostra caminho, tamanho, páginas convertidas,
tempo total, velocidade em páginas/s e informações do fatiamento, quando
aplicável.

### Seleção de páginas (`--pages`)

Os índices são **0-based e inclusivos**, iguais aos usados pela API do
PyMuPDF. Portanto:

- `0-99` seleciona as 100 primeiras páginas;
- `1,5,10-20` seleciona páginas isoladas e o intervalo 10–20;
- páginas fora do PDF são rejeitadas com exit code `2`.

### Fatiamento durante a conversão (`--split-size`)

Esta seção vale para o fluxo **PDF → Markdown**. O `--split-size` aqui fatia
o Markdown recém-gerado. Para um `.md` que já existe, use
[`pdf2md split`](#já-tenho-um-md-como-fatiar).

O comando equivalente executado, sem `shell=True`, é:

```text
split -C 8M -d --additional-suffix=.md manual.md manual_part_
```

As partes são publicadas como `manual_part_00.md`, `manual_part_01.md`, etc.
no mesmo diretório da saída. Requisitos e comportamento:

- o ambiente precisa ser Linux e o binário `split` precisa estar no `PATH`;
- o split é executado em um diretório temporário no mesmo filesystem e as
  partes só são movidas para o destino após sucesso;
- por padrão o Markdown monolítico é removido **somente após** o split
  bem-sucedido; use `--keep-full` para preservá-lo;
- se o split falhar, o Markdown completo é preservado para recuperação;
- `--overwrite` substitui partes antigas e remove partes obsoletas de uma
  divisão anterior com o mesmo prefixo;
- `split -C` opera em bytes e prefere quebras de linha: uma linha individual
  maior que o limite pode ser dividida no meio. Escolha um tamanho
  confortavelmente maior que a maior linha do Markdown.

## Como a memória é controlada

1. `pymupdf.open()` abre o documento sem carregar todas as páginas de uma vez.
2. `pymupdf4llm.to_markdown(..., pages=lote)` processa apenas o lote atual
   (padrão: 32 páginas; máximo configurável: 500).
3. Cada lote é sanitizado e gravado imediatamente em um arquivo temporário.
4. O `DocumentHeaderDetector` faz uma única varredura de fontes para mapear
   headings. O `pymupdf4llm` criaria um `IdentifyHeaders` novo a cada chamada,
   varrendo o documento inteiro a cada lote — o que seria O(n²) em PDFs longos.
5. Imagens não são renderizadas nem embutidas (`ignore_images=True`); o foco é
   texto, tabelas e estrutura.
6. Ao final, `os.replace()` publica o Markdown atomicamente.

## Limpeza de Markdown

Ativada por padrão, `--clean`:

- remove tags HTML residuais conhecidas (`<sup>`, `<b>`, `<spu>`, `<span>`,
  `<div>`, `<o:p>`, etc.);
- remove comentários HTML;
- converte `<br>`/`<hr>` e fechamentos de blocos em quebras coerentes;
- desescapa entidades HTML (`&amp;` → `&`) e normaliza espaços não separáveis;
- colapsa três ou mais quebras de linha em uma única linha em branco;
- preserva blocos de código cercados e código inline, inclusive quando contêm
  HTML literal.

`--no-clean` mantém a saída bruta (apenas normaliza CRLF/CR e a quebra final).

## Tratamento de erros e exit codes

| Código | Significado |
| --- | --- |
| `0` | sucesso |
| `1` | erro de I/O, PDF inválido/corrompido/protegido, disco cheio ou falha de conversão/split |
| `2` | argumento inválido, dependência ausente ou plataforma incompatível |
| `130` | interrupção manual (Ctrl+C) |

Mensagens de progresso vão para `stderr`; o resumo final vai para `stdout`.
Use `--quiet` para silenciar apenas o progresso. Defina `PDF2MD_DEBUG=1` para
obter traceback em erros inesperados.

PDFs digitalizados sem camada de texto não são convertidos: o programa emite
um erro claro sugerindo OCR. O projeto não executa OCR por conta própria.

## Testes

```bash
make test
# ou, com o ambiente já ativo:
source .venv/bin/activate
python -m pytest -q --basetemp=.pytest-tmp
```

A suíte cobre conversão real de uma fixture PDF em lotes, headings reutilizados,
sanitização, preservação de código, parsing de páginas/tamanhos, chamada exata
ao `split`, falhas do subprocesso, SO não Linux, arquivos ausentes, saída
existente e argumentos inválidos.

Para rodar apenas um grupo:

```bash
python -m pytest -q --basetemp=.pytest-tmp test_pdf2md.py -k split
python -m pytest -q --basetemp=.pytest-tmp test_pdf2md.py -k sanitize
```

## Build do binário único (PyInstaller)

A forma mais simples é `make build`. O comando manual equivalente é:

Execute o build em uma máquina Linux compatível com o destino (mesma
arquitetura; para Debian 13, gere em Debian 13 ou em ambiente com glibc
compatível).

```bash
source .venv/bin/activate

PYINSTALLER_CONFIG_DIR="$PWD/.cache/pyinstaller" \
pyinstaller --clean --noconfirm --onefile --name pdf2md \
  --collect-all pymupdf4llm \
  --collect-all pymupdf \
  --collect-all tabulate \
  --copy-metadata pymupdf \
  --copy-metadata pymupdf4llm \
  pdf2md.py
```

O executável será gerado em `dist/pdf2md`. Teste o binário antes de instalar:

```bash
./dist/pdf2md --version
./dist/pdf2md --help
./dist/pdf2md manual.pdf --pages 0-9 -o ./manual-teste.md
```

### Instalação em `/usr/local/bin`

Fluxo recomendado, executado como usuário normal:

```bash
make build
make install
```

O `make install`:

1. Compila se necessário.
2. Mostra o destino `/usr/local/bin/pdf2md`.
3. Executa `sudo -v`, solicitando a senha do usuário no terminal.
4. Copia o binário com modo `0755`.
5. Executa `pdf2md --version` para confirmar a instalação.

Depois:

```bash
hash -r
pdf2md --version
```

Para validar a instalação sem tocar no sistema, use staging:

```bash
make install DESTDIR="$PWD/.stage" PREFIX=/usr/local
"$PWD/.stage/usr/local/bin/pdf2md" --version
```

Nesse modo de teste, o `DESTDIR` é preenchido e o Makefile **não** executa
`sudo`. Para remover a instalação do sistema:

```bash
make uninstall
```

O `make uninstall` também solicita a senha via sudo quando necessário.

Observações de empacotamento:

- `--collect-all` é necessário para incluir as bibliotecas nativas do PyMuPDF
  e os módulos internos do `pymupdf4llm`.
- `--copy-metadata` evita falhas de verificação de versão em tempo de execução.
- O aviso do PyInstaller sobre `pymupdf4llm.layout`/`pymupdf.layout` é
  esperado: o layout opcional não é usado por esta CLI.
- O binário `--onefile` extrai as dependências para um diretório temporário na
  primeira execução; o primeiro start pode ser mais lento.
- O binário é específico para a arquitetura e a família de glibc usadas no
  build; não o copie entre distribuições incompatíveis.

## Container (Docker e Podman)

A imagem usa imagens **Chainguard** em dois estágios:

1. builder [python:latest-dev](https://images.chainguard.dev/directory/image/python/overview)
   para gerar um binário PyInstaller;
2. runtime [glibc-dynamic](https://images.chainguard.dev/directory/image/glibc-dynamic/overview)
   distroless, sem shell, sem gerenciador de pacotes e executando como usuário
   não-root (65532).

O GNU `split` e suas bibliotecas são copiados do builder para que
`--split-size` funcione dentro do container. A origem e as licenças estão em
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Arquiteturas

| Plataforma | Situação |
| --- | --- |
| `linux/amd64` | suportada; imagem construída e testada neste ambiente |
| `linux/arm64` | suportada pelo Dockerfile, pelas bases Chainguard e pelos wheels aarch64; requer build nativo ARM64 ou buildx com QEMU |
| `linux/386` | **não suportada** |
| `linux/arm/v7` | **não suportada** |

> **32 bits não é suportado.** O PyMuPDF 1.26.7 não publica wheels Linux para
> i386/i686/armv7, e as imagens Chainguard são apenas amd64/arm64. Um build
> 32 bits exigiria compilar MuPDF/PyMuPDF do zero em uma base fora da
> Chainguard, aumentando muito a imagem e a superfície de vulnerabilidades.

### Build

```bash
# Atalho do Makefile: constrói e marca como nickolback/pdf2md:latest
make container-build

# Equivalente direto
docker build -t docker.io/nickolback/pdf2md:latest .
```

Para ARM64, use buildx em uma máquina amd64 com QEMU configurado, ou faça o
build nativamente em ARM64:

```bash
docker buildx build --sbom=true --provenance=mode=max \
  --platform linux/amd64,linux/arm64 \
  -t SEU_REGISTRO/pdf2md:latest --push .
```

O manifesto resultante é multi-arquitetura. A validação local deste projeto
foi feita em `linux/amd64`; o host atual não possui emulação ARM64. Hosts de
32 bits não conseguem executar essas imagens de 64 bits.

### Publicar no Docker Hub

A imagem de destino padrão é `docker.io/nickolback/pdf2md:latest`. O alvo
`container-push` executa os testes, o scan de vulnerabilidades e então usa
buildx para gerar o manifesto `amd64 + arm64` e enviar:

```bash
docker login
docker buildx create --use --name pdf2md-builder  # se ainda não existir
make container-push
```

O `docker buildx create` é necessário apenas quando o builder padrão não
suporta múltiplas plataformas; Docker Desktop geralmente já inclui um builder
adequado.

Equivalente manual:

```bash
docker buildx build --sbom=true --provenance=mode=max \
  --platform linux/amd64,linux/arm64 \
  -t docker.io/nickolback/pdf2md:latest --push .
```

`make container-build` apenas constrói/marca localmente a imagem; não envia
nada. Para usar outra conta ou tag:

```bash
make container-push CONTAINER_IMAGE=docker.io/outra-conta/pdf2md:latest
```

### README no Docker Hub

O Docker Hub não sincroniza automaticamente o README do GitHub. Este projeto
inclui o workflow
[.github/workflows/dockerhub-description.yml](.github/workflows/dockerhub-description.yml),
que envia o `README.md` para a **Overview** e atualiza a descrição curta do
repositório `nickolback/pdf2md`.

Configuração, uma única vez:

1. Crie um Personal Access Token no Docker Hub em
   <https://hub.docker.com/settings/security>. Use permissões de leitura,
   escrita e exclusão, conforme exigido pela API de descrição.
2. No GitHub, abra **Settings → Secrets and variables → Actions** e crie:
   - `DOCKERHUB_USERNAME` = `nickolback`
   - `DOCKERHUB_TOKEN` = o PAT criado
3. Faça commit/push do workflow. Ele roda automaticamente quando o
   `README.md` mudar na branch `main`.
4. Para a primeira sincronização, execute manualmente em **Actions →
   dockerhub-description → Run workflow**.

O workflow usa a action
[`peter-evans/dockerhub-description`](https://github.com/peter-evans/dockerhub-description)
fixada por commit SHA e habilita `enable-url-completion`, para que links
relativos do README funcionem na página do Docker Hub.

O token fica somente nos Secrets do GitHub; nunca o coloque no repositório.
O Docker Hub atualiza a página após o job terminar.

O limite da Overview do Docker Hub é de 25.000 bytes. Este README tem cerca de
23 KB; se ele crescer além do limite, a action trunca o conteúdo e emite um
aviso. Nesse caso, crie um `DOCKERHUB.md` mais curto e altere
`readme-filepath` no workflow.

### Execução direta

```bash
IMAGE=docker.io/nickolback/pdf2md:latest

# Ajuda
docker run --rm -u "$(id -u):$(id -g)" \
  -v "$PWD:/work" -w /work "$IMAGE" --help

# PDF -> Markdown
docker run --rm -u "$(id -u):$(id -g)" \
  -v "$PWD:/work" -w /work "$IMAGE" manual.pdf -o manual.md

# Fatiar um .md existente
docker run --rm -u "$(id -u):$(id -g)" \
  -v "$PWD:/work" -w /work "$IMAGE" \
  split manual.md --split-size 8M
```

Para a execução endurecida usada pelo Compose:

```bash
docker run --rm --read-only --network none \
  --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m \
  --cap-drop ALL --security-opt no-new-privileges \
  -u "$(id -u):$(id -g)" \
  -v "$PWD:/work" -w /work "$IMAGE" --help
```

O `tmpfs` precisa de `exec` porque o PyInstaller `--onefile` extrai o runtime
para `/tmp`. O restante do sistema de arquivos permanece somente leitura.

### Docker Compose

O [docker-compose.yml](docker-compose.yml) usa a imagem
`docker.io/nickolback/pdf2md:latest` do Docker Hub, sem build local, e monta o
diretório atual em `/work`:

```bash
docker compose pull

PDF2MD_UID=$(id -u) PDF2MD_GID=$(id -g) \
  docker compose run --rm pdf2md --help

PDF2MD_UID=$(id -u) PDF2MD_GID=$(id -g) \
  docker compose run --rm pdf2md manual.pdf -o manual.md

PDF2MD_UID=$(id -u) PDF2MD_GID=$(id -g) \
  docker compose run --rm pdf2md split manual.md --split-size 8M
```

Variáveis:

| Variável | Padrão | Uso |
| --- | --- | --- |
| `PDF2MD_IMAGE` | `docker.io/nickolback/pdf2md:latest` | imagem usada pelo Compose |
| `PDF2MD_WORKDIR` | `.` | diretório do host montado em `/work` |
| `PDF2MD_UID` | `1000` | UID usado para acessar o bind mount |
| `PDF2MD_GID` | `1000` | GID usado para acessar o bind mount |

### Podman

Build e execução rootless:

```bash
podman build -t docker.io/nickolback/pdf2md:latest .
podman run --rm --userns=keep-id \
  --user "$(id -u):$(id -g)" \
  -v "$PWD:/work:Z" -w /work \
  docker.io/nickolback/pdf2md:latest --help
```

Com Podman Compose, use o override [`compose.podman.yml`](compose.podman.yml):

```bash
PDF2MD_UID=$(id -u) PDF2MD_GID=$(id -g) \
  podman compose -f docker-compose.yml -f compose.podman.yml \
  run --rm pdf2md --help
```

Se o comando disponível for `podman-compose`, use a mesma combinação de `-f`.
O sufixo `:Z` no volume é recomendado em hosts com SELinux.

No scan com Podman em SELinux, informe também:

```bash
VOLUME_SUFFIX=:Z make container-scan
```

### Testes e vulnerabilidades

```bash
make container-test   # ajuda, versão e split em runtime read-only/nonroot
make container-scan   # Trivy: imagem + requirements.txt
```

O workflow [.github/workflows/container.yml](.github/workflows/container.yml)
constrói a imagem amd64, executa os testes, roda o Trivy e valida o build
multi-arquitetura `amd64 + arm64` com QEMU em CI.

Os scripts de teste e scan removem a imagem do projeto ao final, inclusive em
falha. Para não deixar nenhuma imagem da atividade na estação:

```bash
make container-clean       # imagem do projeto + temporários
make container-clean-all   # bases Chainguard, Trivy, build cache e temporários
```

O `container-push` também executa a limpeza completa depois do push.

O scan usa Trivy fixado por digest, com cache local, e falha com exit code
diferente de zero para vulnerabilidades **HIGH/CRITICAL corrigíveis**.
Resultado da validação atual:

```text
Imagem:       0 HIGH/CRITICAL corrigíveis
requirements: 0 HIGH/CRITICAL corrigíveis
Tamanho:      44,4 MiB comprimida / ~102 MiB descomprimida
```

O scan cobre os pacotes da base Wolfi detectáveis e as dependências Python
declaradas. Bibliotecas empacotadas dentro do binário PyInstaller e bibliotecas
copiadas do builder (`split`, OpenSSL/libcrypto, Brotli, etc.) não carregam
metadados de pacote no runtime distroless; as versões vêm de pacotes Wolfi
fixados junto com a imagem base. A imagem mantém a superfície mínima e as
dependências fixadas para reduzir esse risco residual.

> Licenças: PyMuPDF e pymupdf4llm são AGPL-3.0 ou licença comercial Artifex.
> Avalie a conformidade antes de distribuir a imagem.
