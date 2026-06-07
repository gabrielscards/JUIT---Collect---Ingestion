"""
Amazon Brazil Bestsellers Collector
=====================================
Coleta os 100 livros mais vendidos da Amazon.com.br, extrai os detalhes
de cada livro e envia os dados para a API de ingestão da JUIT.

Uso:
    python collect_books.py [--max-books 100] [--delay 2.0] [--dry-run]

Exemplos:
    python collect_books.py
    python collect_books.py --max-books 10 --dry-run
    python collect_books.py --delay 3.0
"""

import argparse
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# Carrega variáveis do arquivo .env (busca a partir do diretório deste script)
load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / ".env")

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------

API_URL = os.getenv("API_URL", "https://api.staging.juit.io/jobs/data-engineer/v1/ingestion/documents")
EMAIL = os.getenv("EMAIL", "")
BESTSELLERS_URL = "https://www.amazon.com.br/gp/bestsellers/books/"

DEFAULT_MAX_BOOKS = 100
DEFAULT_DELAY = 3.0  # segundos entre requisições
MAX_RETRIES = 3

SCRAPER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "DNT": "1",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

API_HEADERS = {
    "email": EMAIL,
    "Content-Type": "application/json",
}

# Meses em português e inglês para parser de datas
PT_MONTHS: dict[str, str] = {
    "janeiro": "01", "fevereiro": "02", "março": "03", "abril": "04",
    "maio": "05", "junho": "06", "julho": "07", "agosto": "08",
    "setembro": "09", "outubro": "10", "novembro": "11", "dezembro": "12",
    "jan": "01", "fev": "02", "mar": "03", "abr": "04",
    "mai": "05", "jun": "06", "jul": "07", "ago": "08",
    "set": "09", "out": "10", "nov": "11", "dez": "12",
    # English
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
}

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Sessões HTTP
# ---------------------------------------------------------------------------


def create_scraper_session() -> requests.Session:
    """Cria uma sessão HTTP com headers que simulam um navegador real."""
    session = requests.Session()
    session.headers.update(SCRAPER_HEADERS)
    return session


def create_api_session() -> requests.Session:
    """Cria uma sessão HTTP dedicada para chamadas à API da JUIT."""
    session = requests.Session()
    session.headers.update(API_HEADERS)
    return session


# ---------------------------------------------------------------------------
# Utilitários
# ---------------------------------------------------------------------------


def safe_get(soup: BeautifulSoup, selector: str) -> str:
    """Retorna o texto limpo do primeiro elemento que corresponde ao seletor CSS."""
    el = soup.select_one(selector)
    return el.get_text(strip=True) if el else ""


def parse_price(text: str) -> float:
    """
    Converte uma string de preço para float.

    Suporta formatos como 'R$ 42,90', 'R$1.234,56', '42.90'.
    Retorna 0.0 caso a conversão não seja possível.
    """
    if not text:
        return 0.0
    # Remove símbolo de moeda, espaços e caracteres não numéricos exceto vírgula/ponto
    cleaned = re.sub(r"[R$\s\xa0]", "", text)
    if "," in cleaned and "." in cleaned:
        # Formato pt-BR: "1.234,56" → "1234.56"
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        # Sem separador de milhar: "42,90" → "42.90"
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def parse_date(text: str) -> str:
    """
    Converte uma string de data para o formato yyyyMMdd.

    Suporta:
    - '28 março 2023' / '28 de março de 2023'  (pt-BR)
    - 'March 28, 2023'                          (en-US)
    - 'março 2023'  → '20230301'
    - '2023-03-28' / '2023/03/28'
    Retorna string vazia se o formato não for reconhecido.
    """
    if not text:
        return ""
    t = text.strip().lower()

    # "28 março 2023" ou "28 de março de 2023"
    m = re.search(r"(\d{1,2})\s+(?:de\s+)?(\w+)\s+(?:de\s+)?(\d{4})", t)
    if m:
        day, month_word, year = m.groups()
        month = PT_MONTHS.get(month_word, "")
        if month:
            return f"{year}{month}{int(day):02d}"

    # "March 28, 2023"
    m = re.search(r"(\w+)\s+(\d{1,2}),?\s+(\d{4})", t)
    if m:
        month_word, day, year = m.groups()
        month = PT_MONTHS.get(month_word, "")
        if month:
            return f"{year}{month}{int(day):02d}"

    # "março 2023" (sem dia)
    m = re.search(r"(\w+)\s+(\d{4})", t)
    if m:
        month_word, year = m.groups()
        month = PT_MONTHS.get(month_word, "")
        if month:
            return f"{year}{month}01"

    # "2023-03-28" ou "2023/03/28"
    m = re.match(r"(\d{4})[-/](\d{2})[-/](\d{2})", t)
    if m:
        return "".join(m.groups())

    return ""


