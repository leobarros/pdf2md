# Avisos de terceiros — imagem de container

A imagem `pdf2md` agrega componentes de terceiros. Este arquivo é informativo
e não substitui os textos de licença de cada projeto.

| Componente | Uso na imagem | Licença / origem |
| --- | --- | --- |
| Chainguard Python | builder (PyInstaller) | https://images.chainguard.dev/directory/image/python |
| Chainguard glibc-dynamic | runtime distroless | https://images.chainguard.dev/directory/image/glibc-dynamic |
| PyMuPDF | leitura de PDF | AGPL-3.0 ou licença comercial Artifex: https://pymupdf.readthedocs.io/en/latest/about.html |
| pymupdf4llm | conversão para Markdown | AGPL-3.0 ou licença comercial Artifex: https://pypi.org/project/pymupdf4llm/ |
| tabulate | dependência do pymupdf4llm | https://pypi.org/project/tabulate/ |
| GNU coreutils | binário `split` | GPL-3.0-or-later: https://www.gnu.org/software/coreutils/ |
| PCRE2 | dependência do split | BSD-3-Clause: https://www.pcre.org/ |
| OpenSSL/libcrypto | dependência do split | Apache-2.0: https://www.openssl.org/ |
| Brotli | dependência do libcrypto | MIT: https://github.com/google/brotli |
| libselinux, libacl, libattr | dependências do split | https://github.com/SELinuxProject / https://savannah.nongnu.org/projects/acl |
| zlib | dependência do runtime | Zlib: https://zlib.net/ |

## PyMuPDF e AGPL

PyMuPDF e pymupdf4llm são licenciados sob AGPL-3.0 ou licença comercial. A
distribuição desta imagem com esses componentes deve ser avaliada pelo
responsável pela distribuição para conformidade com a AGPL ou mediante
licença comercial da Artifex.

## GNU coreutils

A imagem inclui o binário `split` do GNU coreutils (GPL-3.0-or-later). O
código-fonte correspondente está disponível em https://ftp.gnu.org/gnu/coreutils/
e nos repositórios de origem do Wolfi/Chainguard.
