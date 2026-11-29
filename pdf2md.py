#!/usr/bin/env python3
"""pdf2md - conversor incremental de PDFs extensos para Markdown.

A aplicação foi desenhada para manuais grandes (milhares de páginas e
centenas de megabytes). O PDF é aberto uma única vez pelo PyMuPDF, mas o
conteúdo é convertido em lotes de páginas e gravado em disco à medida que
cada lote termina. Assim, o pico de memória fica limitado ao tamanho do lote,
e não ao tamanho do documento inteiro.

Camadas:
    * domínio: PageSpec, sanitize_markdown, DocumentHeaderDetector,
      PdfToMarkdownConverter e LinuxSplitter;
    * infraestrutura: carregamento tardio de pymupdf/pymupdf4llm e execução
      segura do utilitário ``split``;
    * interface: build_parser/main.

O módulo pode ser importado sem PyMuPDF instalado; a dependência só é
carregada quando uma conversão é realmente solicitada. Isso mantém o
``--help`` rápido e facilita os testes unitários.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import html
import io
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

APP_NAME: Final[str] = "pdf2md"
__version__: Final[str] = "1.2.2"

EXIT_OK: Final[int] = 0
EXIT_IO: Final[int] = 1
EXIT_USAGE_OR_DEPENDENCY: Final[int] = 2
EXIT_INTERRUPTED: Final[int] = 130

DEFAULT_BATCH_SIZE: Final[int] = 32
MAX_BATCH_SIZE: Final[int] = 500
MIN_FREE_SPACE_WARN: Final[int] = 64 * 1024 * 1024

ProgressCallback = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class BatchProgress:
    """Métricas de um lote, consumidas pela barra de progresso."""

    batch_index: int
    batch_count: int
    first_page: int
    last_page: int
    processed_pages: int
    total_pages: int
    elapsed_seconds: float
    eta_seconds: float
    batch_seconds: float


BatchProgressCallback = Callable[[BatchProgress], None]


# ---------------------------------------------------------------------------
# Erros e utilidades de apresentação
# ---------------------------------------------------------------------------


class Pdf2MdError(Exception):
    """Erro de domínio/I/O que deve ser mostrado ao usuário sem traceback."""

    exit_code: int = EXIT_IO


class DependencyError(Pdf2MdError):
    """Dependência ausente ou plataforma incompatível."""

    exit_code = EXIT_USAGE_OR_DEPENDENCY


class UsageError(Pdf2MdError):
    """Combinação de argumentos inválida detectada em tempo de execução."""

    exit_code = EXIT_USAGE_OR_DEPENDENCY


class SplitError(Pdf2MdError):
    """Falha ao criar ou publicar as partes do Markdown."""


def _noop_progress(_: str) -> None:
    """Callback padrão para bibliotecas/testes que não querem saída."""


def _noop_batch_progress(_: BatchProgress) -> None:
    """Callback padrão de progresso por lote."""


def format_bytes(size: int) -> str:
    """Formata bytes em unidades binárias legíveis."""
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TiB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} TiB"  # pragma: no cover - inalcançável na prática


def format_duration(seconds: float) -> str:
    """Formata uma duração curta de forma estável para o terminal."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, remainder = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m {remainder:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


_ANSI_RESET: Final[str] = "\033[0m"
_ANSI_GREEN: Final[str] = "\033[1;32m"
_ANSI_GREEN_DIM: Final[str] = "\033[2;32m"
_ANSI_CLEAR_LINE: Final[str] = "\r\033[2K"


def _format_clock(seconds: float) -> str:
    """Formata tempo como mm:ss ou h:mm:ss para a barra."""
    total = max(0, int(round(seconds)))
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{sec:02d}"
    return f"{minutes:02d}:{sec:02d}"


def render_progress_line(
    progress: BatchProgress,
    *,
    bar_width: int = 24,
    color: bool = False,
    unicode_blocks: bool = True,
    label: str = "Convertendo",
) -> str:
    """Renderiza uma linha de barra de progresso no estilo verde do Oh My Bash.

    A função é pura para ser testável sem terminal: recebe métricas e devolve
    a linha formatada. O chamador decide se usa ``\\r`` e sequências ANSI.
    """
    bar_width = max(1, int(bar_width))
    total = max(1, int(progress.total_pages))
    processed = min(max(0, int(progress.processed_pages)), total)
    ratio = processed / total
    filled = min(bar_width, max(0, int(ratio * bar_width + 0.5)))
    if processed < total and filled == bar_width:
        filled = bar_width - 1
    if 0 < processed < total and filled == 0:
        filled = 1
    empty = bar_width - filled

    if unicode_blocks:
        fill_char, empty_char = "█", "░"
    else:
        fill_char, empty_char = "#", "-"

    fill = fill_char * filled
    track = empty_char * empty
    percent = ratio * 100.0

    if color:
        bar = (
            f"{_ANSI_GREEN}[{fill}{_ANSI_RESET}"
            f"{_ANSI_GREEN_DIM}{track}{_ANSI_RESET}{_ANSI_GREEN}]{_ANSI_RESET}"
        )
        label_text = f"{_ANSI_GREEN}{label}{_ANSI_RESET}"
        percent_text = f"{_ANSI_GREEN}{percent:.1f}%{_ANSI_RESET}"
    else:
        bar = f"[{fill}{track}]"
        label_text = label
        percent_text = f"{percent:.1f}%"

    return (
        f"{label_text} {bar} {percent_text} | "
        f"{processed}/{total} páginas | "
        f"{_format_clock(progress.elapsed_seconds)} | "
        f"ETA {_format_clock(progress.eta_seconds)}"
    )


def _stream_supports_blocks(stream: Any) -> bool:
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return True
    try:
        "█░".encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def _auto_color(interactive: bool) -> bool:
    if os.environ.get("NO_COLOR") is not None:
        return False
    force_color = os.environ.get("FORCE_COLOR")
    if force_color is not None and force_color != "0":
        return True
    return interactive and os.environ.get("TERM", "") != "dumb"