def is_captcha_page(soup: BeautifulSoup) -> bool:
    """
    Verifica se a Amazon retornou uma página de CAPTCHA / verificação de robô.
    Quando isso ocorre, o scraping não pode prosseguir sem intervenção manual.
    """
    if soup.title and "robot check" in soup.title.string.lower():
        return True
    if soup.find("form", action=re.compile(r"validateCaptcha", re.I)):
        return True
    if soup.find(id="captchacharacters"):
        return True
    return False


def fetch_page(
    url: str,
    session: requests.Session,
    retries: int = MAX_RETRIES,
) -> Optional[BeautifulSoup]:
    """
    Realiza uma requisição GET e retorna o BeautifulSoup da resposta.

    Implementa retentativas com backoff exponencial em caso de falha de rede.
    Retorna None se todas as tentativas falharem ou se a Amazon retornar CAPTCHA.
    """
    for attempt in range(1, retries + 1):
        try:
            resp = session.get(url, timeout=15)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")
            if is_captcha_page(soup):
                logger.error(
                    "Amazon retornou página de CAPTCHA para: %s\n"
                    "  Sugestão: adicione cookies de uma sessão autenticada ou utilize "
                    "um navegador headless (playwright).",
                    url,
                )
                return None
            return soup
        except requests.HTTPError as exc:
            logger.warning(
                "HTTP %d (tentativa %d/%d): %s",
                exc.response.status_code, attempt, retries, url,
            )
        except requests.RequestException as exc:
            logger.warning(
                "Erro de rede (tentativa %d/%d): %s – %s", attempt, retries, url, exc
            )
        if attempt < retries:
            time.sleep(2 ** attempt)  # backoff exponencial: 2s, 4s

    logger.error("Falha definitiva ao obter: %s", url)
    return None


def fetch_page_pw(
    url: str,
    browser,
) -> Optional[BeautifulSoup]:
    """
    Busca uma página usando um contexto fresco do Playwright (sem cookies anteriores).

    Cria e descarta um contexto incógnito por chamada para evitar que a Amazon
    acumule fingerprint da sessão e bloqueie com CAPTCHA persistente.
    Retorna None se CAPTCHA persistir ou o Playwright falhar.
    """
    # Pausa breve antes de criar novo contexto para não sobrecarregar a rede
    time.sleep(0.5)

    for attempt in range(1, 3):  # Até 2 tentativas por fallback
        ctx = browser.new_context(
            user_agent=SCRAPER_HEADERS["User-Agent"],
            locale="pt-BR",
            extra_http_headers={"Accept-Language": "pt-BR,pt;q=0.9"},
        )
        try:
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_selector(
                    "#productTitle, #detailBullets_feature_div", timeout=10000
                )
            except Exception:
                pass  # Prossegue mesmo sem o seletor; o HTML pode ser suficiente
            page.wait_for_timeout(1000)
            soup = BeautifulSoup(page.content(), "lxml")
            if is_captcha_page(soup):
                logger.warning(
                    "CAPTCHA no Playwright (tentativa %d/2): %s", attempt, url
                )
                ctx.close()
                time.sleep(5.0 * attempt)  # Espera maior antes de retentar
                continue
            return soup
        except Exception as exc:
            err = str(exc)
            logger.warning("Playwright falhou ao obter %s (tentativa %d/2): %s", url, attempt, err)
            ctx.close()
            if "ERR_ABORTED" in err or "ERR_CONNECTION" in err:
                time.sleep(3.0 * attempt)
                continue
            return None
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    logger.warning("CAPTCHA persistente mesmo com Playwright: %s", url)
    return None


