"""
PDF Text Extractor
==================
Extrai o texto de todos os arquivos PDF em um diretório de entrada,
salva cada conteúdo em um arquivo .txt correspondente e gera um CSV
consolidado com métricas e metadados dos arquivos processados.

Uso:
    python extract_pdf.py <input_dir> [--output-dir <output_dir>]

Exemplo:
    python extract_pdf.py input-juris-pdf --output-dir output
"""

import argparse
import csv
import hashlib
import logging
import sys
from datetime import datetime
from pathlib import Path

import pdfplumber

# ---------------------------------------------------------------------------
# Configuração de logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# Colunas do CSV de métricas (na ordem exigida)
CSV_FIELDNAMES = [
    "INPUT_FILENAME",
    "FILESIZE",
    "CHARACTER_COUNT",
    "WORD_COUNT",
    "INPUT_MD5_CHECKSUM",
    "OUTPUT_FILENAME",
    "OUTPUT_MD5_CHECKSUM",
]


# ---------------------------------------------------------------------------
# Funções auxiliares
# ---------------------------------------------------------------------------

def compute_md5(filepath: Path) -> str:
    """Calcula o checksum MD5 de um arquivo lendo-o em blocos para eficiência."""
    hasher = hashlib.md5()
    with open(filepath, "rb") as fh:
        for chunk in iter(lambda: fh.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def extract_text_from_pdf(pdf_path: Path) -> str:
    """
    Extrai todo o texto de um PDF página a página usando pdfplumber.

    Args:
        pdf_path: Caminho para o arquivo PDF.

    Returns:
        Texto extraído como uma única string, com páginas separadas por
        uma linha em branco.
    """
    pages_text: list[str] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                pages_text.append(page_text)
    return "\n\n".join(pages_text)


# ---------------------------------------------------------------------------
# Processamento principal
# ---------------------------------------------------------------------------

def process_directory(input_dir: Path, output_dir: Path) -> list[dict]:
    """
    Percorre todos os arquivos PDF em *input_dir*, extrai o texto de cada um,
    salva o resultado em *output_dir* e coleta métricas por arquivo.

    Args:
        input_dir:  Diretório de entrada com os PDFs.
        output_dir: Diretório de saída para os .txt e o CSV.

    Returns:
        Lista de dicionários com as métricas de cada arquivo processado.
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    pdf_files = sorted(input_dir.glob("*.pdf"))
    if not pdf_files:
        logger.warning("Nenhum arquivo PDF encontrado em '%s'.", input_dir)
        return []

    metrics: list[dict] = []

    for pdf_path in pdf_files:
        logger.info("Processando: %s", pdf_path.name)
        try:
            # --- Metadados do arquivo de entrada ---
            filesize = pdf_path.stat().st_size
            input_md5 = compute_md5(pdf_path)

            # --- Extração de texto ---
            text = extract_text_from_pdf(pdf_path)

            # --- Salva arquivo .txt ---
            output_filename = pdf_path.stem + ".txt"
            output_path = output_dir / output_filename
            output_path.write_text(text, encoding="utf-8")

            # --- Métricas do texto extraído ---
            output_md5 = compute_md5(output_path)
            character_count = len(text)
            word_count = len(text.split())

            metrics.append(
                {
                    "INPUT_FILENAME": pdf_path.name,
                    "FILESIZE": filesize,
                    "CHARACTER_COUNT": character_count,
                    "WORD_COUNT": word_count,
                    "INPUT_MD5_CHECKSUM": input_md5,
                    "OUTPUT_FILENAME": output_filename,
                    "OUTPUT_MD5_CHECKSUM": output_md5,
                }
            )

            logger.info(
                "  -> %s salvo (%d palavras, %d caracteres).",
                output_filename,
                word_count,
                character_count,
            )

        except Exception as exc:  # noqa: BLE001
            logger.error("Erro ao processar '%s': %s", pdf_path.name, exc)

    return metrics


def save_metrics_csv(metrics: list[dict], output_dir: Path) -> Path:
    """
    Salva as métricas em um arquivo CSV delimitado por ';' no diretório de saída.

    O nome do arquivo segue o padrão: extract_metrics_yyyyMMdd_HHmmss.csv

    Args:
        metrics:    Lista de dicionários com as métricas dos arquivos processados.
        output_dir: Diretório onde o CSV será gravado.

    Returns:
        Caminho completo do arquivo CSV gerado.
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_filename = f"extract_metrics_{timestamp}.csv"
    csv_path = output_dir / csv_filename

    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDNAMES, delimiter=";")
        writer.writeheader()
        writer.writerows(metrics)

    logger.info("CSV de métricas gerado: %s", csv_filename)
    return csv_path


# ---------------------------------------------------------------------------
# Entry-point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    """Configura e retorna os argumentos da linha de comando."""
    parser = argparse.ArgumentParser(
        description="Extrai texto de PDFs e gera CSV com métricas.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exemplo:\n"
            "  python extract_pdf.py input-juris-pdf\n"
            "  python extract_pdf.py input-juris-pdf --output-dir output\n"
        ),
    )
    parser.add_argument(
        "input_dir",
        type=Path,
        help="Diretório contendo os arquivos PDF a serem processados.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="Diretório de saída para os arquivos .txt e o CSV (padrão: ./output).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    input_dir = args.input_dir.resolve()
    output_dir = args.output_dir.resolve()

    # Validações de entrada
    if not input_dir.exists():
        logger.error("Diretório de entrada não encontrado: %s", input_dir)
        sys.exit(1)
    if not input_dir.is_dir():
        logger.error("O caminho informado não é um diretório: %s", input_dir)
        sys.exit(1)

    logger.info("Diretório de entrada:  %s", input_dir)
    logger.info("Diretório de saída:    %s", output_dir)

    metrics = process_directory(input_dir, output_dir)

    if metrics:
        save_metrics_csv(metrics, output_dir)
        logger.info("Concluído! %d arquivo(s) processado(s).", len(metrics))
    else:
        logger.warning("Nenhum arquivo foi processado.")


if __name__ == "__main__":
    main()