class ConsoleProgress:
    """Barra verde com atualização in-place e fallback para logs.

    Em TTY, redesenha uma única linha com ``\\r``. Em pipes/arquivos, imprime
    apenas marcos de 25% para não poluir logs longos. ``--quiet`` desabilita
    completamente o objeto.
    """

    def __init__(
        self,
        stream: Any = None,
        *,
        enabled: bool = True,
        interactive: bool | None = None,
        color: bool | None = None,
    ) -> None:
        self.stream = stream if stream is not None else sys.stderr
        self.enabled = enabled
        is_tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.interactive = (
            is_tty and os.environ.get("TERM", "") != "dumb"
            if interactive is None
            else bool(interactive)
        )
        self.color = bool(
            _auto_color(self.interactive) if color is None else color
        )
        self.unicode_blocks = _stream_supports_blocks(self.stream)
        self._active = False
        self._last_milestone = 0

    def _bar_width(self) -> int:
        try:
            columns = shutil.get_terminal_size(fallback=(80, 24)).columns
        except OSError:
            columns = 80
        return max(8, min(30, columns - 66))

    def _line(self, progress: BatchProgress, *, width: int) -> str:
        return render_progress_line(
            progress,
            bar_width=width,
            color=self.color,
            unicode_blocks=self.unicode_blocks,
        )

    def _end_active_line(self) -> None:
        if self._active:
            self.stream.write("\n")
            self.stream.flush()
            self._active = False

    def info(self, message: str) -> None:
        """Mensagem informativa; encerra a barra se necessário."""
        if not self.enabled:
            return
        self._end_active_line()
        print(message, file=self.stream, flush=True)

    def update(self, progress: BatchProgress) -> None:
        if not self.enabled:
            return

        total = max(1, int(progress.total_pages))
        processed = min(max(0, int(progress.processed_pages)), total)

        if self.interactive:
            line = self._line(progress, width=self._bar_width())
            self.stream.write(_ANSI_CLEAR_LINE + line)
            self.stream.flush()
            self._active = True
            if processed >= total:
                self.stream.write("\n")
                self.stream.flush()
                self._active = False
            return

        # Sem TTY, uma linha por marco de 25% (máximo: 4 linhas no total).
        percent = processed / total * 100.0
        if processed >= total:
            if self._last_milestone < 100:
                print(self._line(progress, width=24), file=self.stream, flush=True)
                self._last_milestone = 100
            return

        milestone = int(percent // 25) * 25
        if milestone > self._last_milestone:
            print(self._line(progress, width=24), file=self.stream, flush=True)
            self._last_milestone = milestone

    def close(self) -> None:
        """Garante que a linha animada seja finalizada antes de erros/resumo."""
        self._end_active_line()


def _os_error_message(exc: OSError, action: str) -> str:
    """Converte OSError em mensagem útil, com atenção a disco cheio."""
    if exc.errno == errno.ENOSPC:
        return f"{action}: espaço em disco insuficiente"
    if exc.errno in (errno.EACCES, errno.EPERM):
        return f"{action}: permissão negada ({exc.filename or 'caminho desconhecido'})"
    return f"{action}: {exc}"


def _default_file_mode() -> int:
    """Retorna o modo que um arquivo criado normalmente teria com o umask.

    ``tempfile.mkstemp`` cria arquivos 0600. Como o Markdown é o produto
    final, aplicamos o mesmo modo de um arquivo comum (normalmente 0644),
    respeitando o umask do usuário. A CLI é single-thread, então a leitura
    transitória do umask é segura neste contexto.
    """
    current_umask = os.umask(0)
    os.umask(current_umask)
    return 0o666 & ~current_umask


# ---------------------------------------------------------------------------
# Parsing de tamanhos e seleção de páginas
# ---------------------------------------------------------------------------


_SIZE_RE = re.compile(r"^\s*([0-9]+)\s*([KMGTPE](?:B)?)?\s*$", re.IGNORECASE)


def parse_size(value: str) -> str:
    """Valida e normaliza um tamanho aceito por ``split -C``.

    Exemplos válidos: ``500000``, ``500K``, ``8M`` e ``8MB``. O valor
    normalizado é repassado ao GNU split sem conversão, preservando a
    semântica de ``K`` (1024) versus ``KB`` (1000). O sufixo ``B`` sozinho
    não é aceito, pois o GNU split não o reconhece.
    """
    match = _SIZE_RE.fullmatch(value or "")
    if match is None:
        raise ValueError(
            "tamanho inválido. Use bytes (ex.: 500000) ou sufixo "
            "K/M/G (ex.: 500K, 8M, 8MB)"
        )
    amount = int(match.group(1))
    if amount <= 0:
        raise ValueError("o tamanho do fatiamento deve ser maior que zero")
    suffix = (match.group(2) or "").upper()
    return f"{amount}{suffix}"


def _size_arg(value: str) -> str:
    try:
        return parse_size(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


@dataclass(frozen=True, slots=True)
class PageSpec:
    """Seleção compacta de páginas (índices 0-based, intervalos inclusivos).

    Guardar intervalos em vez de uma lista evita materializar um range
    gigantesco antes de conhecer o número real de páginas do PDF.
    """

    intervals: tuple[tuple[int, int], ...]

    def __post_init__(self) -> None:
        if not self.intervals:
            raise ValueError("a seleção de páginas não pode ser vazia")
        for start, end in self.intervals:
            if start < 0 or end < start:
                raise ValueError("intervalo de páginas inválido")

    @classmethod
    def parse(cls, value: str) -> "PageSpec":
        if not value or not value.strip():
            raise ValueError("a seleção de páginas não pode ser vazia")

        intervals: list[tuple[int, int]] = []
        for raw_token in value.split(","):
            token = raw_token.strip()
            if not token:
                raise ValueError(f"seleção de páginas inválida: {value!r}")

            range_match = re.fullmatch(r"([0-9]+)\s*-\s*([0-9]+)", token)
            if range_match:
                start = int(range_match.group(1))
                end = int(range_match.group(2))
                if start > end:
                    raise ValueError(
                        f"intervalo invertido em --pages: {token!r} "
                        "(use início-fim, com início <= fim)"
                    )
                intervals.append((start, end))
                continue

            if re.fullmatch(r"[0-9]+", token):
                page = int(token)
                intervals.append((page, page))
                continue

            raise ValueError(
                f"página inválida em --pages: {token!r}. "
                "Use 0-99, 1,5,10-20 ou combinações separadas por vírgula."
            )

        return cls(tuple(intervals))

    def resolve(self, page_count: int) -> list[int]:
        """Expande os intervalos, validando contra o total de páginas do PDF."""
        if page_count <= 0:
            raise ValueError("o PDF não possui páginas")

        selected: list[int] = []
        seen: set[int] = set()
        for start, end in self.intervals:
            if end >= page_count:
                raise ValueError(
                    f"intervalo {start}-{end} excede o PDF: "
                    f"{page_count} página(s), índices válidos de 0 a "
                    f"{page_count - 1}"
                )
            for page in range(start, end + 1):
                if page not in seen:
                    seen.add(page)
                    selected.append(page)
        return selected

    def describe(self) -> str:
        parts: list[str] = []
        for start, end in self.intervals:
            parts.append(str(start) if start == end else f"{start}-{end}")
        return ",".join(parts)


def _pages_arg(value: str) -> PageSpec:
    try:
        return PageSpec.parse(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _batch_size_arg(value: str) -> int:
    try:
        batch_size = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("o lote deve ser um número inteiro") from exc
    if not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise argparse.ArgumentTypeError(
            f"o lote deve estar entre 1 e {MAX_BATCH_SIZE} páginas"
        )
    return batch_size


# ---------------------------------------------------------------------------
# Sanitização de Markdown
# ---------------------------------------------------------------------------


# Tags HTML normalmente deixadas por conversores/PDFs. A lista é intencional:
# removemos apenas nomes conhecidos para não destruir autolinks como
# <https://exemplo.com> nem expressões matemáticas casuais.
_KNOWN_HTML_TAGS: Final[frozenset[str]] = frozenset(
    {
        "a",
        "abbr",
        "b",
        "big",
        "blockquote",
        "br",
        "caption",
        "center",
        "cite",
        "code",
        "col",
        "colgroup",
        "dd",
        "del",
        "div",
        "dl",
        "dt",
        "em",
        "font",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "i",
        "img",
        "ins",
        "kbd",
        "li",
        "mark",
        "ol",
        "p",
        "pre",
        "s",
        "small",
        "span",
        "spu",  # tag residual observada em extrações de PDF
        "strike",
        "strong",
        "sub",
        "sup",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "tt",
        "u",
        "ul",
        "var",
        "o:p",
        "w:p",
        "w:r",
        "w:t",
    }
)

_HTML_TAG_RE = re.compile(r"</?([A-Za-z][A-Za-z0-9:_-]*)(?:\s+[^<>]*?)?\s*/?>")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_BLOCK_CLOSE_RE = re.compile(
    r"</(?:p|div|li|tr|h[1-6]|table|thead|tbody|tfoot|blockquote|"
    r"section|article|header|footer|ul|ol|dl|dt|dd)\s*>",
    re.IGNORECASE,
)
_BREAK_RE = re.compile(r"<(?:br|hr)\b[^<>]*?/?>", re.IGNORECASE)
_CELL_CLOSE_RE = re.compile(r"</(?:td|th)\s*>", re.IGNORECASE)
_FENCED_CODE_RE = re.compile(
    r"(?ms)^[ \t]{0,3}(?P<fence>`{3,}|~{3,})[^\n]*\n.*?^[ \t]{0,3}(?P=fence)[ \t]*$"
)
_INLINE_CODE_RE = re.compile(r"(?P<ticks>`+)(?P<body>[^`\n]+)(?P=ticks)")
_PROTECTED_TOKEN = "\x00PDF2MD:{index}\x00"


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _strip_residual_html(text: str) -> str:
    """Remove HTML residual preservando o texto interno e quebras de bloco."""

    def replace_tag(match: re.Match[str]) -> str:
        tag_name = match.group(1).lower()
        # Tags com namespace (o:p, w:p, etc.) são resíduos de exportações
        # Office/Word e não têm valor semântico no Markdown.
        if tag_name in _KNOWN_HTML_TAGS or ":" in tag_name:
            return ""
        return match.group(0)

    text = _HTML_COMMENT_RE.sub("", text)
    text = _BREAK_RE.sub("\n", text)
    text = _CELL_CLOSE_RE.sub(" ", text)
    text = _BLOCK_CLOSE_RE.sub("\n\n", text)
    text = _HTML_TAG_RE.sub(replace_tag, text)
    return text


def sanitize_markdown(text: str, *, clean: bool = True) -> str:
    """Limpa o Markdown gerado, preservando código e reduzindo blank lines.

    A limpeza remove tags HTML conhecidas, desescapa entidades, elimina
    comentários HTML e colapsa três ou mais quebras de linha em uma única
    linha em branco. Blocos de código cercados e trechos de código inline são
    protegidos por placeholders durante a limpeza, pois podem conter HTML
    literal (por exemplo, exemplos de XML).

    Quando ``clean=False``, apenas normaliza CRLF/CR e a quebra final; útil
    para inspeção fiel da saída do conversor.
    """
    if not isinstance(text, str):
        raise TypeError("texto Markdown deve ser str")

    text = _normalize_newlines(text)
    if not clean:
        return text.strip("\n") + "\n" if text.strip("\n") else ""

    protected: list[str] = []

    def stash(match: re.Match[str]) -> str:
        token = _PROTECTED_TOKEN.format(index=len(protected))
        protected.append(match.group(0))
        return token

    # A ordem importa: primeiro blocos cercados, depois código inline.
    text = _FENCED_CODE_RE.sub(stash, text)
    text = _INLINE_CODE_RE.sub(stash, text)

    text = _strip_residual_html(text)
    text = html.unescape(text)
    text = text.replace("\u00a0", " ").replace("\u200b", "")

    # Linhas contendo apenas espaços/tabs não são conteúdo.
    text = re.sub(r"(?m)^[ \t]+$", "", text)
    # No máximo uma linha em branco entre parágrafos.
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip("\n")

    for index, block in enumerate(protected):
        text = text.replace(_PROTECTED_TOKEN.format(index=index), block)

    if not text.strip():
        return ""
    return text.rstrip("\n") + "\n"


# ---------------------------------------------------------------------------
# Detecção única de headings para todo o documento
# ---------------------------------------------------------------------------


class DocumentHeaderDetector:
    """Mapeia tamanhos de fonte para níveis de heading uma única vez.

    O ``pymupdf4llm`` cria um ``IdentifyHeaders`` que varre *todas* as páginas
    sempre que ``to_markdown`` é chamado. Isso seria O(n²) ao converter em
    lotes. Esta implementação faz a varredura uma vez e passa o objeto pronto
    em ``hdr_info`` para todos os lotes, mantendo a hierarquia consistente e
    evitando reanálises.
    """

    def __init__(
        self,
        doc: Any,
        pages: Sequence[int],
        *,
        body_limit: float = 12,
        max_levels: int = 6,
        progress: ProgressCallback | None = None,
    ) -> None:
        if not 1 <= max_levels <= 6:
            raise ValueError("max_levels deve estar entre 1 e 6")

        font_weights: Counter[int] = Counter()
        total = len(pages)
        for position, page_number in enumerate(pages, start=1):
            page = doc.load_page(page_number)
            page_dict = page.get_text("dict")
            for block in page_dict.get("blocks", ()):
                for line in block.get("lines", ()):
                    for span in line.get("spans", ()):
                        span_text = span.get("text", "")
                        if not span_text.strip():
                            continue
                        font_size = round(float(span.get("size", 0)))
                        font_weights[font_size] += len(span_text.strip())
            if progress is not None and total > 500 and position % 500 == 0:
                progress(
                    f"  estrutura: {position}/{total} páginas analisadas"
                )

        self.body_limit: float = float(body_limit)
        self.header_id: dict[int, str] = {}

        if font_weights:
            # O tamanho de fonte com maior quantidade de caracteres é o corpo.
            most_common_size, _ = max(
                font_weights.items(), key=lambda item: (item[1], item[0])
            )
            body_size = max(body_limit, float(most_common_size))
        else:
            body_size = float(body_limit)

        header_sizes = sorted(
            (size for size in font_weights if size > body_size), reverse=True
        )[:max_levels]
        for level, size in enumerate(header_sizes, start=1):
            self.header_id[size] = "#" * level + " "

        if self.header_id:
            body_size = min(self.header_id) - 1
        self.body_limit = body_size

    def get_header_id(self, span: dict[str, Any], page: Any = None) -> str:
        """Callback consumido pelo pymupdf4llm (``page`` é ignorado)."""
        font_size = round(float(span.get("size", 0)))
        if font_size <= self.body_limit:
            return ""
        return self.header_id.get(font_size, "")


# ---------------------------------------------------------------------------
# Conversão PDF -> Markdown em lotes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConversionOptions:
    page_spec: PageSpec | None = None
    batch_size: int = DEFAULT_BATCH_SIZE
    clean: bool = True
    overwrite: bool = False

    def __post_init__(self) -> None:
        if not 1 <= self.batch_size <= MAX_BATCH_SIZE:
            raise ValueError(
                f"batch_size deve estar entre 1 e {MAX_BATCH_SIZE}"
            )


@dataclass(frozen=True, slots=True)
class ConversionResult:
    output: Path
    total_pages: int
    selected_pages: int
    size_bytes: int
    elapsed_seconds: float


_ENGINE: tuple[Any, Any] | None = None


def _load_engine() -> tuple[Any, Any]:
    """Importa PyMuPDF/pymupdf4llm tardiamente e silencia o banner da lib."""
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE

    try:
        import pymupdf  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise DependencyError(
            "PyMuPDF não está instalado. Execute: pip install -r requirements.txt"
        ) from exc

    try:
        # A versão 0.2.9 imprime um banner em stdout no import. Suprimimos
        # apenas esse efeito colateral para não contaminar a saída da CLI.
        with contextlib.redirect_stdout(io.StringIO()):
            import pymupdf4llm  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise DependencyError(
            "pymupdf4llm não está instalado. "
            "Execute: pip install -r requirements.txt"
        ) from exc

    _ENGINE = (pymupdf, pymupdf4llm)
    return _ENGINE


class PdfToMarkdownConverter:
    """Converte um PDF em Markdown limpo, gravando lote a lote em disco."""

    def __init__(
        self,
        options: ConversionOptions | None = None,
        progress: ProgressCallback | None = None,
        batch_progress: BatchProgressCallback | None = None,
    ) -> None:
        self.options = options or ConversionOptions()
        self.progress = progress or _noop_progress
        self.batch_progress = batch_progress or _noop_batch_progress

    def convert(self, source: Path, destination: Path) -> ConversionResult:
        source = Path(source)
        destination = Path(destination)
        started_at = time.monotonic()

        if not source.exists():
            raise Pdf2MdError(f"arquivo de entrada não encontrado: {source}")
        if not source.is_file():
            raise Pdf2MdError(f"o caminho de entrada não é um arquivo: {source}")

        try:
            source_size = source.stat().st_size
        except OSError as exc:
            raise Pdf2MdError(
                _os_error_message(exc, f"não foi possível ler {source}")
            ) from exc

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise Pdf2MdError(
                _os_error_message(
                    exc, f"não foi possível criar o diretório {destination.parent}"
                )
            ) from exc

        if destination.exists():
            if not destination.is_file():
                raise Pdf2MdError(
                    f"a saída não é um arquivo regular: {destination}"
                )
            if not self.options.overwrite:
                raise Pdf2MdError(
                    f"o arquivo de saída já existe: {destination}. "
                    "Use --overwrite para substituí-lo."
                )

        pymupdf, pymupdf4llm = _load_engine()
        document: Any = None
        temporary_path: Path | None = None

        try:
            try:
                document = pymupdf.open(str(source))
            except Exception as exc:
                raise Pdf2MdError(
                    f"não foi possível abrir o PDF {source}: {exc}. "
                    "O arquivo pode estar corrompido."
                ) from exc

            if getattr(document, "needs_pass", False):
                raise Pdf2MdError(
                    f"o PDF {source} está protegido por senha. "
                    "Remova a proteção antes da conversão."
                )
            if not getattr(document, "is_pdf", True):
                raise Pdf2MdError(f"o arquivo não é um PDF válido: {source}")

            total_pages = int(document.page_count)
            if total_pages <= 0:
                raise Pdf2MdError(f"o PDF não possui páginas: {source}")

            if self.options.page_spec is not None:
                try:
                    selected_pages = self.options.page_spec.resolve(total_pages)
                except ValueError as exc:
                    raise UsageError(f"--pages: {exc}") from exc
            else:
                selected_pages = list(range(total_pages))

            selected_count = len(selected_pages)
            batch_count = (
                selected_count + self.options.batch_size - 1
            ) // self.options.batch_size

            self.progress(
                f"Entrada: {source} ({format_bytes(source_size)})"
            )
            self.progress(
                f"PDF: {total_pages} página(s); convertendo {selected_count} "
                f"em {batch_count} lote(s) de até {self.options.batch_size}."
            )

            try:
                headers = DocumentHeaderDetector(
                    document,
                    selected_pages,
                    progress=self.progress,
                )
            except Exception as exc:
                raise Pdf2MdError(
                    f"falha ao analisar os títulos do PDF: {exc}"
                ) from exc

            try:
                file_descriptor, temporary_name = tempfile.mkstemp(
                    prefix=f".{destination.stem}.",
                    suffix=".md.tmp",
                    dir=str(destination.parent),
                )
            except OSError as exc:
                raise Pdf2MdError(
                    _os_error_message(
                        exc, f"não foi possível criar arquivo temporário em {destination.parent}"
                    )
                ) from exc
            temporary_path = Path(temporary_name)
            try:
                # Mantém o modo de um arquivo existente ao sobrescrever;
                # caso contrário, usa o modo padrão do umask.
                if destination.exists():
                    output_mode = destination.stat().st_mode & 0o777
                else:
                    output_mode = _default_file_mode()
                os.chmod(temporary_path, output_mode)
            except OSError:
                # Falha de chmod não deve impedir a conversão; o arquivo
                # temporário continua legível pelo dono (0600).
                pass

            processed = 0
            wrote_any_content = False

            try:
                with os.fdopen(
                    file_descriptor, "w", encoding="utf-8", newline="\n"
                ) as sink:
                    for batch_index, offset in enumerate(
                        range(0, selected_count, self.options.batch_size),
                        start=1,
                    ):
                        batch = selected_pages[
                            offset : offset + self.options.batch_size
                        ]
                        first_page = batch[0]
                        last_page = batch[-1]
                        batch_started_at = time.monotonic()

                        try:
                            raw_markdown = pymupdf4llm.to_markdown(
                                document,
                                pages=batch,
                                hdr_info=headers,
                                write_images=False,
                                embed_images=False,
                                ignore_images=True,
                                show_progress=False,
                                table_strategy="lines_strict",
                            )
                        except Exception as exc:
                            raise Pdf2MdError(
                                "falha ao converter as páginas "
                                f"{first_page}-{last_page}: {exc}"
                            ) from exc

                        if not isinstance(raw_markdown, str):
                            raw_markdown = str(raw_markdown)

                        chunk = sanitize_markdown(
                            raw_markdown, clean=self.options.clean
                        )
                        if chunk.strip():
                            if wrote_any_content:
                                sink.write("\n")
                            sink.write(chunk)
                            wrote_any_content = True

                        processed += len(batch)
                        elapsed = time.monotonic() - started_at
                        if processed:
                            eta = elapsed / processed * (selected_count - processed)
                        else:  # pragma: no cover - selected_count nunca é 0
                            eta = 0.0
                        self.batch_progress(
                            BatchProgress(
                                batch_index=batch_index,
                                batch_count=batch_count,
                                first_page=first_page,
                                last_page=last_page,
                                processed_pages=processed,
                                total_pages=selected_count,
                                elapsed_seconds=elapsed,
                                eta_seconds=eta,
                                batch_seconds=time.monotonic() - batch_started_at,
                            )
                        )
            except OSError as exc:
                raise Pdf2MdError(
                    _os_error_message(
                        exc, f"falha ao gravar o Markdown em {destination}"
                    )
                ) from exc

            if not wrote_any_content:
                raise Pdf2MdError(
                    "nenhum texto extraível foi encontrado. "
                    "O PDF pode ser digitalizado (imagens); aplique OCR antes "
                    "de convertê-lo."
                )

            if destination.exists() and not self.options.overwrite:
                raise Pdf2MdError(
                    f"o arquivo de saída apareceu durante a conversão: {destination}. "
                    "Use --overwrite para substituí-lo."
                )

            try:
                os.replace(temporary_path, destination)
            except OSError as exc:
                raise Pdf2MdError(
                    _os_error_message(
                        exc, f"não foi possível publicar {destination}"
                    )
                ) from exc
            temporary_path = None

            try:
                size_bytes = destination.stat().st_size
            except OSError:
                size_bytes = 0

            return ConversionResult(
                output=destination,
                total_pages=total_pages,
                selected_pages=selected_count,
                size_bytes=size_bytes,
                elapsed_seconds=time.monotonic() - started_at,
            )

        finally:
            if document is not None:
                try:
                    document.close()
                except Exception:
                    pass
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# Fatiamento com o GNU split (Linux)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SplitResult:
    parts: tuple[Path, ...]
    full_removed: bool
    elapsed_seconds: float


def _parts_pattern(prefix: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(prefix)}([0-9]+)\.md$")


def _validate_prefix(prefix: str) -> str:
    """Garante que o prefixo seja apenas um nome, nunca um caminho."""
    if (
        not prefix
        or prefix in {".", ".."}
        or prefix.startswith("-")
        or "/" in prefix
        or "\\" in prefix
        or "\x00" in prefix
        or "\n" in prefix
        or "\r" in prefix
    ):
        raise UsageError(
            "prefixo de partes inválido. Use apenas um nome de arquivo, "
            "sem barras; para escolher o diretório use --output-dir."
        )
    return prefix


def find_existing_parts(
    full_markdown: Path,
    *,
    prefix: str | None = None,
    output_dir: Path | None = None,
) -> list[Path]:
    """Localiza partes de uma execução anterior sem tocar em outros arquivos."""
    full_markdown = Path(full_markdown)
    directory = Path(output_dir) if output_dir is not None else full_markdown.parent
    part_prefix = prefix if prefix is not None else f"{full_markdown.stem}_part_"
    pattern = _parts_pattern(part_prefix)
    try:
        candidates = list(directory.iterdir())
    except OSError:
        return []

    try:
        source_resolved = full_markdown.resolve()
    except OSError:
        source_resolved = full_markdown

    found: list[tuple[int, Path]] = []
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            if candidate.resolve() == source_resolved:
                continue
        except OSError:
            pass
        match = pattern.match(candidate.name)
        if match:
            found.append((int(match.group(1)), candidate))
    found.sort(key=lambda item: item[0])
    return [path for _, path in found]


class LinuxSplitter:
    """Invoca ``split`` de forma segura e publica as partes atomicamente.

    O split ocorre em um diretório de staging no mesmo filesystem da saída.
    Assim, uma falha não deixa partes parciais no destino. O arquivo completo
    só é removido depois que todas as partes foram publicadas com sucesso.
    """

    def __init__(
        self,
        size: str,
        *,
        keep_full: bool = False,
        overwrite: bool = False,
        progress: ProgressCallback | None = None,
        output_dir: Path | None = None,
        prefix: str | None = None,
    ) -> None:
        self.size = parse_size(size)
        self.keep_full = keep_full
        self.overwrite = overwrite
        self.progress = progress or _noop_progress
        self.output_dir = Path(output_dir) if output_dir is not None else None
        self.prefix = _validate_prefix(prefix) if prefix is not None else None

    def validate_environment(self) -> str:
        """Valida SO e existência do split; retorna o caminho absoluto."""
        if not sys.platform.startswith("linux"):
            raise DependencyError(
                "o fatiamento com --split-size requer Linux "
                f"(SO atual: {sys.platform}). A conversão sem split continua "
                "disponível em outras plataformas."
            )
        split_path = shutil.which("split")
        if split_path is None:
            raise DependencyError(
                "utilitário 'split' não encontrado no PATH. "
                "Instale o GNU coreutils (Debian/Ubuntu: apt install coreutils)."
            )
        return split_path

    def split(self, full_markdown: Path) -> SplitResult:
        full_markdown = Path(full_markdown)
        started_at = time.monotonic()

        if not full_markdown.is_file():
            raise Pdf2MdError(
                f"Markdown completo não encontrado para fatiar: {full_markdown}"
            )

        output_directory = (
            self.output_dir if self.output_dir is not None else full_markdown.parent
        )
        prefix = self.prefix if self.prefix is not None else f"{full_markdown.stem}_part_"
        try:
            output_directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise Pdf2MdError(
                _os_error_message(
                    exc, f"não foi possível criar o diretório {output_directory}"
                )
            ) from exc
        if not output_directory.is_dir():
            raise Pdf2MdError(
                f"o destino das partes não é um diretório: {output_directory}"
            )

        split_path = self.validate_environment()
        existing_parts = find_existing_parts(
            full_markdown, prefix=prefix, output_dir=output_directory
        )
        if existing_parts and not self.overwrite:
            raise Pdf2MdError(
                f"já existem {len(existing_parts)} parte(s) com prefixo "
                f"{prefix!r} em {output_directory}. "
                "Use --overwrite para substituí-las."
            )

        self.progress(
            f"Fatiando {full_markdown.name} em partes de até {self.size}..."
        )

        staging_directory: Path | None = None
        try:
            try:
                staging_directory = Path(
                    tempfile.mkdtemp(
                        prefix=f".{full_markdown.stem}.split-",
                        dir=str(output_directory),
                    )
                )
            except OSError as exc:
                raise Pdf2MdError(
                    _os_error_message(
                        exc,
                        f"não foi possível criar área temporária em {output_directory}",
                    )
                ) from exc

            parts_prefix = staging_directory / prefix
            command = [
                split_path,
                "-C",
                self.size,
                "-d",
                "--additional-suffix=.md",
                str(full_markdown),
                str(parts_prefix),
            ]

            try:
                completed = subprocess.run(
                    command,
                    check=False,
                    capture_output=True,
                    text=True,
                )
            except FileNotFoundError as exc:
                raise DependencyError(
                    "o executável 'split' desapareceu do ambiente durante a execução"
                ) from exc
            except OSError as exc:
                raise SplitError(
                    f"não foi possível executar 'split': {exc}"
                ) from exc

            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "").strip()
                if len(detail) > 1000:
                    detail = detail[:1000] + "..."
                suffix = f" Detalhe: {detail}" if detail else ""
                raise SplitError(
                    f"'split' terminou com código {completed.returncode}.{suffix}"
                )

            staged_pattern = re.compile(
                rf"^{re.escape(parts_prefix.name)}([0-9]+)\.md$"
            )
            staged_parts: list[tuple[int, Path]] = []
            for candidate in staging_directory.iterdir():
                match = staged_pattern.match(candidate.name)
                if candidate.is_file() and match:
                    staged_parts.append((int(match.group(1)), candidate))
            staged_parts.sort(key=lambda item: item[0])

            if not staged_parts:
                raise SplitError(
                    "o 'split' terminou sem erro, mas nenhuma parte .md foi criada"
                )

            final_parts = tuple(
                output_directory / path.name for _, path in staged_parts
            )

            source_resolved = full_markdown.resolve()
            if any(path.resolve() == source_resolved for path in final_parts):
                raise Pdf2MdError(
                    "o prefixo escolhido geraria uma parte com o mesmo nome "
                    f"do arquivo de entrada ({full_markdown.name}). "
                    "Use outro --prefix."
                )

            if not self.overwrite:
                collisions = [path for path in final_parts if path.exists()]
                if collisions:
                    names = ", ".join(path.name for path in collisions[:3])
                    raise Pdf2MdError(
                        f"partes de saída já existem ({names}). Use --overwrite."
                    )

            # Publica todas as partes; os nomes são os mesmos gerados pelo split.
            try:
                for _, staged_path in staged_parts:
                    os.replace(staged_path, output_directory / staged_path.name)
            except OSError as exc:
                raise SplitError(
                    _os_error_message(
                        exc, f"falha ao publicar partes em {output_directory}"
                    )
                ) from exc

            # Remove partes antigas que não existem na nova divisão.
            published_names = {path.name for path in final_parts}
            for stale in existing_parts:
                if stale.name not in published_names and stale.resolve() != source_resolved:
                    try:
                        stale.unlink()
                    except OSError as exc:
                        raise SplitError(
                            _os_error_message(
                                exc, f"não foi possível remover parte antiga {stale}"
                            )
                        ) from exc

            full_removed = False
            if not self.keep_full:
                try:
                    full_markdown.unlink()
                    full_removed = True
                except OSError as exc:
                    raise SplitError(
                        _os_error_message(
                            exc,
                            "as partes foram geradas, mas não foi possível "
                            f"remover {full_markdown}",
                        )
                    ) from exc

            self.progress(
                f"  {len(final_parts)} parte(s) criada(s); "
                "split concluído com sucesso."
            )
            return SplitResult(
                parts=final_parts,
                full_removed=full_removed,
                elapsed_seconds=time.monotonic() - started_at,
            )
        finally:
            if staging_directory is not None:
                shutil.rmtree(staging_directory, ignore_errors=True)


# ---------------------------------------------------------------------------
# Interface CLI
# ---------------------------------------------------------------------------


_DESCRIPTION = """\
Converte PDFs extensos em Markdown limpo e estruturado para LLMs,
NotebookLM, Obsidian e bases de conhecimento.

COMECE AQUI - o comando depende do TIPO da entrada:

  ENTRADA .pdf  ->  pdf2md ARQUIVO.pdf
      Converte o PDF em Markdown.
      Adicione --split-size para fatiar o .md gerado.

  ENTRADA .md   ->  pdf2md split ARQUIVO.md --split-size 8M
      Fatia um Markdown que JÁ EXISTE.
      Não abre nem converte PDF.

CASOS MAIS COMUNS:
  pdf2md manual.pdf                         # PDF -> manual.md
  pdf2md manual.pdf --split-size 8M         # PDF -> manual_part_00.md...
  pdf2md split manual.md --split-size 8M    # .md -> manual_part_00.md...

REGRA RÁPIDA:
  A entrada termina em .pdf? use "pdf2md ARQUIVO.pdf".
  A entrada termina em .md?  use "pdf2md split ARQUIVO.md --split-size 8M".

O processamento é incremental: o PDF é aberto uma vez, mas convertido em
lotes de páginas e gravado em disco a cada lote. A memória fica limitada ao
tamanho do lote, não ao tamanho do PDF. Tags HTML residuais e linhas em
branco excessivas são removidas por padrão; blocos de código são preservados.
"""

_EPILOG = """\
GUIA DETALHADO

1) Converter um PDF em Markdown
   pdf2md manual.pdf

   Saída padrão: manual.md, no mesmo diretório do PDF.
   Para escolher outro ARQUIVO de saída:
     pdf2md manual.pdf -o docs/manual.md

   Atenção: -o/--output do modo de conversão é um ARQUIVO .md, não um
   diretório. O diretório pai é criado se necessário.

2) Testar apenas algumas páginas de um PDF grande
   pdf2md manual.pdf --pages 0-99 -o teste.md

   --pages usa índices 0-based e intervalos inclusivos:
     0-99       -> as 100 primeiras páginas
     1,5,10-20  -> páginas 1, 5, 10 até 20

3) Converter um PDF e fatiar o Markdown gerado
   pdf2md manual.pdf --split-size 8M

   Gera manual.md e, depois, as partes:
     manual_part_00.md, manual_part_01.md, ...
   Por padrão o manual.md completo é removido após o split.
   Para preservá-lo, adicione --keep-full.

4) Fatiar um Markdown que JÁ EXISTE
   pdf2md split manual.md --split-size 8M

   Gera manual_part_00.md, manual_part_01.md, ... ao lado do original.
   O manual.md de entrada NUNCA é removido.
   Este modo não usa --keep-full e não abre PDF.

5) Escolher diretório e nomes das partes de um .md existente
   pdf2md split manual.md --split-size 8M --output-dir partes
   pdf2md split manual.md --split-size 8M --prefix capitulo_

   O primeiro gera partes/manual_part_00.md, partes/manual_part_01.md...
   O segundo gera capitulo_00.md, capitulo_01.md... no mesmo diretório
   do manual.md.

6) Substituir resultados anteriores
   pdf2md manual.pdf --split-size 8M --overwrite
   pdf2md split manual.md --split-size 8M --overwrite

ENTENDA OS DOIS TIPOS DE FATIAMENTO
  A) --split-size no modo de conversão (entrada .pdf)
     - Fatia o Markdown RECÉM-GERADO a partir do PDF.
     - O .md completo é removido após sucesso, salvo com --keep-full.
     - As partes ficam no diretório da saída (-o) ou do PDF.

  B) pdf2md split (entrada .md)
     - Fatia um Markdown JÁ EXISTENTE.
     - O arquivo de entrada é sempre preservado.
     - Não aceita --keep-full; o original nunca é apagado.
     - Use --output-dir e --prefix para controlar destino e nomes.

  Em ambos os casos, o split:
     - requer Linux e o utilitário GNU split no PATH;
     - gera arquivos com sufixo numérico: prefixo00.md, prefixo01.md...;
     - usa -C (bytes) e pode dividir uma linha individual muito longa.

COMO ESCOLHER O TAMANHO
  Exemplos aceitos: 500K, 1M, 8M, 8MB, 500000.
  O tamanho é um limite aproximado. Para NotebookLM, 8M costuma ser
  suficiente. Não use um valor menor que a maior linha do Markdown.

ARQUIVOS GERADOS
  PDF manual.pdf, sem -o        ->  manual.md
  PDF manual.pdf, --split-size  ->  manual_part_00.md...
  PDF com -o docs/manual.md     ->  docs/manual.md e docs/manual_part_00.md...
  MD  azure_entra_id.md, split  ->  azure_entra_id_part_00.md...
  split --output-dir partes     ->  partes/azure_entra_id_part_00.md...
  split --prefix cap_           ->  cap_00.md, cap_01.md...

ERROS COMUNS E SOLUÇÕES
  "a entrada é um arquivo Markdown, não um PDF"
      Você passou um .md no modo de conversão.
      Use: pdf2md split ARQUIVO.md --split-size 8M

  "o arquivo de saída já existe"
      Use --overwrite ou escolha outro caminho com -o.

  "já existem N parte(s)"
      Use --overwrite para substituir as partes antigas.

  "utilitário 'split' não encontrado" ou "requer Linux"
      O split usa GNU coreutils e só funciona em Linux.
      Verifique com: command -v split

  "PDF protegido por senha"
      Remova a proteção do PDF antes de converter.

  "nenhum texto extraível"
      O PDF pode ser digitalizado; aplique OCR antes de converter.

AJUDA ESPECÍFICA
  pdf2md              sem argumentos: mostra esta ajuda (atalho para -h)
  pdf2md split        sem argumentos: mostra a ajuda do modo split
  pdf2md split -h     ajuda e exemplos do fatiamento de .md existente
  pdf2md --version    mostra a versão instalada

PROGRESSO
  Em TTY, uma barra verde é atualizada in-place. Em pipes/logs, são
  impressos apenas marcos de 25%. Use NO_COLOR=1 ou --quiet para reduzir
  a saída; o resumo final continua sendo exibido.

CÓDIGOS DE SAÍDA
  0    sucesso
  1    erro de I/O, PDF inválido/protegido ou falha de conversão
  2    uso inválido, dependência ausente ou SO incompatível
  130  interrupção manual (Ctrl+C)
"""

_SPLIT_DESCRIPTION = """\
Fatia um arquivo Markdown que JÁ EXISTE em partes, usando o GNU split.
Nenhum PDF é aberto ou convertido.

COMECE AQUI:
  pdf2md split azure_entra_id.md --split-size 1M

  Saída no mesmo diretório:
    azure_entra_id_part_00.md
    azure_entra_id_part_01.md
    ...

ATENÇÃO: este comando NÃO converte PDF. Se sua entrada for PDF, use:
  pdf2md arquivo.pdf --split-size 1M

O arquivo .md de entrada NUNCA é removido.
Executar "pdf2md split" sem argumentos mostra esta ajuda.
"""

_SPLIT_EPILOG = """\
GUIA DO MODO SPLIT

1) O caso mais simples
   pdf2md split manual.md --split-size 8M

   Cria manual_part_00.md, manual_part_01.md... ao lado de manual.md.
   O manual.md original é preservado.

2) Escolher o diretório de destino
   pdf2md split manual.md --split-size 8M --output-dir partes

   Cria partes/manual_part_00.md, partes/manual_part_01.md...
   O diretório é criado se não existir.

3) Escolher o nome das partes
   pdf2md split manual.md --split-size 8M --prefix capitulo_

   Cria capitulo_00.md, capitulo_01.md... em vez de manual_part_00.md...
   O prefixo é literal: inclua o separador desejado, como "_" ou "-".
   Não use barras no prefixo; use --output-dir para o diretório.

4) Substituir partes antigas
   pdf2md split manual.md --split-size 8M --overwrite

   Sem --overwrite, o comando recusa sobrescrever partes existentes.

NOMES E DESTINO
  Padrão:
    <stem>_part_00.md, <stem>_part_01.md...
  Com --prefix NOME:
    NOME00.md, NOME01.md...
  Com --output-dir DIR:
    DIR/<prefixo>00.md, DIR/<prefixo>01.md...

REGRAS
  - A entrada deve ser .md ou .markdown e existir.
  - O arquivo de entrada é sempre preservado; não há remoção.
  - --keep-full não existe neste modo, pois nada é removido.
  - Requer Linux e o GNU split no PATH.
  - --split-size é obrigatório (ex.: 1M, 8M, 500K).

ERROS COMUNS
  "o subcomando split aceita um arquivo .md ou .markdown"
      Você passou PDF/imagem. Use o modo de conversão para PDF.

  "já existem N parte(s)"
      Use --overwrite ou apague as partes antigas.

  "diretório de saída é um arquivo"
      -o/--output-dir deve ser um diretório, não um arquivo.

  "prefixo de partes inválido"
      Não use / ou \\ no prefixo; use --output-dir para o diretório.

CÓDIGOS DE SAÍDA
  0    sucesso
  1    erro de I/O ou falha no split
  2    uso inválido, dependência ausente ou SO incompatível
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        usage=(
            "%(prog)s [opções] ENTRADA.pdf\n"
            "       %(prog)s split [opções] ARQUIVO.md"
        ),
        description=_DESCRIPTION,
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
        add_help=False,
    )
    parser.add_argument(
        "-h",
        "--help",
        action="help",
        help="mostra esta ajuda detalhada e sai",
    )
    parser.add_argument(
        "input",
        metavar="ENTRADA.pdf",
        help=(
            "caminho do PDF a converter; para fatiar um .md existente "
            "use 'pdf2md split ARQUIVO.md'"
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="SAIDA.md",
        help=(
            "ARQUIVO .md de saída no modo conversão, não um diretório "
            "(padrão: mesmo nome do PDF com .md)"
        ),
    )

    conversion = parser.add_argument_group("conversão")
    conversion.add_argument(
        "--pages",
        metavar="ESPEC",
        type=_pages_arg,
        help=(
            "seleciona páginas para teste (0-based, inclusivo); "
            "ex.: 0-100 ou 1,5,10-20"
        ),
    )
    conversion.add_argument(
        "--clean",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "remove HTML residual e colapsa linhas em branco (padrão: ativado); "
            "use --no-clean para preservar a saída bruta"
        ),
    )
    conversion.add_argument(
        "--batch-size",
        metavar="N",
        type=_batch_size_arg,
        default=DEFAULT_BATCH_SIZE,
        help=(
            "páginas por lote, de 1 a %d (padrão: %d); "
            "lotes menores reduzem a RAM" % (MAX_BATCH_SIZE, DEFAULT_BATCH_SIZE)
        ),
    )

    splitting = parser.add_argument_group("fatiamento (Linux/GNU coreutils)")
    splitting.add_argument(
        "--split-size",
        metavar="TAMANHO",
        type=_size_arg,
        help=(
            "fatia o Markdown GERADO a partir do PDF (ex.: 8M, 500K); "
            "para fatiar um .md existente use 'pdf2md split'; requer Linux"
        ),
    )
    splitting.add_argument(
        "--keep-full",
        action="store_true",
        help=(
            "somente no modo conversão: mantém o .md monolítico após o split; "
            "sem esta flag ele é removido após o sucesso"
        ),
    )

    execution = parser.add_argument_group("execução")
    execution.add_argument(
        "--overwrite",
        action="store_true",
        help="substitui o .md de saída e as partes já existentes",
    )
    execution.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="silencia o progresso no stderr (erros e resumo continuam)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="mostra a versão instalada e sai",
    )
    return parser


def build_split_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"{APP_NAME} split",
        description=_SPLIT_DESCRIPTION,
        epilog=_SPLIT_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
        add_help=False,
    )
    parser.add_argument(
        "-h",
        "--help",
        action="help",
        help="mostra esta ajuda detalhada e sai",
    )
    parser.add_argument(
        "input",
        metavar="ARQUIVO.md",
        help="Markdown existente a fatiar (o arquivo é preservado)",
    )
    parser.add_argument(
        "--split-size",
        metavar="TAMANHO",
        type=_size_arg,
        required=True,
        help=(
            "obrigatório: tamanho máximo aproximado de cada parte "
            "(ex.: 8M, 500K, 8MB)"
        ),
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        metavar="DIR",
        help=(
            "DIRETÓRIO das partes, não um arquivo "
            "(padrão: o mesmo diretório do .md); criado se não existir"
        ),
    )
    parser.add_argument(
        "--prefix",
        metavar="PREFIXO",
        help=(
            "prefixo literal dos arquivos de saída, sem barras; "
            "padrão: <stem>_part_ (ex.: capitulo_ gera capitulo_00.md)"
        ),
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="substitui partes existentes com o mesmo prefixo",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="silencia o progresso no stderr (erros e resumo continuam)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="mostra a versão instalada e sai",
    )
    return parser


def _warn_low_disk(
    destination: Path, source_size: int, split_requested: bool
) -> None:
    """Aviso não bloqueante; a falha real de ENOSPC é tratada na escrita."""
    try:
        free = shutil.disk_usage(destination.parent).free
    except OSError:
        return
    multiplier = 1.5 if split_requested else 1.0
    recommended = max(MIN_FREE_SPACE_WARN, int(source_size * multiplier))
    if free < recommended:
        print(
            "pdf2md: aviso: espaço livre possivelmente insuficiente em "
            f"{destination.parent}: {format_bytes(free)} disponíveis; "
            f"recomendado ~{format_bytes(recommended)}.",
            file=sys.stderr,
            flush=True,
        )


def _print_summary(
    result: ConversionResult,
    split_result: SplitResult | None,
) -> None:
    print(f"Markdown : {result.output} ({format_bytes(result.size_bytes)})")
    print(f"Páginas  : {result.selected_pages} de {result.total_pages}")
    rate = (
        result.selected_pages / result.elapsed_seconds
        if result.elapsed_seconds > 0
        else 0.0
    )
    print(
        f"Tempo    : {format_duration(result.elapsed_seconds)} "
        f"({rate:.1f} páginas/s)"
    )
    if split_result is None:
        return

    print(f"Partes   : {len(split_result.parts)}")
    for part in split_result.parts[:5]:
        print(f"  {part.name}")
    if len(split_result.parts) > 5:
        print(f"  ... (+{len(split_result.parts) - 5} arquivo(s))")
    if split_result.full_removed:
        print("Completo : removido (use --keep-full para preservá-lo)")
    else:
        print("Completo : preservado")


def _print_split_summary(
    source: Path,
    source_size: int,
    result: SplitResult,
    output_dir: Path,
) -> None:
    print(f"Origem   : {source} ({format_bytes(source_size)})")
    print(f"Partes   : {len(result.parts)}")
    for part in result.parts[:5]:
        print(f"  {part.name}")
    if len(result.parts) > 5:
        print(f"  ... (+{len(result.parts) - 5} arquivo(s))")
    print(f"Saída    : {output_dir}")
    print(f"Tempo    : {format_duration(result.elapsed_seconds)}")
    print("Original : preservado")


def _run(args: argparse.Namespace, reporter: ConsoleProgress) -> int:
    source = Path(args.input).expanduser()
    if not source.exists():
        raise Pdf2MdError(f"arquivo de entrada não encontrado: {source}")
    if not source.is_file():
        raise Pdf2MdError(f"o caminho de entrada não é um arquivo: {source}")

    try:
        source = source.resolve()
        source_size = source.stat().st_size
    except OSError as exc:
        raise Pdf2MdError(
            _os_error_message(exc, f"não foi possível acessar {source}")
        ) from exc

    if source.suffix.lower() in {".md", ".markdown"}:
        hint_size = args.split_size or "8M"
        raise UsageError(
            "a entrada é um arquivo Markdown, não um PDF. "
            "O modo de conversão espera ENTRADA.pdf.\n"
            "Para fatiar um Markdown já existente, use o subcomando split:\n"
            f"  {APP_NAME} split {shlex.quote(source.name)} "
            f"--split-size {hint_size}"
        )

    if args.output:
        destination = Path(args.output).expanduser()
    else:
        destination = source.with_suffix(".md")
    try:
        destination = destination.resolve(strict=False)
    except OSError as exc:
        raise Pdf2MdError(
            _os_error_message(exc, f"caminho de saída inválido: {destination}")
        ) from exc

    if source == destination:
        raise UsageError(
            "a saída não pode ser o próprio PDF; escolha outro caminho com -o"
        )
    if destination.exists() and not destination.is_file():
        raise Pdf2MdError(
            f"a saída não é um arquivo regular: {destination}"
        )

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Pdf2MdError(
            _os_error_message(
                exc, f"não foi possível criar o diretório {destination.parent}"
            )
        ) from exc

    if destination.exists() and not args.overwrite:
        raise Pdf2MdError(
            f"o arquivo de saída já existe: {destination}. "
            "Use --overwrite para substituí-lo."
        )

    splitter: LinuxSplitter | None = None
    if args.split_size:
        splitter = LinuxSplitter(
            args.split_size,
            keep_full=args.keep_full,
            overwrite=args.overwrite,
            progress=reporter.info,
        )
        # Falha cedo: não gaste minutos convertendo se o split não for possível.
        splitter.validate_environment()
        existing_parts = find_existing_parts(destination)
        if existing_parts and not args.overwrite:
            raise Pdf2MdError(
                f"já existem {len(existing_parts)} parte(s) para "
                f"{destination.name} em {destination.parent}. "
                "Use --overwrite para substituí-las."
            )
    elif args.keep_full:
        print(
            "pdf2md: aviso: --keep-full só tem efeito com --split-size; ignorando.",
            file=sys.stderr,
            flush=True,
        )

    _warn_low_disk(destination, source_size, splitter is not None)

    reporter.info(f"Saída: {destination}")
    reporter.info(
        "Limpeza: " + ("ativada" if args.clean else "desativada")
    )

    converter = PdfToMarkdownConverter(
        ConversionOptions(
            page_spec=args.pages,
            batch_size=args.batch_size,
            clean=args.clean,
            overwrite=args.overwrite,
        ),
        progress=reporter.info,
        batch_progress=reporter.update,
    )
    result = converter.convert(source, destination)

    split_result: SplitResult | None = None
    if splitter is not None:
        try:
            split_result = splitter.split(destination)
        except SplitError as exc:
            raise SplitError(
                f"{exc} O Markdown completo foi preservado em {destination}."
            ) from exc

    _print_summary(result, split_result)
    return EXIT_OK


def _run_split(args: argparse.Namespace, reporter: ConsoleProgress) -> int:
    source = Path(args.input).expanduser()
    if not source.exists():
        raise Pdf2MdError(f"arquivo de entrada não encontrado: {source}")
    if not source.is_file():
        raise Pdf2MdError(f"o caminho de entrada não é um arquivo: {source}")
    if source.suffix.lower() not in {".md", ".markdown"}:
        raise UsageError(
            "o subcomando split aceita um arquivo .md ou .markdown; "
            f"recebido: {source.name}"
        )

    try:
        source = source.resolve()
        source_size = source.stat().st_size
    except OSError as exc:
        raise Pdf2MdError(
            _os_error_message(exc, f"não foi possível acessar {source}")
        ) from exc

    if args.output_dir:
        output_dir = Path(args.output_dir).expanduser()
    else:
        output_dir = source.parent
    try:
        output_dir = output_dir.resolve(strict=False)
    except OSError as exc:
        raise Pdf2MdError(
            _os_error_message(
                exc, f"diretório de saída inválido: {output_dir}"
            )
        ) from exc
    if output_dir.exists() and not output_dir.is_dir():
        raise Pdf2MdError(
            f"o destino das partes é um arquivo, não um diretório: {output_dir}"
        )

    prefix = (
        _validate_prefix(args.prefix)
        if args.prefix
        else f"{source.stem}_part_"
    )
    existing_parts = find_existing_parts(
        source, prefix=prefix, output_dir=output_dir
    )
    if existing_parts and not args.overwrite:
        raise Pdf2MdError(
            f"já existem {len(existing_parts)} parte(s) com prefixo "
            f"{prefix!r} em {output_dir}. Use --overwrite para substituí-las."
        )

    splitter = LinuxSplitter(
        args.split_size,
        keep_full=True,
        overwrite=args.overwrite,
        progress=reporter.info,
        output_dir=output_dir,
        prefix=prefix,
    )
    splitter.validate_environment()

    reporter.info(f"Entrada: {source} ({format_bytes(source_size)})")
    reporter.info(f"Destino: {output_dir}/{prefix}NN.md")
    reporter.info(f"Partes de até {args.split_size}; original preservado.")

    result = splitter.split(source)
    _print_split_summary(source, source_size, result, output_dir)
    return EXIT_OK


def _run_with_errors(
    action: Callable[[], int],
    reporter: ConsoleProgress,
) -> int:
    try:
        try:
            return action()
        finally:
            # Em erro, evita que a mensagem seja impressa em cima da barra.
            reporter.close()
    except Pdf2MdError as exc:
        label = (
            "erro de uso/dependência"
            if exc.exit_code == EXIT_USAGE_OR_DEPENDENCY
            else "erro"
        )
        print(f"{APP_NAME}: {label}: {exc}", file=sys.stderr, flush=True)
        return exc.exit_code
    except KeyboardInterrupt:
        print(
            f"{APP_NAME}: interrompido pelo usuário.",
            file=sys.stderr,
            flush=True,
        )
        return EXIT_INTERRUPTED
    except OSError as exc:
        print(
            f"{APP_NAME}: erro de I/O: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return EXIT_IO
    except Exception as exc:  # pragma: no cover - salvaguarda de produção
        if os.environ.get("PDF2MD_DEBUG"):
            traceback.print_exc()
        print(
            f"{APP_NAME}: erro inesperado: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return EXIT_IO


def main(argv: Sequence[str] | None = None) -> int:
    tokens = list(sys.argv[1:] if argv is None else argv)

    # Sem argumentos é um atalho explícito para -h, não um erro.
    if not tokens:
        build_parser().print_help()
        return EXIT_OK

    if tokens[0] == "split":
        split_parser = build_split_parser()
        if len(tokens) == 1:
            split_parser.print_help()
            return EXIT_OK
        split_args = split_parser.parse_args(tokens[1:])
        split_reporter = ConsoleProgress(enabled=not split_args.quiet)
        return _run_with_errors(
            lambda: _run_split(split_args, split_reporter),
            split_reporter,
        )

    parser = build_parser()
    args = parser.parse_args(tokens)
    reporter = ConsoleProgress(enabled=not args.quiet)
    return _run_with_errors(lambda: _run(args, reporter), reporter)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