# ---------------------------------------------------------------------------
# Scraping — lista de bestsellers
# ---------------------------------------------------------------------------


def _parse_items_from_soup(soup: BeautifulSoup, entries: list[dict], max_books: int) -> None:
    """
    Extrai entradas de livros de um BeautifulSoup e acrescenta em *entries*.
    Modifica *entries* in-place.
    """
    items = [
        el for el in soup.find_all(attrs={"data-asin": True})
        if el.select_one(".zg-bdg-text")
    ]
    if not items:
        items = (
            soup.select("li.zg-item-immersion")
            or soup.select("div.zg-item-immersion")
            or soup.select("[class*='zg-item']")
        )

    for item in items:
        if len(entries) >= max_books:
            break

        rank_el = item.select_one(".zg-bdg-text, span.zg-bdg-text")
        if rank_el:
            try:
                position = int(re.sub(r"\D", "", rank_el.get_text()))
            except ValueError:
                position = len(entries) + 1
        else:
            position = len(entries) + 1

        link_el = item.select_one("a.a-link-normal[href]")
        if not link_el:
            continue
        href = str(link_el["href"])
        if href.startswith("/"):
            href = "https://www.amazon.com.br" + href
        book_url = re.sub(r"(/ref=[^?]*).*$", "", href)
        book_url = re.sub(r"\?.*$", "", book_url)

        title_el = (
            item.select_one("._cDEzb_p13n-sc-css-line-clamp-1_1Fn1y")
            or item.select_one(".p13n-sc-truncate-desktop-type2")
            or item.select_one(".p13n-sc-truncate")
        )
        title = title_el.get_text(strip=True) if title_el else ""

        entries.append({"position": position, "url": book_url, "title": title})


def get_bestseller_entries(
    session: requests.Session,
    max_books: int = DEFAULT_MAX_BOOKS,
    pw_page=None,
) -> list[dict]:
    """
    Coleta URLs e posições dos livros na lista de mais vendidos da Amazon.

    Usa Playwright (Chromium headless) para renderizar o JavaScript da página,
    garantindo que todos os 100 itens sejam carregados.
    Itera pelas páginas da lista (?pg=N) até atingir *max_books* entradas.

    Args:
        session:   Sessão HTTP (mantida para compatibilidade de assinatura).
        max_books: Número máximo de livros a coletar.
        pw_page:   Objeto Page do Playwright já aberto. Se None, abre browser próprio.

    Returns:
        Lista de dicts com as chaves 'position', 'url' e 'title' (parcial).
    """
    entries: list[dict] = []

    def _run(page) -> None:
        pg_num = 1
        while len(entries) < max_books:
            url = f"{BESTSELLERS_URL}?pg={pg_num}"
            logger.info("Coletando lista de bestsellers – página %d: %s", pg_num, url)

            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                # Aguarda os cards de produto ficarem visíveis
                page.wait_for_selector("[data-asin]", timeout=15000)
                # Scroll até o fim para forçar lazy-load de todos os itens
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(1500)
            except Exception as exc:
                logger.error("Playwright falhou na página %d: %s", pg_num, exc)
                break

            soup = BeautifulSoup(page.content(), "lxml")
            before = len(entries)
            _parse_items_from_soup(soup, entries, max_books)
            logger.info("  %d livros coletados até agora.", len(entries))

            if len(entries) == before:
                logger.warning("Nenhum item novo na página %d. Fim da lista.", pg_num)
                break

            if pg_num >= 5:
                break
            pg_num += 1
            time.sleep(1.0)

    if pw_page is not None:
        _run(pw_page)
    else:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=SCRAPER_HEADERS["User-Agent"],
                locale="pt-BR",
                extra_http_headers={"Accept-Language": "pt-BR,pt;q=0.9"},
            )
            page = context.new_page()
            _run(page)
            context.close()
            browser.close()

    return entries[:max_books]


