"""Testes automatizados do pdf2md.

A suíte cobre:
    * sanitização de HTML e de linhas em branco;
    * parsing de páginas e tamanhos;
    * conversão real de um PDF pequeno em lotes;
    * chamada exata ao GNU split, falhas e plataforma incorreta;
    * erros de I/O e de argumentos na CLI.

Os testes de PDF usam PyMuPDF para gerar a fixture. Se as dependências de
runtime não estiverem instaladas, esses testes são pulados; os testes de
split/CLI independentes continuam executando.
"""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest

import pdf2md
from pdf2md import (
    BatchProgress,
    ConsoleProgress,
    ConversionOptions,
    DependencyError,
    LinuxSplitter,
    PageSpec,
    Pdf2MdError,
    PdfToMarkdownConverter,
    SplitError,
    find_existing_parts,
    main,
    parse_size,
    render_progress_line,
    sanitize_markdown,
)


# ---------------------------------------------------------------------------
# Fixtures e helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    """Cria um PDF de três páginas com headings e texto extraível."""
    pymupdf = pytest.importorskip("pymupdf")
    path = tmp_path / "manual.pdf"
    document = pymupdf.open()
    try:
        for index in range(3):
            page = document.new_page()
            if index == 0:
                page.insert_text((72, 72), "Manual de Teste", fontsize=24)
                page.insert_text((72, 110), "Introducao", fontsize=16)
            page.insert_text(
                (72, 150),
                f"Conteudo da pagina {index + 1}. " * 8,
                fontsize=11,
            )
        document.save(path)
    finally:
        document.close()
    return path


