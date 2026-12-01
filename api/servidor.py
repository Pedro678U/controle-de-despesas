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
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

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
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # as requisições da página são minúsculas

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
    return {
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
        atualizado_em=datetime.now().isoformat(timespec="seconds"),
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


if __name__ == "__main__":
    if not API_TOKEN:
        print("Aviso: API_TOKEN não definido. Tudo bem no seu computador; no Render ele é obrigatório.")
    print(f"Painel em http://localhost:{PORTA}")
    app.run(host="127.0.0.1", port=PORTA, debug=False)