# ---------------------------------------------------------------------------
# Scraping — detalhes do livro
# ---------------------------------------------------------------------------


def _get_prices(soup: BeautifulSoup) -> tuple[float, float, float]:
    """
    Extrai preços de Capa Comum (Paperback), Capa Dura (Hardcover) e Kindle.

    Tenta ler do seletor de formato (#tmmSwatches) e faz fallback ao preço
    principal exibido na página.

    Returns:
        Tupla (paperback_price, hardcover_price, kindle_price).
    """
    paperback = hardcover = kindle = 0.0

    # Componente de seleção de formato (twister)
    swatches = soup.select("#tmmSwatches .swatchElement")
    for swatch in swatches:
        label = swatch.get_text(" ", strip=True).lower()
        price_el = swatch.select_one(".a-color-price, .a-size-base.a-color-price")
        val = parse_price(price_el.get_text() if price_el else "")

        if "kindle" in label:
            kindle = val
        elif any(k in label for k in ("capa dura", "hardcover", "hard cover")):
            hardcover = val
        elif any(k in label for k in ("capa comum", "paperback", "brochura", "espiral")):
            paperback = val

    # Fallback: preço principal exibido na página
    if paperback == 0.0 and hardcover == 0.0 and kindle == 0.0:
        main_price_text = (
            safe_get(soup, ".a-price .a-offscreen")
            or safe_get(soup, "#price")
            or safe_get(soup, "#kindle-price")
        )
        paperback = parse_price(main_price_text)

    return paperback, hardcover, kindle


def _get_detail_bullets(soup: BeautifulSoup) -> dict[str, str]:
    """
    Extrai os bullets de detalhes do produto (editora, data, idioma, ISBN-13).

    Suporta tanto o layout moderno (#detailBullets_feature_div) quanto
    o layout legado (tabela de detalhes do produto).

    Returns:
        Dicionário com as chaves 'publisher', 'publish_date', 'language', 'isbn_13'.
    """
    details: dict[str, str] = {
        "publisher": "",
        "publish_date": "",
        "language": "",
        "isbn_13": "",
    }

    # Layout moderno: lista de bullets
    bullet_items = soup.select("#detailBullets_feature_div li span.a-list-item")
    if not bullet_items:
        # Fallback: layout legado com tabela
        bullet_items = soup.select(
            "#productDetailsTable li, #detailBulletsWrapper_feature_div li"
        )

    for item in bullet_items:
        spans = item.find_all("span", recursive=False)
        if len(spans) >= 2:
            key_part = spans[0].get_text(strip=True)
            val_part = " ".join(s.get_text(strip=True) for s in spans[1:])
        else:
            full_text = item.get_text(" ", strip=True)
            if ":" not in full_text:
                continue
            key_part, _, val_part = full_text.partition(":")

        key_lower = key_part.lower().strip(" ‏‎:")
        val_clean = val_part.strip(" ‏‎:")

        if any(k in key_lower for k in ("editora", "publisher", "publicadora")):
            # A data pode vir entre parênteses junto com a editora: "Alta Books (28 março 2023)"
            date_match = re.search(r"\(([^)]+)\)", val_clean)
            if date_match:
                details["publish_date"] = details["publish_date"] or parse_date(
                    date_match.group(1)
                )
                details["publisher"] = re.sub(r"\s*\([^)]*\)", "", val_clean).strip()
            else:
                details["publisher"] = val_clean

        elif any(k in key_lower for k in ("data de publicação", "publication date", "publicado em")):
            details["publish_date"] = details["publish_date"] or parse_date(val_clean)

        elif any(k in key_lower for k in ("idioma", "language", "língua")):
            details["language"] = val_clean

        elif "isbn-13" in key_lower:
            isbn_match = re.search(r"[\d\-]{13,17}", val_clean)
            if isbn_match:
                details["isbn_13"] = isbn_match.group(0).strip()

    return details