def _install_fake_split(
    monkeypatch: pytest.MonkeyPatch,
    *,
    part_count: int = 2,
    returncode: int = 0,
    stderr: str = "",
) -> list[tuple[list[str], dict]]:
    """Instala shutil.which + subprocess.run simulando o GNU split."""
    calls: list[tuple[list[str], dict]] = []

    monkeypatch.setattr(pdf2md.sys, "platform", "linux")
    monkeypatch.setattr(pdf2md.shutil, "which", lambda name: "/usr/bin/split")

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append((list(command), dict(kwargs)))
        if returncode != 0:
            return subprocess.CompletedProcess(
                command, returncode, stdout="", stderr=stderr
            )

        source = Path(command[-2])
        prefix = Path(command[-1])
        content = source.read_text(encoding="utf-8")
        # Reparte em partes aproximadamente iguais, como o split faria.
        width = max(1, (len(content) + part_count - 1) // part_count)
        for index in range(part_count):
            chunk = content[index * width : (index + 1) * width]
            if not chunk:
                continue
            prefix.with_name(f"{prefix.name}{index:02d}.md").write_text(
                chunk, encoding="utf-8"
            )
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(pdf2md.subprocess, "run", fake_run)
    return calls


# ---------------------------------------------------------------------------
# Sanitização
# ---------------------------------------------------------------------------


def test_sanitize_removes_html_and_collapses_blank_lines() -> None:
    raw = (
        "<h1>Título</h1>\r\n\r\n"
        "<b>negrito</b> e <sup>2</sup> <spu>x</spu>\r\n\r\n\r\n\r\n"
        "Texto &amp; mais.\r\n"
    )
    assert sanitize_markdown(raw) == (
        "Título\n\nnegrito e 2 x\n\nTexto & mais.\n"
    )


def test_sanitize_preserves_fenced_and_inline_code() -> None:
    raw = (
        "Use `<b>` literalmente.\n\n\n\n"
        "```html\n"
        "<span>preservado</span>\n\n\n\n"
        "</span>\n"
        "```\n"
    )
    cleaned = sanitize_markdown(raw)
    assert "Use `<b>` literalmente." in cleaned
    assert "<span>preservado</span>" in cleaned
    # As linhas em branco internas ao bloco de código não são colapsadas.
    assert "<span>preservado</span>\n\n\n\n</span>" in cleaned


def test_sanitize_unknown_tags_are_not_destroyed() -> None:
    # Autolinks e comparações não são tags HTML conhecidas.
    raw = "<https://example.com> e <T> nao sao tags residuais.\n"
    assert sanitize_markdown(raw) == raw


def test_no_clean_only_normalizes_newlines() -> None:
    raw = "<b>x</b>\r\n\r\n\r\n\r\ny\r\n"
    assert sanitize_markdown(raw, clean=False) == "<b>x</b>\n\n\n\ny\n"


# ---------------------------------------------------------------------------
# Progresso
# ---------------------------------------------------------------------------


def _progress(
    processed: int = 366,
    total: int = 732,
    *,
    elapsed: float = 61.0,
    eta: float = 60.0,
) -> BatchProgress:
    return BatchProgress(
        batch_index=1,
        batch_count=4,
        first_page=0,
        last_page=31,
        processed_pages=processed,
        total_pages=total,
        elapsed_seconds=elapsed,
        eta_seconds=eta,
        batch_seconds=3.0,
    )


def test_render_progress_line_uses_green_bar_and_stats() -> None:
    line = render_progress_line(
        _progress(), bar_width=16, color=True, unicode_blocks=True
    )
    assert "\x1b[1;32m" in line
    assert line.count("█") == 8
    assert line.count("░") == 8
    assert "50.0%" in line
    assert "366/732 páginas" in line
    assert "01:01" in line
    assert "ETA 01:00" in line


def test_render_progress_line_ascii_fallback() -> None:
    line = render_progress_line(
        _progress(), bar_width=10, color=False, unicode_blocks=False
    )
    assert "\x1b[" not in line
    assert "#" in line and "-" in line
    assert "50.0%" in line


def test_console_progress_interactive_redraws_single_line() -> None:
    stream = io.StringIO()
    bar = ConsoleProgress(
        stream=stream, interactive=True, color=True, enabled=True
    )
    bar.update(_progress(processed=366, eta=60.0))
    partial = stream.getvalue()
    assert "\r" in partial
    assert "Convertendo" in partial
    assert not partial.endswith("\n")

    bar.update(_progress(processed=732, eta=0.0))
    complete = stream.getvalue()
    assert complete.endswith("\n")
    assert "100.0%" in complete
    bar.close()
    assert stream.getvalue() == complete


def test_console_progress_non_tty_prints_only_milestones() -> None:
    stream = io.StringIO()
    bar = ConsoleProgress(
        stream=stream, interactive=False, color=False, enabled=True
    )
    for processed in (183, 366, 549, 732):
        bar.update(_progress(processed=processed, eta=0.0))
    lines = stream.getvalue().splitlines()
    assert len(lines) == 4
    assert all("Convertendo" in line for line in lines)
    assert "[1/" not in stream.getvalue()


def test_console_progress_quiet_is_silent() -> None:
    stream = io.StringIO()
    bar = ConsoleProgress(
        stream=stream, enabled=False, interactive=True, color=True
    )
    bar.info("ignorado")
    bar.update(_progress())
    bar.close()
    assert stream.getvalue() == ""


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("0", [0]),
        ("0-2", [0, 1, 2]),
        ("1,5,10-12", [1, 5, 10, 11, 12]),
        ("2,0-1,2", [2, 0, 1]),
        (" 0 - 1 , 3 ", [0, 1, 3]),
    ],
)
def test_page_spec_parses_and_resolves(spec: str, expected: list[int]) -> None:
    assert PageSpec.parse(spec).resolve(20) == expected


@pytest.mark.parametrize("spec", ["", " ", "a", "1-", "-1", "3-1", "1,,2"])
def test_page_spec_rejects_invalid_syntax(spec: str) -> None:
    with pytest.raises(ValueError):
        PageSpec.parse(spec)


def test_page_spec_rejects_out_of_range() -> None:
    with pytest.raises(ValueError, match="excede"):
        PageSpec.parse("0-10").resolve(10)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("8M", "8M"),
        ("8m", "8M"),
        ("8MB", "8MB"),
        ("500K", "500K"),
        ("500000", "500000"),
        (" 1G ", "1G"),
    ],
)
def test_parse_size(value: str, expected: str) -> None:
    assert parse_size(value) == expected


