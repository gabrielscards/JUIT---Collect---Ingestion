# JUIT — Collect & Ingestion

Solução dos dois desafios técnicos da vaga de **Engenheiro(a) de Dados — Collect & Ingestion**.

```
.
├── challenge_1/               # Desafio 1 — Extração de PDF
│   ├── extract_pdf.py
│   ├── input-juris-pdf/       # PDFs de entrada
│   └── output/                # .txt gerados + CSV de métricas
├── challenge_2/               # Desafio 2 — Coleta web + ingestão
│   └── collect_books.py
├── .env                       # Credenciais (não versionado)
├── .gitignore
├── requirements.txt
└── README.md
```

---

## Pré-requisitos

- Python 3.10+
- [Miniconda](https://docs.conda.io/en/latest/miniconda.html) ou virtualenv

### Criar e ativar o ambiente

```bash
conda create -n juit python=3.11 -y
conda activate juit
pip install -r requirements.txt
playwright install chromium
```

### Configurar variáveis de ambiente

Edite o arquivo `.env` na raiz do repositório:

```dotenv
API_URL=https://api.staging.juit.io/jobs/data-engineer/v1/ingestion/documents
EMAIL=seu-email@exemplo.com
```

> `.env` está no `.gitignore` — nunca versione credenciais.

---

## Desafio 1 — Extração de texto de PDFs

### O que faz

O script `challenge_1/extract_pdf.py` percorre todos os arquivos PDF de um diretório de entrada, extrai o texto de cada página usando **pdfplumber** e salva o conteúdo em um arquivo `.txt` correspondente. Ao final, gera um CSV consolidado com métricas e checksums de cada arquivo processado.

### Raciocínio

- **pdfplumber** foi escolhido por oferecer extração de texto estruturada (preserva ordem das palavras e lida bem com PDFs jurídicos de layout variado) sem precisar de OCR externo.
- O CSV de saída segue o esquema exigido pelo desafio, incluindo checksums MD5 tanto do arquivo de entrada quanto do de saída, garantindo rastreabilidade e integridade dos dados.
- O script é idempotente: reprocessar o mesmo diretório sobrescreve os `.txt` existentes e gera um novo CSV com timestamp no nome.

### Como usar

```bash
conda activate juit
python challenge_1/extract_pdf.py challenge_1/input-juris-pdf --output-dir challenge_1/output
```

| Argumento | Descrição | Padrão |
|---|---|---|
| `input_dir` | Diretório com os PDFs de entrada | _(obrigatório)_ |
| `--output-dir` | Diretório de saída para `.txt` e CSV | `./output` |

### Saída

```
challenge_1/output/
├── pdf_1.txt
├── pdf_2.txt
├── ...
├── pdf_10.txt
└── extract_metrics_20260607_143000.csv
```

### Colunas do CSV de métricas

| Coluna | Descrição |
|---|---|
| `INPUT_FILENAME` | Nome do arquivo PDF lido |
| `FILESIZE` | Tamanho em bytes do PDF |
| `CHARACTER_COUNT` | Total de caracteres extraídos |
| `WORD_COUNT` | Total de palavras extraídas |
| `INPUT_MD5_CHECKSUM` | Checksum MD5 do PDF de entrada |
| `OUTPUT_FILENAME` | Nome do arquivo `.txt` gerado |
| `OUTPUT_MD5_CHECKSUM` | Checksum MD5 do arquivo `.txt` gerado |

---

## Desafio 2 — Coleta de bestsellers Amazon + Ingestão via API

### O que faz

O script `challenge_2/collect_books.py` coleta os **livros mais vendidos** da seção de livros da [Amazon.com.br](https://www.amazon.com.br/gp/bestsellers/books/), extrai os detalhes de cada produto e envia os dados via `POST` para a API de ingestão da JUIT.

### Raciocínio e decisões técnicas

#### Por que Playwright?

A Amazon aplica verificações de CAPTCHA e bloqueios agressivos contra scrapers baseados em `requests` puro (sem renderização JS). Para contornar isso, o script usa **Playwright com Chromium headless**, que simula um navegador real:

- **Navegação na lista de bestsellers**: uma única instância de página com scroll automático para carregar todos os itens via lazy-load.
- **Páginas de produto**: cada livro recebe um **contexto de navegação isolado** (`browser.new_context()`), descartado logo após a coleta. Isso evita o acúmulo de fingerprint que desencadearia novos CAPTCHAs em contextos reutilizados.
- Quando o CAPTCHA persiste mesmo com Playwright (possível quando o IP está temporariamente limitado), o livro é pulado e o erro é registrado. Em execuções plenas, a taxa de sucesso foi de **92/92 livros** (máximo disponível: 2 páginas × 46 itens).

#### Fluxo da coleta

```
1. Abre lista de bestsellers (paginada: pg=1 e pg=2, ~46 itens cada)
2. Extrai ASIN + título + URL de cada item
3. Para cada livro:
   a. Abre página do produto em contexto Playwright isolado
   b. Extrai título, autores, preços, descrição, publisher, ISBN, rating etc.
   c. Faz POST JSON para a API JUIT com header `email`
4. Imprime resumo final: X enviados / Y falhas
```

#### Estrutura de dados enviada à API

```json
{
  "title": "Nome do livro",
  "authors": ["Autor 1", "Autor 2"],
  "paperback_price": 49.90,
  "hardcover_price": 0.0,
  "kindle_price": 0.0,
  "description": "Sinopse...",
  "publisher": "Editora",
  "publish_date": "20240101",
  "language": "Português",
  "best_seller_book_position": 1,
  "rating": 4.7,
  "number_of_ratings": 1234,
  "source_url": "https://www.amazon.com.br/...",
  "isbn_13": "978-0000000000"
}
```

### Como usar

```bash
conda activate juit
python challenge_2/collect_books.py
```

| Argumento | Descrição | Padrão |
|---|---|---|
| `--max-books` | Quantidade máxima de livros a coletar | `100` |
| `--delay` | Delay (segundos) entre requisições ao Amazon | `2.0` |
| `--dry-run` | Coleta os dados mas **não envia** para a API | `False` |

**Exemplos:**

```bash
# Coleta completa (envia para a API)
python challenge_2/collect_books.py --max-books 100

# Testar sem enviar para a API
python challenge_2/collect_books.py --max-books 5 --dry-run

# Coleta com delay maior para IPs mais restritivos
python challenge_2/collect_books.py --delay 4.0
```

### Observação sobre CAPTCHAs

O comportamento de CAPTCHA da Amazon varia conforme o histórico de requisições do IP. Em sessões com muitas requisições consecutivas, os primeiros livros podem ser bloqueados temporariamente. O script implementa:

- **2 retentativas automáticas** por livro com contexto Playwright fresco a cada tentativa
- **Delay configurável** entre livros
- **Logging detalhado** indicando cada CAPTCHA e o resultado final

Se o volume de falhas for alto, aguarde alguns minutos antes de rodar novamente ou aumente o `--delay`.