def scrape_book_details(
    url: str,
    position: int,
    session: requests.Session,
    pw_browser=None,
) -> Optional[dict]:
    """
    Realiza o scraping completo da página de produto de um livro na Amazon.

    Args:
        url:        URL da página do produto.
        position:   Posição no ranking de bestsellers.
        session:    Sessão HTTP compartilhada para scraping.
        pw_browser: Objeto Browser do Playwright para usar como fallback em caso de CAPTCHA.
                    Cria um contexto incógnito fresco por chamada.

    Returns:
        Dicionário com todos os campos exigidos pela API, ou None em caso de falha.
    """
    # Usa Playwright diretamente quando disponível — requests quase sempre recebe
    # CAPTCHA nas páginas de produto da Amazon, tornando o round-trip inútil.
    if pw_browser is not None:
        soup = fetch_page_pw(url, pw_browser)
    else:
        soup = fetch_page(url, session)
    if soup is None:
        return None

    # --- Título ---
    title = safe_get(soup, "#productTitle")

    # --- Autores ---
    author_links = soup.select(
        "#bylineInfo .author .contributorNameID, "
        "#bylineInfo .author a.a-link-normal"
    )
    # Usa set para deduplição e filtra strings vazias
    authors = list({a.get_text(strip=True) for a in author_links if a.get_text(strip=True)})
    if not authors:
        # Fallback: texto completo do byline
        byline_text = safe_get(soup, "#bylineInfo")
        byline_text = re.sub(r"^(de|por)\s+", "", byline_text, flags=re.IGNORECASE)
        authors = [p.strip() for p in re.split(r",\s*", byline_text) if p.strip()]

    # --- Preços ---
    paperback_price, hardcover_price, kindle_price = _get_prices(soup)

    # --- Descrição ---
    desc_el = (
        soup.select_one("#bookDescription_feature_div .a-expander-content")
        or soup.select_one("#bookDescription_feature_div")
        or soup.select_one("#productDescription p")
        or soup.select_one("#productDescription")
    )
    description = desc_el.get_text(strip=True) if desc_el else ""

    # --- Bullets de detalhes (editora, data, idioma, ISBN) ---
    details = _get_detail_bullets(soup)

    # --- Avaliação ---
    rating = 0.0
    rating_el = soup.select_one(
        "#acrPopover span.a-icon-alt, [data-hook='rating-out-of-text']"
    )
    if rating_el:
        m = re.search(r"([\d,]+)", rating_el.get_text())
        if m:
            rating = float(m.group(1).replace(",", "."))

    # --- Quantidade de avaliações ---
    number_of_ratings = 0
    ratings_el = soup.select_one(
        "#acrCustomerReviewText, [data-hook='total-review-count']"
    )
    if ratings_el:
        raw = re.sub(r"[^\d]", "", ratings_el.get_text())
        number_of_ratings = int(raw) if raw else 0

    return {
        "title": title,
        "authors": authors,
        "paperback_price": paperback_price,
        "hardcover_price": hardcover_price,
        "kindle_price": kindle_price,
        "description": description,
        "publisher": details["publisher"],
        "publish_date": details["publish_date"],
        "language": details["language"] or "pt-br",
        "best_seller_book_position": position,
        "rating": rating,
        "number_of_ratings": number_of_ratings,
        "source_url": url,
        "isbn_13": details["isbn_13"],
    }


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def post_to_api(
    book: dict,
    api_session: requests.Session,
    retries: int = MAX_RETRIES,
) -> bool:
    """
    Envia os dados de um livro para a API de ingestão da JUIT.

    Implementa retentativas com backoff exponencial, exceto para erros
    4xx (que indicam problema no payload e não seriam resolvidos com retry).

    Args:
        book:        Dicionário com os campos do livro.
        api_session: Sessão HTTP para chamadas à API.
        retries:     Número máximo de tentativas.

    Returns:
        True se o envio foi bem-sucedido, False caso contrário.
    """
    for attempt in range(1, retries + 1):
        try:
            resp = api_session.post(API_URL, json=book, timeout=15)
            resp.raise_for_status()
            return True
        except requests.HTTPError as exc:
            status = exc.response.status_code
            body = exc.response.text[:300]
            logger.warning(
                "API HTTP %d (tentativa %d/%d) para '%s': %s",
                status, attempt, retries, book.get("title", ""), body,
            )
            # Não retentar erros de cliente (4xx), exceto 429 (rate limit)
            if status != 429 and 400 <= status < 500:
                break
        except requests.RequestException as exc:
            logger.warning(
                "Erro de conexão com a API (tentativa %d/%d): %s", attempt, retries, exc
            )
        if attempt < retries:
            time.sleep(2 ** attempt)

    logger.error("Falha ao enviar '%s' para a API.", book.get("title", ""))
    return False


