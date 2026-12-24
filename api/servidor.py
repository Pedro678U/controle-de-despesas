"""
Painel de faturas: servidor (API).

Funciona de dois jeitos, conforme as variáveis de ambiente definidas:

  Local (seu computador)
      Lê a planilha, guarda rótulos e recorrências em metadados.json e também serve a
      página (pasta ../pages). Basta: python servidor.py  ->  http://localhost:5050

  Produção (Render)
      Exige API_TOKEN, aceita chamadas só da página publicada (ORIGEM_PERMITIDA) e guarda
      rótulos e recorrências no Cloudflare R2, porque o disco do Render é apagado a cada
      reinício. Comando de início: gunicorn servidor:app --bind 0.0.0.0:$PORT --workers 1 --threads 4
"""
import hmac
import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

import movimentacoes as mov  # conta corrente (lógica pura, sem rede)

BASE = Path(__file__).resolve().parent
PAGINA = BASE.parent / "pages"  # só existe no uso local; no Render a página fica no Cloudflare Pages

# ───────────────────────── Configuração (variáveis de ambiente) ─────────────────────────
# Planilha
ARQUIVO_CREDENCIAIS = os.getenv("GOOGLE_CREDENTIALS", str(BASE / "credenciais.json"))
PLANILHA_ID = os.getenv("PLANILHA_ID", "1QhHfyymsidtu1Ote1KRVlNFEhG4vrhDe9PUd-tnGSTI")  # trecho da URL entre /d/ e /edit
ABA = os.getenv("ABA", "BD")
PLANILHA_LOCAL = os.getenv("PLANILHA_LOCAL", "")  # para testar sem o Google: caminho de um .xlsx
CACHE_SEGUNDOS = 30

# Segurança
API_TOKEN = os.getenv("API_TOKEN", "").strip()  # se vazio, a API fica aberta (só use assim no seu computador)
ORIGENS = [o.strip().rstrip("/") for o in os.getenv("ORIGEM_PERMITIDA", "").split(",") if o.strip()]

# Metadados (rótulos e recorrências): R2 se as quatro variáveis abaixo existirem; senão, arquivo local
R2_ENDPOINT = os.getenv("R2_ENDPOINT", "").strip()  # https://<id-da-conta>.r2.cloudflarestorage.com
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID", "").strip()
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
R2_BUCKET = os.getenv("R2_BUCKET", "").strip()
R2_OBJETO = os.getenv("R2_OBJETO", "metadados.json")
USA_R2 = all([R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET])

# Importação de faturas em PDF (usa faturas_para_sheets.py, que fica nesta mesma pasta)
IMPORTAR_FATURAS = os.getenv("IMPORTAR_FATURAS", "1") != "0"   # "0" desliga o recurso
try:
    IMPORTAR_MAX_MB = float(os.getenv("IMPORTAR_MAX_MB") or "15")  # tamanho máximo de cada PDF
except ValueError:  # vazio ou inválido (ex.: "15MB"): usa o padrão em vez de impedir o servidor de iniciar
    IMPORTAR_MAX_MB = 15.0


def _ler_senhas_pdf():
    """Senhas de PDF tentadas sozinhas. Duas fontes opcionais, que se somam:
      • variável de ambiente PDF_SENHAS;
      • Secret File do Render chamado PDF_SENHAS (fica em /etc/secrets/PDF_SENHAS; outro caminho em PDF_SENHAS_ARQUIVO).
    Em ambas, uma senha por linha ou separadas por ";". Espaços e quebras de linha nas pontas são ignorados."""
    textos = [os.getenv("PDF_SENHAS", "")]
    try:
        textos.append(Path(os.getenv("PDF_SENHAS_ARQUIVO") or "/etc/secrets/PDF_SENHAS").read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError):
        pass  # sem o arquivo: usa só a variável
    senhas = []
    for texto in textos:
        for parte in re.split(r"[;\r\n]+", texto):
            parte = parte.strip()
            if parte and parte not in senhas:
                senhas.append(parte)
    return senhas


SENHAS_PDF = _ler_senhas_pdf()
if SENHAS_PDF:
    print(f"{len(SENHAS_PDF)} senha(s) de PDF carregada(s) para tentativa automática.")  # só a quantidade, nunca as senhas

PORTA = int(os.getenv("PORTA", "5050"))  # só no modo local; no Render quem define é o gunicorn
ARQUIVO_META = BASE / "metadados.json"
# ────────────────────────────────────────────────────────────────────────────────────────

# Trava de segurança: no Render, nunca subir sem token e sem armazenamento persistente.
if os.getenv("RENDER") == "true":
    if not API_TOKEN:
        raise RuntimeError("Defina a variável API_TOKEN no Render: sem ela qualquer pessoa leria seus gastos.")
    if not USA_R2:
        raise RuntimeError("Defina R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY e R2_BUCKET: o disco do Render é apagado a cada reinício.")
    if not ORIGENS:
        raise RuntimeError("Defina ORIGEM_PERMITIDA com o endereço da página no Cloudflare Pages (ex.: https://painel.pages.dev).")

app = Flask(
    __name__,
    static_folder=str(PAGINA) if PAGINA.is_dir() else None,
    static_url_path="",
)
LIMITE_JSON = 64 * 1024  # as requisições comuns da página são minúsculas
LIMITE_UPLOAD = int(IMPORTAR_MAX_MB * 1024 * 1024) + 256 * 1024  # 1 PDF + campos do formulário
app.config["MAX_CONTENT_LENGTH"] = LIMITE_UPLOAD  # teto geral; as rotas comuns são limitadas abaixo

if ORIGENS:
    from flask_cors import CORS

    CORS(
        app,
        resources={r"/api/*": {"origins": ORIGENS}},
        allow_headers=["Authorization", "Content-Type"],
        methods=["GET", "POST", "OPTIONS"],
        max_age=7200,
    )

_trava_cache = threading.Lock()
_trava_meta = threading.Lock()
_cache = {"quando": 0.0, "linhas": None}


# ───────────────────────── Autenticação ─────────────────────────
@app.before_request
def exigir_token():
    if not API_TOKEN or request.method == "OPTIONS" or not request.path.startswith("/api/"):
        return None
    cabecalho = request.headers.get("Authorization", "")
    enviado = cabecalho[7:] if cabecalho.startswith("Bearer ") else ""
    if not hmac.compare_digest(enviado.encode("utf-8"), API_TOKEN.encode("utf-8")):
        return jsonify(erro="nao_autorizado", detalhe="Token ausente ou incorreto."), 401
    return None