@pytest.mark.parametrize("value", ["", "0", "0M", "1.5M", "-1M", "100B", "M"])
def test_parse_size_rejects_invalid(value: str) -> None:
    with pytest.raises(ValueError):
        parse_size(value)


# ---------------------------------------------------------------------------
# Conversão
# ---------------------------------------------------------------------------


def test_conversion_is_batched_and_reuses_headers(
    sample_pdf: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pymupdf4llm = pytest.importorskip("pymupdf4llm")
    real_to_markdown = pymupdf4llm.to_markdown
    calls: list[dict] = []

    def wrapped(*args, **kwargs):
        calls.append(dict(kwargs))
        return real_to_markdown(*args, **kwargs)

    monkeypatch.setattr(pymupdf4llm, "to_markdown", wrapped)
    output = tmp_path / "manual.md"
    batch_updates: list[BatchProgress] = []
    converter = PdfToMarkdownConverter(
        ConversionOptions(batch_size=2, clean=True),
        batch_progress=batch_updates.append,
    )
    result = converter.convert(sample_pdf, output)

    assert result.selected_pages == 3
    assert result.total_pages == 3
    assert result.output == output
    assert output.exists()

    content = output.read_text(encoding="utf-8")
    assert content.startswith("# Manual de Teste")
    assert "Conteudo da pagina 1" in content
    assert "Conteudo da pagina 3" in content

    assert len(calls) == 2
    assert calls[0]["pages"] == [0, 1]
    assert calls[1]["pages"] == [2]
    assert calls[0]["hdr_info"] is calls[1]["hdr_info"]
    assert calls[0]["ignore_images"] is True
    assert calls[0]["write_images"] is False

    assert len(batch_updates) == 2
    assert [item.batch_index for item in batch_updates] == [1, 2]
    assert [item.processed_pages for item in batch_updates] == [2, 3]
    assert batch_updates[-1].total_pages == 3


def test_conversion_batch_failure_cleans_temporary_file(
    sample_pdf: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pymupdf4llm = pytest.importorskip("pymupdf4llm")

    def boom(*args, **kwargs):
        raise RuntimeError("falha simulada no conversor")

    monkeypatch.setattr(pymupdf4llm, "to_markdown", boom)
    output = tmp_path / "manual.md"
    converter = PdfToMarkdownConverter(ConversionOptions(batch_size=2))

    with pytest.raises(Pdf2MdError, match="falha ao converter as páginas"):
        converter.convert(sample_pdf, output)

    assert not output.exists()
    assert list(tmp_path.glob(".manual.*.md.tmp")) == []


def test_conversion_page_selection(sample_pdf: Path, tmp_path: Path) -> None:
    output = tmp_path / "recorte.md"
    converter = PdfToMarkdownConverter(
        ConversionOptions(page_spec=PageSpec.parse("1-2"), batch_size=1)
    )
    result = converter.convert(sample_pdf, output)

    assert result.selected_pages == 2
    content = output.read_text(encoding="utf-8")
    assert "Conteudo da pagina 2" in content
    assert "Conteudo da pagina 3" in content
    assert "Conteudo da pagina 1" not in content


def test_conversion_refuses_existing_output(
    sample_pdf: Path, tmp_path: Path
) -> None:
    output = tmp_path / "manual.md"
    output.write_text("existente", encoding="utf-8")
    converter = PdfToMarkdownConverter()
    with pytest.raises(Pdf2MdError, match="já existe"):
        converter.convert(sample_pdf, output)


def test_conversion_missing_input(tmp_path: Path) -> None:
    converter = PdfToMarkdownConverter()
    with pytest.raises(Pdf2MdError, match="não encontrado"):
        converter.convert(tmp_path / "nao_existe.pdf", tmp_path / "saida.md")


def test_conversion_corrupt_pdf(tmp_path: Path) -> None:
    pytest.importorskip("pymupdf")
    corrupt = tmp_path / "corrompido.pdf"
    corrupt.write_bytes(b"isto nao e um pdf")
    converter = PdfToMarkdownConverter()
    with pytest.raises(Pdf2MdError, match="abrir|corrompido"):
        converter.convert(corrupt, tmp_path / "saida.md")


def test_conversion_encrypted_pdf(tmp_path: Path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    encrypted = tmp_path / "protegido.pdf"
    document = pymupdf.open()
    try:
        page = document.new_page()
        page.insert_text((72, 72), "Segredo", fontsize=12)
        document.save(
            encrypted,
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw="senha",
            owner_pw="senha",
        )
    finally:
        document.close()

    converter = PdfToMarkdownConverter()
    with pytest.raises(Pdf2MdError, match="senha"):
        converter.convert(encrypted, tmp_path / "saida.md")


def test_conversion_no_extractable_text(tmp_path: Path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    blank = tmp_path / "vazio.pdf"
    document = pymupdf.open()
    try:
        document.new_page()
        document.save(blank)
    finally:
        document.close()

    converter = PdfToMarkdownConverter()
    with pytest.raises(Pdf2MdError, match="OCR|texto"):
        converter.convert(blank, tmp_path / "saida.md")


# ---------------------------------------------------------------------------
# Split
# ---------------------------------------------------------------------------


def test_split_command_and_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "manual.md"
    original = "conteudo\n" * 100
    source.write_text(original, encoding="utf-8")
    calls = _install_fake_split(monkeypatch, part_count=2)

    splitter = LinuxSplitter("8M", keep_full=True)
    result = splitter.split(source)

    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command[0] == "/usr/bin/split"
    assert command[1:5] == [
        "-C",
        "8M",
        "-d",
        "--additional-suffix=.md",
    ]
    assert command[5] == str(source)
    assert Path(command[6]).name == "manual_part_"
    assert "shell" not in kwargs
    assert kwargs["check"] is False
    assert kwargs["capture_output"] is True
    assert kwargs["text"] is True

    assert source.exists()
    assert [part.name for part in result.parts] == [
        "manual_part_00.md",
        "manual_part_01.md",
    ]
    assert result.full_removed is False
    assert "".join(part.read_text(encoding="utf-8") for part in result.parts) == original


def test_split_removes_full_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "manual.md"
    source.write_text("conteudo\n" * 50, encoding="utf-8")
    _install_fake_split(monkeypatch, part_count=2)

    result = LinuxSplitter("500K").split(source)

    assert result.full_removed is True
    assert not source.exists()
    assert all(part.exists() for part in result.parts)


def test_split_failure_keeps_full_and_no_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "manual.md"
    source.write_text("conteudo\n", encoding="utf-8")
    _install_fake_split(
        monkeypatch,
        returncode=1,
        stderr="split: falha simulada",
    )

    with pytest.raises(SplitError, match="código 1"):
        LinuxSplitter("1K").split(source)

    assert source.exists()
    assert find_existing_parts(source) == []
    assert list(tmp_path.glob(".manual.split-*")) == []


def test_split_requires_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf2md.sys, "platform", "darwin")
    with pytest.raises(DependencyError, match="Linux"):
        LinuxSplitter("8M").validate_environment()


def test_split_requires_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf2md.sys, "platform", "linux")
    monkeypatch.setattr(pdf2md.shutil, "which", lambda name: None)
    with pytest.raises(DependencyError, match="coreutils|split"):
        LinuxSplitter("8M").validate_environment()


def test_split_refuses_existing_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "manual.md"
    source.write_text("conteudo\n", encoding="utf-8")
    (tmp_path / "manual_part_00.md").write_text("antigo", encoding="utf-8")
    _install_fake_split(monkeypatch)

    with pytest.raises(Pdf2MdError, match="já existem"):
        LinuxSplitter("8M").split(source)


def test_split_overwrite_replaces_and_removes_stale_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "manual.md"
    source.write_text("conteudo\n" * 20, encoding="utf-8")
    stale = tmp_path / "manual_part_99.md"
    stale.write_text("antigo", encoding="utf-8")
    _install_fake_split(monkeypatch, part_count=2)

    result = LinuxSplitter("8M", overwrite=True, keep_full=True).split(source)

    assert not stale.exists()
    assert all(part.exists() for part in result.parts)
    assert source.exists()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_missing_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main([str(tmp_path / "nao_existe.pdf")])
    captured = capsys.readouterr()
    assert code == 1
    assert "não encontrado" in captured.err


def test_cli_invalid_pages_exit_code(
    sample_pdf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main([str(sample_pdf), "--pages", "3-1"])
    assert exc_info.value.code == 2
    assert "invertido" in capsys.readouterr().err


def test_cli_invalid_split_size_exit_code(
    sample_pdf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main([str(sample_pdf), "--split-size", "100B"])
    assert exc_info.value.code == 2
    assert "tamanho inválido" in capsys.readouterr().err


def test_cli_output_exists_without_overwrite(
    sample_pdf: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "manual.md"
    output.write_text("antigo", encoding="utf-8")
    code = main([str(sample_pdf), "-o", str(output)])
    assert code == 1
    assert "já existe" in capsys.readouterr().err


def test_cli_markdown_input_points_to_split_subcommand(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markdown = tmp_path / "azure_entra_id.md"
    markdown.write_text("conteudo\n", encoding="utf-8")

    code = main([str(markdown), "--split-size", "1M"])

    assert code == 2
    err = capsys.readouterr().err
    assert "a entrada é um arquivo Markdown" in err
    assert "pdf2md split azure_entra_id.md --split-size 1M" in err


def test_cli_split_subcommand_default_prefix_and_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "azure_entra_id.md"
    source.write_text("conteudo\n" * 100, encoding="utf-8")
    calls = _install_fake_split(monkeypatch, part_count=2)

    code = main(["split", str(source), "--split-size", "1K", "--quiet"])

    assert code == 0
    assert source.exists()
    parts = find_existing_parts(source)
    assert [part.name for part in parts] == [
        "azure_entra_id_part_00.md",
        "azure_entra_id_part_01.md",
    ]
    assert Path(calls[0][0][-1]).name == "azure_entra_id_part_"
    captured = capsys.readouterr()
    assert "Partes   : 2" in captured.out
    assert "Original : preservado" in captured.out


def test_cli_split_subcommand_output_dir_and_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "manual.md"
    source.write_text("conteudo\n" * 100, encoding="utf-8")
    output_dir = tmp_path / "partes"
    calls = _install_fake_split(monkeypatch, part_count=2)

    code = main(
        [
            "split",
            str(source),
            "--split-size",
            "1K",
            "--output-dir",
            str(output_dir),
            "--prefix",
            "cap_",
            "--quiet",
        ]
    )

    assert code == 0
    assert source.exists()
    parts = find_existing_parts(source, prefix="cap_", output_dir=output_dir)
    assert [part.name for part in parts] == ["cap_00.md", "cap_01.md"]
    assert Path(calls[0][0][-1]).name == "cap_"
    assert "Saída    :" in capsys.readouterr().out


def test_cli_split_subcommand_rejects_non_markdown(
    sample_pdf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["split", str(sample_pdf), "--split-size", "1M"])
    assert code == 2
    assert ".md" in capsys.readouterr().err


def test_cli_split_subcommand_refuses_existing_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "manual.md"
    source.write_text("conteudo\n", encoding="utf-8")
    (tmp_path / "manual_part_00.md").write_text("antigo", encoding="utf-8")
    calls = _install_fake_split(monkeypatch)

    code = main(["split", str(source), "--split-size", "1K", "--quiet"])

    assert code == 1
    assert calls == []
    assert "já existem" in capsys.readouterr().err


def test_cli_split_subcommand_rejects_prefix_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "manual.md"
    source.write_text("conteudo\n", encoding="utf-8")

    code = main(
        [
            "split",
            str(source),
            "--split-size",
            "1K",
            "--prefix",
            "../fora_",
        ]
    )

    assert code == 2
    assert "prefixo de partes inválido" in capsys.readouterr().err


def test_cli_progress_does_not_emit_verbose_batch_lines(
    sample_pdf: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "manual.md"
    code = main(
        [
            str(sample_pdf),
            "-o",
            str(output),
            "--batch-size",
            "1",
        ]
    )
    assert code == 0
    err = capsys.readouterr().err
    assert "Convertendo" in err
    assert "100.0%" in err
    assert "[1/3]" not in err
    assert "lote " not in err


def test_cli_help_has_examples_and_exit_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])
    assert exc_info.value.code == 0
    help_text = capsys.readouterr().out
    assert "COMECE AQUI" in help_text
    assert "GUIA DETALHADO" in help_text
    assert "pdf2md split" in help_text
    assert "ERROS COMUNS E SOLUÇÕES" in help_text
    assert "CÓDIGOS DE SAÍDA" in help_text
    assert "0-based" in help_text
    assert "mostra esta ajuda detalhada" in help_text


def test_cli_split_help_is_specific(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["split", "--help"])
    assert exc_info.value.code == 0
    help_text = capsys.readouterr().out
    assert "NÃO converte PDF" in help_text
    assert "--output-dir" in help_text
    assert "--prefix" in help_text
    assert "NUNCA é removido" in help_text
    assert "ERROS COMUNS" in help_text


def test_cli_without_arguments_shows_help_and_exit_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main([])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert "COMECE AQUI" in captured.out
    assert "GUIA DETALHADO" in captured.out
    assert "pdf2md split" in captured.out
    assert "sem argumentos: mostra esta ajuda" in captured.out


def test_cli_split_without_arguments_shows_split_help(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(["split"])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert "GUIA DO MODO SPLIT" in captured.out
    assert "sem argumentos mostra esta ajuda" in captured.out


def test_cli_split_end_to_end(
    sample_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "manual.md"
    calls = _install_fake_split(monkeypatch, part_count=2)

    code = main(
        [
            str(sample_pdf),
            "-o",
            str(output),
            "--split-size",
            "1M",
            "--keep-full",
            "--quiet",
        ]
    )

    assert code == 0
    assert output.exists()
    parts = find_existing_parts(output)
    assert len(parts) == 2
    assert calls[0][0][1:3] == ["-C", "1M"]
    captured = capsys.readouterr()
    assert "Partes   : 2" in captured.out
    assert "Completo : preservado" in captured.out


def test_cli_split_failure_preserves_full_markdown(
    sample_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "manual.md"
    _install_fake_split(monkeypatch, returncode=1, stderr="split: falha simulada")

    code = main(
        [
            str(sample_pdf),
            "-o",
            str(output),
            "--split-size",
            "1M",
            "--quiet",
        ]
    )

    assert code == 1
    assert output.exists()
    captured = capsys.readouterr()
    assert "falha simulada" in captured.err
    assert "Markdown completo foi preservado" in captured.err


def test_cli_split_non_linux_exits_2(
    sample_pdf: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(pdf2md.sys, "platform", "darwin")
    code = main(
        [
            str(sample_pdf),
            "-o",
            str(tmp_path / "manual.md"),
            "--split-size",
            "8M",
        ]
    )
    assert code == 2
    assert "Linux" in capsys.readouterr().err


def test_cli_keep_full_without_split_warns(
    sample_pdf: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(
        [
            str(sample_pdf),
            "-o",
            str(tmp_path / "manual.md"),
            "--keep-full",
            "--quiet",
        ]
    )
    assert code == 0
    assert "--keep-full" in capsys.readouterr().err


def test_cli_pages_subset_end_to_end(
    sample_pdf: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "primeira.md"
    code = main(
        [
            str(sample_pdf),
            "-o",
            str(output),
            "--pages",
            "0",
            "--quiet",
        ]
    )
    assert code == 0
    content = output.read_text(encoding="utf-8")
    assert "Conteudo da pagina 1" in content
    assert "Conteudo da pagina 3" not in content
    assert "Páginas  : 1 de 3" in capsys.readouterr().out