# ---------------------------------------------------------------------------
# CLI e main
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Coleta os 100 livros mais vendidos da Amazon.com.br "
            "e envia para a API de ingestão da JUIT."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exemplos:\n"
            "  python collect_books.py\n"
            "  python collect_books.py --max-books 10 --dry-run\n"
            "  python collect_books.py --delay 3.0\n"
        ),
    )
    parser.add_argument(
        "--max-books",
        type=int,
        default=DEFAULT_MAX_BOOKS,
        help=f"Quantidade de livros a coletar (padrão: {DEFAULT_MAX_BOOKS}).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY,
        help=f"Delay em segundos entre requisições ao Amazon (padrão: {DEFAULT_DELAY}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Coleta e exibe os dados no terminal, mas NÃO envia para a API.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    scraper_session = create_scraper_session()
    api_session = create_api_session()

    logger.info("Iniciando coleta de até %d livros da Amazon.com.br...", args.max_books)
    if args.dry_run:
        logger.info("[DRY-RUN] Os dados serão coletados mas NÃO enviados à API.")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        # Contexto dedicado apenas para navegar a lista de bestsellers
        list_context = browser.new_context(
            user_agent=SCRAPER_HEADERS["User-Agent"],
            locale="pt-BR",
            extra_http_headers={"Accept-Language": "pt-BR,pt;q=0.9"},
        )
        pw_page = list_context.new_page()

        # Passo 1: coletar a lista de bestsellers (URLs + posições)
        entries = get_bestseller_entries(
            scraper_session, max_books=args.max_books, pw_page=pw_page
        )
        list_context.close()  # Libera o contexto da lista após coletar URLs

        if not entries:
            logger.error("Nenhuma entrada coletada da lista de bestsellers. Encerrando.")
            browser.close()
            sys.exit(1)
        logger.info("Lista coletada: %d livros.", len(entries))

        # Passo 2: scrape de detalhes + POST para cada livro
        success_count = 0
        failure_count = 0

        for i, entry in enumerate(entries, start=1):
            logger.info(
                "[%d/%d] Processando posição #%d: %s",
                i,
                len(entries),
                entry["position"],
                entry.get("title") or entry["url"],
            )

            book = scrape_book_details(
                entry["url"], entry["position"], scraper_session, pw_browser=browser
            )

            if book is None:
                logger.error("  Falha no scraping. Pulando.")
                failure_count += 1

            elif args.dry_run:
                logger.info(
                    "  [DRY-RUN]\n%s",
                    json.dumps(book, ensure_ascii=False, indent=2),
                )
                success_count += 1

            else:
                ok = post_to_api(book, api_session)
                if ok:
                    logger.info(
                        "  Enviado: '%s' | pos. #%d | %.1f★ | R$ %.2f",
                        book["title"],
                        book["best_seller_book_position"],
                        book["rating"],
                        book["paperback_price"],
                    )
                    success_count += 1
                else:
                    failure_count += 1

            # Aguarda entre requisições para não sobrecarregar o servidor
            if i < len(entries):
                time.sleep(args.delay)

        browser.close()

    logger.info(
        "Concluído! %d enviados com sucesso, %d falhas (total: %d).",
        success_count,
        failure_count,
        len(entries),
    )


if __name__ == "__main__":
    main()