@app.before_request
def limitar_corpo():
    """Só a rota de upload de PDF pode receber corpo grande; as demais seguem com o limite pequeno."""
    if request.path.startswith("/api/") and request.path != "/api/faturas/previa":
        if (request.content_length or 0) > LIMITE_JSON:
            return jsonify(erro="requisicao_grande", detalhe="Requisição grande demais."), 413
    return None


@app.errorhandler(413)
def corpo_grande(_e):
    return jsonify(erro="arquivo_grande", detalhe=f"Arquivo acima de {IMPORTAR_MAX_MB:g} MB."), 413


# ───────────────────────── Leitura da planilha ─────────────────────────
def _ler_google():
    import gspread

    cliente = gspread.service_account(filename=ARQUIVO_CREDENCIAIS)
    aba = cliente.open_by_key(PLANILHA_ID).worksheet(ABA)
    # UNFORMATTED_VALUE devolve números como números (sem "R$" nem vírgula decimal).
    try:
        from gspread.utils import ValueRenderOption

        modo = ValueRenderOption.unformatted
    except ImportError:  # versões antigas do gspread aceitam o texto direto
        modo = "UNFORMATTED_VALUE"
    return aba.get_all_values(value_render_option=modo)


def _ler_xlsx(caminho):
    import openpyxl

    ws = openpyxl.load_workbook(caminho, data_only=True).worksheets[0]
    return [["" if c is None else c for c in linha] for linha in ws.iter_rows(values_only=True)]


def _sem_acento(texto):
    import unicodedata

    t = unicodedata.normalize("NFD", str(texto))
    return "".join(c for c in t if unicodedata.category(c) != "Mn").lower().strip()


def _periodo(v):
    """Aceita '11/2026', '2026-11', '01/11/2026', datas do Sheets (número serial) e datetime."""
    if isinstance(v, (datetime, date)):
        return f"{v.year:04d}-{v.month:02d}"
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        d = date(1899, 12, 30) + timedelta(days=int(v))
        return f"{d.year:04d}-{d.month:02d}"
    s = str(v).strip()
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{4})", s)
    if m:
        return f"{int(m[2]):04d}-{int(m[1]):02d}"
    m = re.fullmatch(r"(\d{4})[/.\-](\d{1,2})(?:[/.\-]\d{1,2})?", s)
    if m:
        return f"{int(m[1]):04d}-{int(m[2]):02d}"
    m = re.fullmatch(r"\d{1,2}[/.\-](\d{1,2})[/.\-](\d{4})", s)
    if m:
        return f"{int(m[2]):04d}-{int(m[1]):02d}"
    return None


