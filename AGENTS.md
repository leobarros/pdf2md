# Política de isolamento e instalação do projeto

Regra geral: **build, testes e demais mudanças ficam isolados no workspace**.
A única exceção explícita, autorizada pelo usuário, é a instalação do
executável em `/usr/local/bin/pdf2md` por meio de `make install`.

## Permitido

- Criar, editar e remover arquivos dentro de `/home/lsales/projetos/pdf2md`.
- Usar o ambiente virtual local `.venv/`.
- Gerar artefatos em `build/`, `dist/`, `.cache/`, `.pytest-tmp/`, `.stage/`
  e outros diretórios locais ignorados pelo Git.
- Executar testes, builds e instalações de staging sem privilégios elevados.
- Executar `make install` com `sudo` para copiar o binário para
  `/usr/local/bin/pdf2md`, com solicitação da senha do usuário.
- Executar `make uninstall` com `sudo` para remover esse mesmo binário.

## Proibido

- Executar `sudo` para qualquer finalidade diferente de `make install` ou
  `make uninstall` do pdf2md.
- Instalar, atualizar ou remover outros pacotes do sistema (`apt`, `dpkg`,
  `snap`, `pip` global, etc.).
- Escrever em `/usr`, `/usr/local`, `/etc`, `/var`, `/opt`, `/home` ou
  qualquer caminho fora do workspace, exceto o alvo autorizado
  `/usr/local/bin/pdf2md`.
- Alterar configurações do shell, do usuário, serviços, kernel, firewall,
  gerenciador de boot ou variáveis persistentes do sistema.
- Criar cron jobs, serviços systemd ou tarefas agendadas do sistema.
- Remover outras instalações preexistentes do sistema sem autorização
  explícita do usuário.

## Instalação

O alvo padrão do `Makefile` instala em:

```text
/usr/local/bin/pdf2md
```

Como usuário normal, `make install` executa `sudo -v`, solicita a senha e
copia o binário. O alvo não deve ser executado como `sudo make install`;
recomenda-se rodar `make build` como usuário e depois `make install`.

Para testes e validação, use staging sem sudo:

```bash
make install DESTDIR="$PWD/.stage" PREFIX=/usr/local
```

A execução efetiva da instalação no sistema é uma ação do usuário em terminal
interativo. O agente não deve executar `make install` no sistema sem pedido
explícito; testes do agente usam `DESTDIR`.

## Container

Requisitos permanentes para a imagem:

- base Chainguard sempre que tecnicamente possível;
- runtime distroless, não-root, sem shell e sem gerenciador de pacotes;
- arquiteturas `linux/amd64` (Intel 64 bits) e `linux/arm64` (ARM 64 bits);
- suporte a Docker, Docker Compose e Podman/Podman Compose;
- imagem com scan de vulnerabilidades no fluxo de validação;
- `make container-scan` deve passar para HIGH/CRITICAL corrigíveis;
- os arquivos Compose devem consumir a imagem publicada no Docker Hub
  `docker.io/nickolback/pdf2md:latest`, sem build local;
- `make container-push` publica o manifesto multi-arquitetura nesse destino;
- o workflow de CI publica `latest` e `sha-<short-sha>` na `main` somente
  depois de build, testes e scan passarem.

Limitação técnica registrada: **não há suporte a 32 bits**. O PyMuPDF não
publica wheels Linux para i386/i686/armv7 e as imagens Chainguard são apenas
amd64/arm64. Um build 32 bits exigiria compilar MuPDF/PyMuPDF do zero em uma
base fora da Chainguard, contrariando os requisitos de leveza, segurança e
vulnerabilidades. Não afirmar suporte 32 bits sem uma decisão técnica e
autorização explícita.

A imagem usa PyInstaller no builder e um runtime Chainguard `glibc-dynamic`.
O GNU `split` é copiado do builder com suas bibliotecas; a origem/licença está
em `THIRD_PARTY_NOTICES.md`.

## Limpeza obrigatória de testes

Antes e depois de qualquer teste de container, remover arquivos temporários,
redes e imagens criadas. Não deixar imagens de container ocupando espaço na
estação de trabalho. Usar:

```bash
make container-clean       # imagem do projeto + temporários
make container-clean-all   # também bases Chainguard, Trivy e caches
```

Os scripts de teste/scan removem a imagem do projeto ao final, inclusive em
falha. Após a última validação, executar `make container-clean-all` e conferir
com `docker images` que nenhuma imagem da atividade permaneceu.