def _numero(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    s = re.sub(r"[^\d,.\-]", "", str(v))
    if not s:
        return None
    if "," in s:  # formato brasileiro: 1.234,56
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _inteiro(v):
    n = _numero(v)
    return None if n is None else int(round(n))


def _interpretar(tabela):
    if not tabela:
        return []
    cab = [_sem_acento(c) for c in tabela[0]]

    def col(nome, padrao):
        return cab.index(nome) if nome in cab else padrao

    i_per = col("periodo", 0)
    i_ins = col("instituicao", 1)
    i_nom = col("lancamentos", 2)
    i_res = col("restantes", 3)
    i_val = col("valor", 4)

    linhas = []
    for bruta in tabela[1:]:
        bruta = list(bruta) + [""] * 5

        periodo = _periodo(bruta[i_per])
        nome = str(bruta[i_nom]).strip()
        valor = _numero(bruta[i_val])
        if not periodo or not nome or valor is None:
            continue
        linhas.append(
            {
                "periodo": periodo,
                "instituicao": str(bruta[i_ins]).strip(),
                "nome": nome,
                "restantes": _inteiro(bruta[i_res]),  # None = não parcelado
                "valor": round(valor, 2),
            }
        )
    return linhas


def carregar_linhas(forcar=False):
    with _trava_cache:
        if not forcar and _cache["linhas"] is not None and time.time() - _cache["quando"] < CACHE_SEGUNDOS:
            return _cache["linhas"]
        tabela = _ler_xlsx(PLANILHA_LOCAL) if PLANILHA_LOCAL else _ler_google()
        _cache["linhas"] = _interpretar(tabela)
        _cache["quando"] = time.time()
        return _cache["linhas"]


# ───────────────────────── Rótulos e recorrências ─────────────────────────
_s3 = None


def _r2():
    global _s3
    if _s3 is None:
        import boto3
        from botocore.config import Config

        _s3 = boto3.client(
            "s3",
            endpoint_url=R2_ENDPOINT,
            aws_access_key_id=R2_ACCESS_KEY_ID,
            aws_secret_access_key=R2_SECRET_ACCESS_KEY,
            region_name="auto",
            config=Config(retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=5, read_timeout=10),
        )
    return _s3


def _ler_meta():
    dados = {}
    if USA_R2:
        from botocore.exceptions import ClientError

        try:
            corpo = _r2().get_object(Bucket=R2_BUCKET, Key=R2_OBJETO)["Body"].read()
            dados = json.loads(corpo.decode("utf-8"))  # JSON corrompido gera erro de propósito: não sobrescrever às cegas
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") not in ("NoSuchKey", "404", "NotFound"):
                raise  # arquivo ainda não existe = primeira execução: começa vazio
    else:
        try:
            dados = json.loads(ARQUIVO_META.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            dados = {}
    extras = {k: v for k, v in dados.items() if k not in ("rotulos", "recorrentes")}  # faturas, saldos, neutras...
    return {
        **extras,
        "rotulos": dict(dados.get("rotulos", {})),
        "recorrentes": list(dados.get("recorrentes", [])),
    }


def _salvar_meta(meta):
    texto = json.dumps(meta, ensure_ascii=False, indent=2)
    if USA_R2:
        _r2().put_object(
            Bucket=R2_BUCKET,
            Key=R2_OBJETO,
            Body=texto.encode("utf-8"),
            ContentType="application/json; charset=utf-8",
        )
    else:
        tmp = ARQUIVO_META.with_suffix(".tmp")
        tmp.write_text(texto, encoding="utf-8")
        tmp.replace(ARQUIVO_META)


def _chave_valida(chave):
    return isinstance(chave, str) and 0 < len(chave.strip()) <= 200


def _falha_meta(e):
    return jsonify(erro="metadados", detalhe=f"Não foi possível acessar os rótulos: {type(e).__name__}."), 502


# ───────────────────────── Rotas ─────────────────────────
@app.get("/saude")
def saude():
    return "ok"  # health check do Render; não expõe nenhum dado


@app.get("/")
def inicio():
    if PAGINA.is_dir():
        return send_from_directory(PAGINA, "index.html")
    return "API do painel de faturas.", 200


@app.get("/api/dados")
def api_dados():
    try:
        linhas = carregar_linhas(forcar=request.args.get("forcar") == "1")
    except FileNotFoundError:
        return jsonify(erro="arquivo_credenciais", detalhe="Arquivo de credenciais não encontrado no servidor."), 500
    except Exception as e:  # erros do Google costumam ser autoexplicativos
        return jsonify(erro="leitura", detalhe=f"{type(e).__name__}: {e}"), 502
    try:
        meta = _ler_meta()
    except Exception as e:
        return _falha_meta(e)
    return jsonify(
        linhas=linhas,
        rotulos=meta["rotulos"],
        recorrentes=meta["recorrentes"],
        faturas=list((meta.get("faturas") or {}).values()),  # pagamento identificado na conta (aba Conta)
        conta_desde=meta.get("conta_desde"),
        atualizado_em=datetime.now().isoformat(timespec="seconds"),
        importacao=_info_importacao(),
    )


@app.post("/api/rotulo")
def api_rotulo():
    corpo = request.get_json(silent=True) or {}
    chave, rotulo = corpo.get("chave"), (corpo.get("rotulo") or "").strip()
    if not _chave_valida(chave) or len(rotulo) > 40:
        return jsonify(erro="requisição inválida"), 400
    try:
        with _trava_meta:
            meta = _ler_meta()
            if rotulo:
                meta["rotulos"][chave] = rotulo
            else:
                meta["rotulos"].pop(chave, None)
            _salvar_meta(meta)
    except Exception as e:
        return _falha_meta(e)
    return jsonify(meta)


@app.post("/api/recorrente")
def api_recorrente():
    corpo = request.get_json(silent=True) or {}
    chave, ligado = corpo.get("chave"), bool(corpo.get("recorrente"))
    if not _chave_valida(chave):
        return jsonify(erro="requisição inválida"), 400
    try:
        with _trava_meta:
            meta = _ler_meta()
            atuais = set(meta["recorrentes"])
            (atuais.add if ligado else atuais.discard)(chave)
            meta["recorrentes"] = sorted(atuais)
            _salvar_meta(meta)
    except Exception as e:
        return _falha_meta(e)
    return jsonify(meta)


# ───────────────────────── Importação de faturas (PDF → planilha) ─────────────────────────
# Duas etapas, sem estado no servidor:
#   POST /api/faturas/previa  (multipart: 1 PDF)  → lê e devolve os lançamentos para conferência; não grava.
#   POST /api/faturas/gravar  (JSON)              → grava na planilha o que o usuário confirmou.
_motor = None
_motor_falhou = False
_vaga_leitura = threading.BoundedSemaphore(1)  # ler PDF usa CPU e memória: uma leitura por vez
_trava_gravacao = threading.Lock()


def _faturas():
    """Carrega faturas_para_sheets só quando preciso; sem as bibliotecas de PDF o painel segue normal."""
    global _motor, _motor_falhou
    if _motor is None and not _motor_falhou:
        try:
            import faturas_para_sheets as motor

            _motor = motor
        except ImportError:
            _motor_falhou = True
    return _motor


def _info_importacao():
    if not IMPORTAR_FATURAS or _faturas() is None:
        return {"ativo": False}
    return {"ativo": True, "ocr": shutil.which("tesseract") is not None, "max_mb": IMPORTAR_MAX_MB,
            "senhas_automaticas": len(SENHAS_PDF), "openfinance": _info_openfinance()}


def _motor_ou_erro():
    if not IMPORTAR_FATURAS or _faturas() is None:
        return None, (
            jsonify(
                erro="importacao_indisponivel",
                detalhe="Importação indisponível neste servidor (instale pdfplumber, pypdfium2, pytesseract e pillow).",
            ),
            501,
        )
    return _motor, None


def _salvar_pdf(arquivo, destino):
    """Grava o upload em disco respeitando o limite. Devolve None se deu certo, ou 'grande' / 'nao_pdf'."""
    limite = int(IMPORTAR_MAX_MB * 1024 * 1024)
    tamanho, cabeca = 0, b""
    with open(destino, "wb") as f:
        while bloco := arquivo.stream.read(1024 * 1024):
            tamanho += len(bloco)
            if tamanho > limite:
                return "grande"
            if len(cabeca) < 1024:
                cabeca += bloco[: 1024 - len(cabeca)]
            f.write(bloco)
    return None if b"%PDF-" in cabeca else "nao_pdf"


def _lanc_json(motor, l, tipo="lancamento"):
    restantes = motor.parcelas_restantes(l)
    return {
        "nome": l.nome,
        "centavos": l.centavos,
        "tipo": tipo,  # "lancamento" ou "encargo"
        "parcela_atual": l.parcela[0] if l.parcela else None,
        "parcela_total": l.parcela[1] if l.parcela else None,
        "parcelas_restantes": None if restantes == "" else restantes,
    }


def _simples(l):
    return {"nome": l.nome, "centavos": l.centavos}


def _analisar_pdf(motor, caminho, senhas, banco, digitou=False):
    try:
        from pytesseract import TesseractNotFoundError
    except ImportError:  # pragma: no cover
        TesseractNotFoundError = ()

    try:
        senha = next((s for s in ["", *senhas] if motor.pdf_abre_com(caminho, s)), None)
    except Exception:
        return {"status": "erro", "mensagem": "O arquivo não é um PDF válido ou está corrompido."}
    if senha is None:
        return {
            # "incorreta" só quando a pessoa digitou uma senha; as automáticas que falham não contam
            "status": "senha_incorreta" if digitou else "senha_necessaria",
            "mensagem": "Senha incorreta." if digitou else "PDF protegido por senha.",
        }
    try:
        a = motor.analisar_fatura(caminho, senha, banco=banco)
    except motor.BancoNaoIdentificado:
        return {"status": "banco_nao_identificado", "bancos": list(motor.BANCOS),
                "mensagem": "Não encontrei o nome do banco; informe qual é."}
    except TesseractNotFoundError:
        return {"status": "ocr_indisponivel",
                "mensagem": "Este PDF é uma imagem (sem texto) e o servidor não tem OCR. "
                            "Baixe a fatura em PDF direto do app do banco."}
    except Exception:
        app.logger.exception("falha ao ler um PDF de fatura")  # o detalhe fica só no log do servidor
        return {"status": "erro", "mensagem": "Não consegui ler este PDF."}

    res, liq = a.res, a.liq
    if not res.lancamentos and not res.extras:
        return {"status": "sem_lancamentos", "banco": a.banco, "leitura": a.modo,
                "mensagem": "Nenhum lançamento encontrado neste PDF."}
    extras = {id(e) for e in res.extras}
    return {
        "status": "ok",
        "banco": a.banco,
        "leitura": a.modo,  # "texto" ou "ocr"
        "lancamentos": [_lanc_json(motor, l, "encargo" if id(l) in extras else "lancamento") for l in a.finais],
        "total_a_gravar_centavos": sum(l.centavos for l in a.finais),
        "conferencia": {
            "soma_lida_centavos": liq.soma_bruta,
            "total_fatura_centavos": res.total_informado,
            "bate": a.bate,  # None = não consegui ler o total da fatura
            "total_a_pagar_centavos": res.total_fatura,  # informativo (Nubank)
        },
        "abatidos": {
            "pares": [{"negativo": _simples(n), "positivo": _simples(p)} for n, p in liq.pares],
            "grupos": [{"negativo": _simples(n), "positivos": [_simples(p) for p in g]} for n, g in liq.grupos],
            "negativos_sem_par": [_simples(n) for n in liq.negativos_sem_par],
            "pagamentos": [_simples(p) for p in liq.pagamentos],
        },
    }


@app.post("/api/faturas/previa")
def api_faturas_previa():
    motor, erro = _motor_ou_erro()
    if erro:
        return erro
    arquivo = request.files.get("arquivo")
    if arquivo is None:
        return jsonify(erro="requisicao_invalida", detalhe="Envie o PDF no campo 'arquivo'."), 400
    banco = (request.form.get("banco") or "").strip() or None
    if banco is not None and banco not in motor.BANCOS:
        return jsonify(erro="requisicao_invalida", detalhe=f"Banco inválido. Use: {', '.join(motor.BANCOS)}."), 400
    senhas = list(dict.fromkeys(s for s in [request.form.get("senha", ""), *SENHAS_PDF] if s))
    if any(len(s) > 128 for s in senhas):
        return jsonify(erro="requisicao_invalida", detalhe="Senha inválida."), 400

    if not _vaga_leitura.acquire(timeout=30):
        return jsonify(erro="ocupado", detalhe="O servidor está lendo outra fatura. Tente de novo em instantes."), 503
    try:
        with tempfile.TemporaryDirectory(prefix="fatura_") as pasta:  # apagada ao sair
            caminho = os.path.join(pasta, "fatura.pdf")  # nunca usa o nome enviado como caminho
            problema = _salvar_pdf(arquivo, caminho)
            if problema == "grande":
                return jsonify(erro="arquivo_grande", detalhe=f"Arquivo acima de {IMPORTAR_MAX_MB:g} MB."), 413
            if problema == "nao_pdf":
                return jsonify(erro="nao_pdf", detalhe="Este arquivo não é um PDF."), 415
            resultado = _analisar_pdf(motor, caminho, senhas, banco, digitou=bool(request.form.get("senha")))
    finally:
        _vaga_leitura.release()
    return jsonify(resultado)


def _anexar_linhas(linhas):
    """Acrescenta as linhas ao fim da aba. Texto fica como texto e número como número (RAW)."""
    if PLANILHA_LOCAL:  # teste sem o Google: grava no .xlsx
        import openpyxl

        wb = openpyxl.load_workbook(PLANILHA_LOCAL)
        for linha in linhas:
            wb.worksheets[0].append(linha)
        wb.save(PLANILHA_LOCAL)
    else:
        import gspread

        cliente = gspread.service_account(filename=ARQUIVO_CREDENCIAIS)
        cliente.open_by_key(PLANILHA_ID).worksheet(ABA).append_rows(linhas, value_input_option="RAW", table_range="A1")
    with _trava_cache:
        _cache["linhas"] = None  # o painel relê a planilha na próxima chamada


def _linhas_validas(bruto):
    """Valida o que a página mandou gravar. Devolve (linhas, None) ou (None, mensagem)."""
    if not isinstance(bruto, list) or not 1 <= len(bruto) <= 300:
        return None, "Informe de 1 a 300 lançamentos."
    saida = []
    for item in bruto:
        if not isinstance(item, dict):
            return None, "Lançamento inválido."
        nome = re.sub(r"[\x00-\x1f]", " ", str(item.get("nome", ""))).strip()
        centavos, restantes = item.get("centavos"), item.get("parcelas_restantes")
        if not 0 < len(nome) <= 120:
            return None, "Nome de lançamento inválido."
        if isinstance(centavos, bool) or not isinstance(centavos, int) or not 0 < centavos <= 100_000_000:
            return None, f"Valor inválido em '{nome}'."
        if restantes is not None and (isinstance(restantes, bool) or not isinstance(restantes, int) or not 0 <= restantes <= 999):
            return None, f"Parcelas restantes inválidas em '{nome}'."
        saida.append((nome, restantes, centavos))
    return saida, None


@app.post("/api/faturas/gravar")
def api_faturas_gravar():
    motor, erro = _motor_ou_erro()
    if erro:
        return erro
    corpo = request.get_json(silent=True) or {}
    periodo, banco = _periodo(corpo.get("periodo", "")), corpo.get("banco")
    if not periodo or banco not in motor.BANCOS:
        return jsonify(erro="requisicao_invalida", detalhe="Período ou banco inválido."), 400
    itens, problema = _linhas_validas(corpo.get("linhas"))
    if problema:
        return jsonify(erro="requisicao_invalida", detalhe=problema), 400

    if corpo.get("forcar") is not True:
        try:  # evita duplicar por reenvio: já há lançamentos deste banco neste período?
            existentes = sum(
                1 for l in carregar_linhas(forcar=True)
                if l["periodo"] == periodo and _sem_acento(l["instituicao"]) == _sem_acento(banco)
            )
        except Exception as e:
            return jsonify(erro="leitura", detalhe=f"{type(e).__name__}: {e}"), 502
        if existentes:
            return jsonify(
                erro="ja_gravado",
                linhas_existentes=existentes,
                detalhe=f"Já há {existentes} lançamento(s) de {banco} neste período.",
            ), 409

    ano, mes = periodo.split("-")
    texto_periodo = f"{mes}/{ano}"  # o mesmo formato que a planilha já usa (11/2026)
    linhas = [[texto_periodo, banco, nome, "" if restantes is None else restantes, round(centavos / 100, 2)]
              for nome, restantes, centavos in itens]
    try:
        with _trava_gravacao:
            _anexar_linhas(linhas)
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        dica = " Compartilhe a planilha com o e-mail da conta de serviço como Editor." if status in (403, 404) else ""
        return jsonify(erro="gravacao", detalhe=f"Não foi possível gravar na planilha ({type(e).__name__}).{dica}"), 502
    return jsonify(gravadas=len(linhas), total_centavos=sum(c for _, _, c in itens))


# ───────────────────────── Open Finance (via Pluggy / MeuPluggy) ─────────────────────────
# Alternativa ao PDF: busca a fatura do cartão direto do banco. O resultado tem o MESMO formato da leitura
# de PDF, então a conferência e a gravação (/api/faturas/gravar) são as mesmas. Nada aqui grava na planilha.
_of_mod = None
_of_falhou = False
_pluggy = None
_cache_of = {"chave": None, "quando": 0.0, "dados": None}
_trava_of = threading.Lock()
CACHE_OF_SEGUNDOS = 60  # evita repetir as mesmas consultas (a Pluggy e os bancos têm limites de uso)


def _of():
    """Carrega openfinance.py só quando preciso (precisa da biblioteca 'requests')."""
    global _of_mod, _of_falhou
    if _of_mod is None and not _of_falhou:
        try:
            import openfinance

            _of_mod = openfinance
        except ImportError:
            _of_falhou = True
    return _of_mod


def _diagnostico_of():
    """None se o Open Finance está pronto; senão, o motivo (para a tela e para /api/openfinance/status)."""
    if not IMPORTAR_FATURAS:
        return "a importação está desligada (IMPORTAR_FATURAS=0)"
    if _faturas() is None:
        return "faltam as bibliotecas de PDF (pdfplumber, pypdfium2, pytesseract, pillow)"
    if _of() is None:
        return "o arquivo openfinance.py não foi encontrado na pasta api/"
    return _of().diagnostico()


def _pluggy_em_configuracao():
    """True se a pessoa já começou a configurar (alguma variável ou Secret File PLUGGY_* existe)."""
    return any(os.getenv(n, "").strip() or Path(f"/etc/secrets/{n}").is_file()
               for n in ("PLUGGY_CLIENT_ID", "PLUGGY_CLIENT_SECRET", "PLUGGY_ITEM_IDS"))


def _info_openfinance():
    motivo = _diagnostico_of()
    return {"ativo": motivo is None, "motivo": motivo, "configurando": _pluggy_em_configuracao()}


def _of_ativo():
    return _diagnostico_of() is None


def _of_ou_erro():
    """(openfinance, motor, cliente, None) ou (None, None, None, resposta_de_erro)."""
    global _pluggy
    if not _of_ativo():
        return None, None, None, (
            jsonify(
                erro="openfinance_indisponivel",
                detalhe="Open Finance não configurado neste servidor (PLUGGY_CLIENT_ID, PLUGGY_CLIENT_SECRET e PLUGGY_ITEM_IDS).",
            ),
            501,
        )
    if _pluggy is None:
        _pluggy = _of().Pluggy()
    return _of(), _faturas(), _pluggy, None


def _erro_pluggy(e):
    return jsonify(erro="openfinance", codigo=e.codigo, detalhe=e.mensagem), (429 if e.codigo == "limite" else 502)


@app.get("/api/openfinance/status")
def api_of_status():
    motivo = _diagnostico_of()
    if motivo:
        return jsonify(ativo=False, motivo=motivo)
    of = _of()
    return jsonify(ativo=True, itens=[{"nome": nome, "final": item_id[-6:]} for nome, item_id in of.itens_configurados()])


@app.get("/api/openfinance/contas")
def api_of_contas():
    """Contas e cartões de cada banco conectado (saldos e limites), só para consulta."""
    of, motor, pluggy, erro = _of_ou_erro()
    if erro:
        return erro
    saida = []
    try:
        for rotulo, item_id in of.itens_configurados():
            item = pluggy.item(item_id)
            saida.append({
                "nome": rotulo,
                "banco": of.banco_do_rotulo(motor, rotulo),
                "situacao": item.get("status"),
                "autorizacao_expira_em": item.get("consentExpiresAt"),
                "contas": [
                    {"id": c.get("id"), "tipo": c.get("type"), "subtipo": c.get("subtype"), "nome": c.get("name"),
                     "saldo": c.get("balance"), "moeda": c.get("currencyCode"), "dados_de_credito": c.get("creditData")}
                    for c in pluggy.contas(item_id)
                ],
            })
    except of.PluggyErro as e:
        return _erro_pluggy(e)
    return jsonify(itens=saida)


def _resultado_fatura(of, motor, banco, conta, fatura, transacoes):
    venc = of.data_iso(fatura["dueDate"])
    base = {"banco": banco, "titulo": f"{banco} · fatura com vencimento {venc:%d/%m/%Y} · Open Finance",
            "cartao": conta.get("name"), "leitura": "open_finance"}
    lancs, pagamentos = of.converter_fatura(motor, transacoes, fatura)
    if not lancs:
        tem_vinculo = any((t.get("creditCardMetadata") or {}).get("billId") for t in transacoes)
        return {**base, "status": "sem_lancamentos", "mensagem": (
            "Nenhum lançamento encontrado para esta fatura." if tem_vinculo
            else "As transações deste banco não trazem o vínculo com a fatura; use o PDF.")
            + " " + of.resumo(transacoes, fatura)}
    liq = motor.liquidar(lancs)
    total = of.centavos(fatura["totalAmount"])
    return {
        **base,
        "status": "ok",
        "fatura": {"vencimento": venc.isoformat(), "total_centavos": total},
        "lancamentos": [_lanc_json(motor, l) for l in liq.finais],
        "total_a_gravar_centavos": sum(l.centavos for l in liq.finais),
        "conferencia": {
            "soma_lida_centavos": liq.soma_bruta,
            "total_fatura_centavos": total,
            "bate": liq.soma_bruta == total,  # soma dos lançamentos (sem pagamentos) = total da fatura?
            "total_a_pagar_centavos": None,
        },
        "abatidos": {
            "pares": [{"negativo": _simples(n), "positivo": _simples(p)} for n, p in liq.pares],
            "grupos": [{"negativo": _simples(n), "positivos": [_simples(p) for p in g]} for n, g in liq.grupos],
            "negativos_sem_par": [_simples(n) for n in liq.negativos_sem_par],
            "pagamentos": [_simples(p) for p in [*liq.pagamentos, *pagamentos]],
        },
    }


def _item_com_problema(item, banco, titulo):
    """Resposta de erro se a conexão do banco no MeuPluggy não está utilizável (autorização vencida, login); senão None."""
    codigo = (item.get("error") or {}).get("code")
    if codigo == "USER_AUTHORIZATION_EXPIRED":
        return {"status": "consentimento_expirado", "banco": banco, "titulo": titulo,
                "mensagem": "A autorização do MeuPluggy venceu (dura 1 ano). Renove no Dashboard da Pluggy: Demo → Connect Account → MeuPluggy."}
    if item.get("status") == "LOGIN_ERROR":
        return {"status": "erro", "banco": banco, "titulo": titulo,
                "mensagem": f"A conexão deste banco no MeuPluggy está com erro ({codigo or 'sem código'}). Reconecte-o em meu.pluggy.ai."}
    return None


def _of_item(of, motor, pluggy, rotulo, item_id, periodo):
    banco = of.banco_do_rotulo(motor, rotulo)
    if banco is None:
        return [{"status": "erro", "titulo": f"{rotulo or 'Item'} · Open Finance",
                 "mensagem": "Dê o nome do banco ao item em PLUGGY_ITEM_IDS (ex.: itau=<itemId>)."}]
    titulo = f"{banco} · Open Finance"
    item = pluggy.item(item_id)
    problema = _item_com_problema(item, banco, titulo)
    if problema:
        return [problema]
    cartoes = [c for c in pluggy.contas(item_id) if c.get("type") == "CREDIT" and c.get("subtype") in (None, "CREDIT_CARD")]
    if not cartoes:
        return [{"status": "sem_fatura", "banco": banco, "titulo": titulo, "mensagem": "Nenhum cartão de crédito neste item."}]
    saida = []
    for conta in cartoes:
        faturas = pluggy.faturas(conta["id"])
        fatura = of.fatura_do_periodo(faturas, periodo)
        if fatura is None:
            ano, mes = of.mes_do_vencimento(periodo)
            vencs = sorted({of.data_iso(f["dueDate"]) for f in faturas if f.get("dueDate")}, reverse=True)[:4]
            saida.append({"status": "sem_fatura", "banco": banco, "titulo": titulo, "cartao": conta.get("name"),
                          "mensagem": f"Nenhuma fatura vence em {mes:02d}/{ano}."
                                      + (" Vencimentos disponíveis: " + ", ".join(f"{d:%d/%m/%Y}" for d in vencs) + "." if vencs else "")})
            continue
        de, ate = of.janela(fatura)
        saida.append(_resultado_fatura(of, motor, banco, conta, fatura, pluggy.transacoes(conta["id"], de, ate)))
    return saida


@app.get("/api/openfinance/faturas")
def api_of_faturas():
    """Pré-visualização das faturas do período (vencimento no mês seguinte), uma por cartão. Não grava."""
    of, motor, pluggy, erro = _of_ou_erro()
    if erro:
        return erro
    periodo = _periodo(request.args.get("periodo", ""))
    if not periodo:
        return jsonify(erro="requisicao_invalida", detalhe="Informe o período (ex.: 2026-11)."), 400
    with _trava_of:
        if _cache_of["chave"] == periodo and time.time() - _cache_of["quando"] < CACHE_OF_SEGUNDOS:
            return jsonify(resultados=_cache_of["dados"])
        try:
            resultados = []
            for rotulo, item_id in of.itens_configurados():
                resultados += _of_item(of, motor, pluggy, rotulo, item_id, periodo)
        except of.PluggyErro as e:
            return _erro_pluggy(e)
        _cache_of.update(chave=periodo, quando=time.time(), dados=resultados)
    return jsonify(resultados=resultados)


# ───────────────────────── Conta corrente (Open Finance → aba "Conta") ─────────────────────────
# Movimentações da conta bancária. A página lê a aba "Conta" da planilha (/api/conta/dados). A sincronização
# (/api/conta/sincronizar, sempre a pedido) busca na Pluggy, acrescenta à aba só o que ainda não está lá (pelo ID)
# e, em seguida, liga cada fatura de cartão à saída de mesmo valor na conta (conciliação), guardando o resultado
# nos metadados (R2). Nada disso mexe na aba "BD" das faturas.
ABA_CONTA = os.getenv("ABA_CONTA", "Conta")


def _inteiro_env(nome, padrao):
    try:
        return int(os.getenv(nome) or padrao)
    except ValueError:  # vazio ou inválido: usa o padrão em vez de impedir o servidor de iniciar
        return padrao


CONTA_DIAS_INICIAIS = _inteiro_env("CONTA_DIAS_INICIAIS", 90)   # primeira sincronização (aba vazia)
CONCILIA_DEPOIS = _inteiro_env("CONCILIA_DIAS_DEPOIS", 20)      # pagamento até N dias depois do vencimento
CONCILIA_ANTES = _inteiro_env("CONCILIA_DIAS_ANTES", 10)        # e até N dias antes (quem paga adiantado)
SOBREPOSICAO_DIAS = 7   # a sincronização incremental volta alguns dias: pega o que o banco lançou com atraso


def _ler_nomes():
    """Nomes do dono das contas, para reconhecer transferências entre as próprias contas (podem ser vários, p.ex. com e sem
    abreviações). Duas fontes que se somam: variável de ambiente CONTA_MEUS_NOMES e Secret File do Render com o mesmo nome
    (/etc/secrets/CONTA_MEUS_NOMES). Um nome por linha ou separados por ";"."""
    textos = [os.getenv("CONTA_MEUS_NOMES", "")]
    try:
        textos.append(Path(os.getenv("CONTA_MEUS_NOMES_ARQUIVO") or "/etc/secrets/CONTA_MEUS_NOMES").read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError):
        pass
    nomes = []
    for texto in textos:
        for parte in re.split(r"[;\r\n]+", texto):
            parte = parte.strip()
            if parte and parte not in nomes:
                nomes.append(parte)
    return nomes


MEUS_NOMES = _ler_nomes()
_cache_conta = {"quando": 0.0, "linhas": None}
_trava_cache_conta = threading.Lock()
_trava_sync = threading.Lock()


def _sem_formatar():
    try:
        from gspread.utils import ValueRenderOption

        return ValueRenderOption.unformatted
    except ImportError:  # versões antigas do gspread aceitam o texto direto
        return "UNFORMATTED_VALUE"


def _tabela_conta():
    """Linhas da aba "Conta". Vazio se a aba ainda não existe (ela é criada na primeira sincronização)."""
    if PLANILHA_LOCAL:
        import openpyxl

        wb = openpyxl.load_workbook(PLANILHA_LOCAL, data_only=True)
        if ABA_CONTA not in wb.sheetnames:
            return []
        return [["" if c is None else c for c in linha] for linha in wb[ABA_CONTA].iter_rows(values_only=True)]
    import gspread
    from gspread.exceptions import WorksheetNotFound

    try:
        aba = gspread.service_account(filename=ARQUIVO_CREDENCIAIS).open_by_key(PLANILHA_ID).worksheet(ABA_CONTA)
    except WorksheetNotFound:
        return []
    return aba.get_all_values(value_render_option=_sem_formatar())


def carregar_conta(forcar=False):
    with _trava_cache_conta:
        if not forcar and _cache_conta["linhas"] is not None and time.time() - _cache_conta["quando"] < CACHE_SEGUNDOS:
            return _cache_conta["linhas"]
        _cache_conta["linhas"] = mov.interpretar(_tabela_conta())
        _cache_conta["quando"] = time.time()
        return _cache_conta["linhas"]


def _anexar_conta(linhas):
    """Acrescenta as linhas ao fim da aba "Conta" (criada, com cabeçalho, se não existir). RAW: texto fica texto."""
    if PLANILHA_LOCAL:  # teste sem o Google: grava no .xlsx
        import openpyxl

        wb = openpyxl.load_workbook(PLANILHA_LOCAL)
        nova = ABA_CONTA not in wb.sheetnames
        ws = wb.create_sheet(ABA_CONTA) if nova else wb[ABA_CONTA]
        if nova:
            ws.append(mov.COLUNAS)
        for linha in linhas:
            ws.append(linha)
            for celula in ws[ws.max_row]:
                if isinstance(celula.value, str) and celula.value.startswith("="):
                    celula.data_type = "s"  # descrição que começa com "=" fica como texto, nunca como fórmula
        wb.save(PLANILHA_LOCAL)
    else:
        import gspread
        from gspread.exceptions import WorksheetNotFound

        planilha = gspread.service_account(filename=ARQUIVO_CREDENCIAIS).open_by_key(PLANILHA_ID)
        try:
            aba = planilha.worksheet(ABA_CONTA)
        except WorksheetNotFound:
            aba = planilha.add_worksheet(title=ABA_CONTA, rows=1000, cols=len(mov.COLUNAS))
            aba.append_row(mov.COLUNAS, value_input_option="RAW")
        aba.append_rows(linhas, value_input_option="RAW", table_range="A1")
    with _trava_cache_conta:
        _cache_conta["linhas"] = None  # o painel relê a aba na próxima chamada


def _json_movimento(m):
    return {"id": m["id"], "data": m["data"], "banco": m["banco"], "conta": m["conta"], "nome": m["nome"],
            "valor": m["centavos"] / 100, "forma": m["forma"]}


@app.get("/api/conta/dados")
def api_conta_dados():
    try:
        movimentos = carregar_conta(forcar=request.args.get("forcar") == "1")
    except FileNotFoundError:
        return jsonify(erro="arquivo_credenciais", detalhe="Arquivo de credenciais não encontrado no servidor."), 500
    except Exception as e:
        return jsonify(erro="leitura", detalhe=f"{type(e).__name__}: {e}"), 502
    try:
        meta = _ler_meta()
    except Exception as e:
        return _falha_meta(e)
    auto = mov.neutras_automaticas(movimentos, MEUS_NOMES)   # transferências entre as próprias contas
    return jsonify(
        movimentos=[{**_json_movimento(m), "auto_neutra": auto.get(m["id"])} for m in movimentos],
        motivos_neutra=mov.MOTIVOS_NEUTRA,
        nomes_configurados=bool(MEUS_NOMES),
        rotulos=meta["rotulos"],
        neutras=meta.get("neutras") or [],
        contadas=meta.get("contadas") or [],
        saldos=list((meta.get("saldos") or {}).values()),
        faturas=list((meta.get("faturas") or {}).values()),
        conta_desde=meta.get("conta_desde"),
        atualizado_em=datetime.now().isoformat(timespec="seconds"),
        openfinance=_info_openfinance(),
    )


@app.post("/api/conta/neutra")
def api_conta_neutra():
    """Neutra = não entra nos totais. Transferências entre contas suas já nascem neutras (automático); aqui a pessoa
    corrige: `neutra: true` força neutra, `neutra: false` força a contar (mesmo que o automático a tenha neutralizado)."""
    corpo = request.get_json(silent=True) or {}
    chave, ligado = corpo.get("id"), bool(corpo.get("neutra"))
    if not _chave_valida(chave):
        return jsonify(erro="requisição inválida"), 400
    try:
        with _trava_meta:
            meta = _ler_meta()
            neutras, contadas = set(meta.get("neutras") or []), set(meta.get("contadas") or [])
            if ligado:
                neutras.add(chave); contadas.discard(chave)
            else:
                neutras.discard(chave); contadas.add(chave)
            meta["neutras"], meta["contadas"] = sorted(neutras), sorted(contadas)
            _salvar_meta(meta)
    except Exception as e:
        return _falha_meta(e)
    return jsonify(neutras=meta["neutras"], contadas=meta["contadas"])


def _consultar_bancos(of, pluggy, de, ate):
    """Pergunta à Pluggy, banco a banco: movimentações das contas, saldos e faturas dos cartões.
    Devolve (movimentações, saldos por conta, faturas por id, relatório por banco)."""
    lidos, saldos, faturas, relatorio = [], {}, {}, []
    agora = datetime.now().isoformat(timespec="seconds")
    for rotulo, item_id in of.itens_configurados():
        banco = of.banco_do_rotulo(_faturas(), rotulo)
        titulo = f"{banco or rotulo or 'Item'} · Open Finance"
        if banco is None:
            relatorio.append({"status": "erro", "banco": None, "titulo": titulo,
                              "mensagem": "Dê o nome do banco ao item em PLUGGY_ITEM_IDS (ex.: itau=<itemId>)."})
            continue
        try:
            item = pluggy.item(item_id)
            problema = _item_com_problema(item, banco, titulo)
            if problema:
                relatorio.append(problema)
                continue
            contas = pluggy.contas(item_id)
            bancarias = [c for c in contas if c.get("type") == "BANK"]
            cartoes = [c for c in contas if c.get("type") == "CREDIT" and c.get("subtype") in (None, "CREDIT_CARD")]
            lidas = 0
            for c in bancarias:
                nome = c.get("name") or "Conta"
                if c.get("balance") is not None:
                    saldos[str(c["id"])] = {"banco": banco, "conta": nome, "saldo_centavos": mov.centavos(c["balance"]), "em": agora}
                for t in pluggy.transacoes(c["id"], de, ate):
                    m = mov.movimento(t, banco, nome)
                    if m:
                        lidos.append(m)
                        lidas += 1
            for c in cartoes:
                for f in pluggy.faturas(c["id"]):
                    if not f.get("id") or f.get("totalAmount") is None:
                        continue
                    try:
                        venc, total = of.data_iso(f["dueDate"]), of.centavos(f["totalAmount"])
                    except (KeyError, ValueError, TypeError, ArithmeticError):
                        continue
                    faturas[str(f["id"])] = {"id": str(f["id"]), "banco": banco, "periodo": mov.periodo_da_fatura(venc),
                                             "vencimento": venc.isoformat(), "total_centavos": total}
            relatorio.append({"status": "ok" if bancarias else "sem_conta", "banco": banco, "titulo": titulo,
                              "contas": len(bancarias), "lidas": lidas,
                              "mensagem": None if bancarias else "Nenhuma conta bancária neste item."})
        except of.PluggyErro as e:
            relatorio.append({"status": "erro", "banco": banco, "titulo": titulo, "mensagem": e.mensagem})
            if e.codigo in ("limite", "auth", "config"):  # as próximas consultas também falhariam
                break
    return lidos, saldos, faturas, relatorio


def _atualizar_conciliacao(todos, saldos, vistas):
    """Guarda saldos e faturas nos metadados e liga as faturas ainda sem pagamento às saídas de mesmo valor.
    Devolve quantas faturas foram ligadas agora."""
    with _trava_meta:
        meta = _ler_meta()
        guardadas = meta.get("faturas") or {}
        for fid, f in vistas.items():
            guardadas[fid] = {**f, "pago": (guardadas.get(fid) or {}).get("pago")}  # o pagamento já achado não se perde
        corte = (date.today() - timedelta(days=800)).isoformat()
        guardadas = {k: v for k, v in guardadas.items() if v.get("vencimento", "") >= corte}  # não deixa crescer sem fim
        usados = {f["pago"]["mov_id"] for f in guardadas.values() if f.get("pago")}
        contadas = set(meta.get("contadas") or [])
        # neutras (à mão ou automáticas) nunca pagam fatura: um Pix entre contas suas, de valor igual ao da fatura, é só o
        # dinheiro sendo levado para a conta de onde a fatura será paga
        neutras = set(meta.get("neutras") or []) | {i for i in mov.neutras_automaticas(todos, MEUS_NOMES) if i not in contadas}
        desde = min((m["data"] for m in todos), default=None)
        achados = mov.conciliar([f for f in guardadas.values() if not f.get("pago")], todos, usados | neutras,
                                CONCILIA_ANTES, CONCILIA_DEPOIS)
        for fid, m in achados.items():
            guardadas[fid]["pago"] = {"mov_id": m["id"], "data": m["data"], "centavos": -m["centavos"],
                                      "banco": m["banco"], "conta": m["conta"]}
        for f in guardadas.values():  # a aba cobre a janela desta fatura? Se não, "sem pagamento" não quer dizer nada
            ini = (date.fromisoformat(f["vencimento"]) - timedelta(days=CONCILIA_ANTES)).isoformat()
            f["cobertura"] = desde is not None and ini >= desde
        meta["faturas"] = guardadas
        meta["saldos"] = {**(meta.get("saldos") or {}), **saldos}
        meta["conta_desde"] = desde
        _salvar_meta(meta)
    return len(achados)


@app.post("/api/conta/sincronizar")
def api_conta_sincronizar():
    """Busca as movimentações na Pluggy, grava na aba "Conta" só as novas e concilia as faturas dos cartões.
    Corpo opcional: {"dias": N} (1 a 365). Sem ele: desde a última sincronização (ou 90 dias, se a aba está vazia)."""
    of, motor, pluggy, erro = _of_ou_erro()
    if erro:
        return erro
    corpo = request.get_json(silent=True) or {}
    dias = corpo.get("dias")
    if dias is not None and (isinstance(dias, bool) or not isinstance(dias, int) or not 1 <= dias <= 365):
        return jsonify(erro="requisicao_invalida", detalhe="Informe de 1 a 365 dias."), 400
    if not _trava_sync.acquire(blocking=False):
        return jsonify(erro="ocupado", detalhe="Já há uma sincronização em andamento."), 409
    try:
        try:
            existentes = carregar_conta(forcar=True)
        except Exception as e:
            return jsonify(erro="leitura", detalhe=f"{type(e).__name__}: {e}"), 502
        hoje = date.today()
        if dias:
            de = hoje - timedelta(days=dias)
        elif existentes:
            de = date.fromisoformat(max(m["data"] for m in existentes)) - timedelta(days=SOBREPOSICAO_DIAS)
        else:
            de = hoje - timedelta(days=CONTA_DIAS_INICIAIS)

        lidos, saldos, vistas, relatorio = _consultar_bancos(of, pluggy, de, hoje)
        if not any(r["status"] in ("ok", "sem_conta") for r in relatorio):  # nenhum banco respondeu
            motivo = relatorio[0]["mensagem"] if relatorio else "Nenhum banco configurado em PLUGGY_ITEM_IDS."
            return jsonify(erro="openfinance", detalhe=motivo, resultados=relatorio), 502

        ids = {m["id"] for m in existentes}
        novas = []
        for m in sorted(lidos, key=lambda x: (x["data"], x["id"])):
            if m["id"] not in ids:
                ids.add(m["id"])
                novas.append(m)
        if novas:
            try:
                with _trava_gravacao:
                    _anexar_conta([mov.linha(m) for m in novas])
            except Exception as e:
                status = getattr(getattr(e, "response", None), "status_code", None)
                dica = " Compartilhe a planilha com o e-mail da conta de serviço como Editor." if status in (403, 404) else ""
                return jsonify(erro="gravacao", detalhe=f"Não foi possível gravar na planilha ({type(e).__name__}).{dica}"), 502

        conciliadas, aviso = 0, None
        try:
            conciliadas = _atualizar_conciliacao(existentes + novas, saldos, vistas)
        except Exception as e:
            app.logger.exception("falha ao conciliar faturas")
            aviso = f"As movimentações foram gravadas, mas não consegui conciliar as faturas ({type(e).__name__})."
        por_banco = Counter(m["banco"] for m in novas)
        for r in relatorio:
            r["novas"] = por_banco.get(r.get("banco"), 0)
        return jsonify(novas=len(novas), lidas=len(lidos), conciliadas=conciliadas, resultados=relatorio, aviso=aviso,
                       de=de.isoformat(), ate=hoje.isoformat())
    finally:
        _trava_sync.release()


if __name__ == "__main__":
    if not API_TOKEN:
        print("Aviso: API_TOKEN não definido. Tudo bem no seu computador; no Render ele é obrigatório.")
    print(f"Painel em http://localhost:{PORTA}")
    app.run(host="127.0.0.1", port=PORTA, debug=False)
