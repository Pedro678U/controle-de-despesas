"""
Open Finance via Pluggy (uso pessoal, conector MeuPluggy): lê contas, faturas e transações de cartão.

Este módulo só fala com a Pluggy e converte os dados; quem decide o que mostrar e gravar é o servidor.
Nada aqui grava na planilha.

Configuração (variável de ambiente OU Secret File do Render com o mesmo nome, em /etc/secrets/<NOME>):
  PLUGGY_CLIENT_ID       Client ID da sua aplicação no Dashboard da Pluggy
  PLUGGY_CLIENT_SECRET   Client Secret (a Pluggy só o mostra uma vez ao gerar)
  PLUGGY_ITEM_IDS        itens do MeuPluggy, um por banco, no formato  nome=itemId  separados por ";" ou
                         por linha. Ex.:  itau=1111-...;bradesco=2222-...;nubank=3333-...
                         O nome (itau, bradesco, nubank) diz de qual banco é cada item.
  PLUGGY_BASE_URL        (opcional) outro endereço da API, p.ex. para testes
(CLIENT_ID / CLIENT_SECRET também são aceitos como nomes alternativos.)
"""
import os
import re
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

try:
    import requests
except ImportError:  # sem a biblioteca o módulo ainda carrega; o servidor explica o que falta
    requests = None

TIMEOUT = 25            # segundos por chamada
VALIDADE_CHAVE = 100 * 60   # a chave da API vale ~2 h; renovamos antes (e de novo se vier 401/403)
JANELA_DIAS = 400       # quantos dias antes do vencimento procurar as transações de uma fatura
MAX_PAGINAS = 40        # trava de segurança (500 transações por página)


def _base():
    return os.getenv("PLUGGY_BASE_URL", "https://api.pluggy.ai").rstrip("/")


def _sem_aspas(txt):
    """Tira aspas simples/duplas que a pessoa colou em volta do valor ('"abc"' → 'abc')."""
    txt = txt.strip()
    return txt[1:-1].strip() if len(txt) >= 2 and txt[0] == txt[-1] and txt[0] in "\"'" else txt


def _config(nome):
    """Variável de ambiente ou Secret File do Render com o mesmo nome. Vazio se não houver."""
    valor = _sem_aspas(os.getenv(nome, ""))
    if valor:
        return valor
    try:
        return _sem_aspas(Path(f"/etc/secrets/{nome}").read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError):
        return ""


def _sem_acento(txt):
    t = unicodedata.normalize("NFD", str(txt))
    return "".join(c for c in t if unicodedata.category(c) != "Mn").lower().strip()


class PluggyErro(Exception):
    """Falha ao falar com a Pluggy. `mensagem` é segura para mostrar ao usuário (sem segredos)."""

    def __init__(self, codigo, mensagem):
        super().__init__(mensagem)
        self.codigo, self.mensagem = codigo, mensagem


def itens_configurados():
    """Lê PLUGGY_ITEM_IDS. Devolve [(nome_ou_None, item_id)]."""
    saida = []
    for parte in re.split(r"[;\r\n]+", _config("PLUGGY_ITEM_IDS")):
        parte = _sem_aspas(parte)
        if not parte:
            continue
        nome, _, item_id = parte.rpartition("=") if "=" in parte else ("", "", parte)
        item_id, nome = _sem_aspas(item_id), _sem_aspas(nome)
        if re.fullmatch(r"[0-9a-fA-F-]{20,}", item_id):
            saida.append((nome or None, item_id))
    return saida


def credenciais():
    return (_config("PLUGGY_CLIENT_ID") or _config("CLIENT_ID"),
            _config("PLUGGY_CLIENT_SECRET") or _config("CLIENT_SECRET"))


def diagnostico():
    """None se estiver tudo certo; senão, o que falta (em português, sem revelar nenhum valor)."""
    if requests is None:
        return "falta a biblioteca 'requests' (acrescente requests>=2.31 ao requirements.txt do Render)"
    cid, csec = credenciais()
    if not cid:
        return "falta PLUGGY_CLIENT_ID"
    if not csec:
        return "falta PLUGGY_CLIENT_SECRET"
    if not itens_configurados():
        return "PLUGGY_ITEM_IDS ausente ou fora do formato (use itau=<itemId>;bradesco=<itemId>;nubank=<itemId>)"
    return None


def configurado():
    return diagnostico() is None


class Pluggy:
    def __init__(self):
        self._chave = None
        self._valida_ate = 0.0
        self._trava = threading.Lock()

    # ── autenticação e chamadas ─────────────────────────────────────────────
    def _obter_chave(self):
        with self._trava:
            if self._chave and time.time() < self._valida_ate:
                return self._chave
            cid, csec = credenciais()
            if not (cid and csec):
                raise PluggyErro("config", "Open Finance não configurado (Client ID/Secret da Pluggy).")
            try:
                r = requests.post(f"{_base()}/auth", json={"clientId": cid, "clientSecret": csec}, timeout=TIMEOUT)
            except requests.RequestException:
                raise PluggyErro("indisponivel", "Não consegui falar com a Pluggy.")
            if r.status_code in (401, 403):
                raise PluggyErro("auth", "A Pluggy recusou o Client ID/Secret. Confira as credenciais.")
            if r.status_code >= 400:
                raise PluggyErro("erro", f"A Pluggy recusou a autenticação (HTTP {r.status_code}).")
            self._chave = r.json().get("apiKey")
            self._valida_ate = time.time() + VALIDADE_CHAVE
            return self._chave

    def _invalidar(self):
        with self._trava:
            self._chave, self._valida_ate = None, 0.0

    def _get(self, caminho, params=None):
        """GET autenticado. `caminho` pode já trazer a query string (cursor da paginação)."""
        for tentativa in (1, 2):
            try:
                r = requests.get(f"{_base()}{caminho}", params=params,
                                 headers={"X-API-KEY": self._obter_chave()}, timeout=TIMEOUT)
            except requests.RequestException:
                raise PluggyErro("indisponivel", "Não consegui falar com a Pluggy.")
            if r.status_code in (401, 403) and tentativa == 1:
                self._invalidar()  # a chave pode ter vencido: renova uma vez
                continue
            break
        if r.status_code == 429:
            raise PluggyErro("limite", "Limite de consultas da Pluggy atingido. Tente de novo mais tarde.")
        if r.status_code == 404:
            raise PluggyErro("nao_encontrado", "A Pluggy não encontrou o item (confira o itemId).")
        if r.status_code >= 400:
            raise PluggyErro("erro", f"A Pluggy recusou a consulta (HTTP {r.status_code}).")
        return r.json()

    # ── recursos ────────────────────────────────────────────────────────────
    def item(self, item_id):
        return self._get(f"/items/{item_id}")

    def contas(self, item_id):
        return self._get("/accounts", {"itemId": item_id}).get("results", [])

    def faturas(self, account_id):
        saida, pagina = [], 1
        while pagina <= 10:
            r = self._get("/bills", {"accountId": account_id, "page": pagina, "pageSize": 50})
            saida += r.get("results", [])
            if pagina >= int(r.get("totalPages") or 1):
                break
            pagina += 1
        return saida

    def transacoes(self, account_id, de, ate):
        """Transações da conta entre as datas (v2, paginada por cursor: o `next` já vem pronto)."""
        saida = []
        r = self._get("/v2/transactions", {"accountId": account_id, "dateFrom": de.isoformat(), "dateTo": ate.isoformat()})
        for _ in range(MAX_PAGINAS):
            saida += r.get("results", [])
            proximo = r.get("next")
            if not proximo:
                return saida
            r = self._get(f"/v2/transactions{proximo}")
        raise PluggyErro("erro", "Transações demais numa só consulta (parei por segurança). Use um período menor.")


# ═════════════════════════════════════════════════════════════════════════════
# Seleção da fatura e conversão (funções puras: não falam com a rede)
# ═════════════════════════════════════════════════════════════════════════════
def data_iso(txt):
    """'2026-11-10T00:00:00.000Z' ou '2026-11-10' → date."""
    return datetime.fromisoformat(str(txt).replace("Z", "+00:00")).date()


def banco_do_rotulo(motor, rotulo):
    """'itau' → 'Itaú', 'Bradesco ' → 'Bradesco'. None se o nome não for de um banco conhecido."""
    alvo = _sem_acento(rotulo or "")
    return next((b for b in motor.BANCOS if _sem_acento(b) == alvo), None)


def mes_do_vencimento(periodo_id):
    """O período P (AAAA-MM) corresponde à fatura que vence no mês seguinte (ex.: 2026-10 → vence em nov/2026)."""
    ano, mes = (int(x) for x in periodo_id.split("-"))
    return (ano + 1, 1) if mes == 12 else (ano, mes + 1)


def fatura_do_periodo(faturas, periodo_id):
    """A fatura que vence no mês seguinte ao período. Se houver mais de uma, a de vencimento mais tardio."""
    ano, mes = mes_do_vencimento(periodo_id)
    candidatas = []
    for f in faturas:
        try:
            venc = data_iso(f["dueDate"])
        except (KeyError, ValueError, TypeError):
            continue
        if (venc.year, venc.month) == (ano, mes):
            candidatas.append((venc, f))
    return max(candidatas, key=lambda t: t[0])[1] if candidatas else None


def centavos(valor):
    return int((Decimal(str(valor)) * 100).to_integral_value(ROUND_HALF_UP))


def converter(motor, transacoes, bill_id, previsao=None):
    """Transações de UMA fatura → ([Lancamento], [pagamentos]).
    Entram as que têm o `billId` desta fatura ou, com `previsao` (AAAA-MM), as ainda sem `billId` previstas para ela. O sinal já é o do seu parser: compra positiva, estorno negativo.
    Pagamentos da fatura (operationType) ficam à parte e nunca são gravados."""
    lancs, pagamentos = [], []
    for t in transacoes:
        meta = t.get("creditCardMetadata") or {}
        vinculo = meta.get("billId")
        if previsao:
            da_fatura = vinculo == bill_id or (not vinculo and meta.get("billForecastDate") == previsao)
        else:
            da_fatura = vinculo == bill_id
        if not da_fatura or t.get("amount") is None:
            continue
        descricao = (t.get("description") or t.get("descriptionRaw") or "").strip()
        base, parcela = motor.separa_parcela(descricao)
        n, total = meta.get("installmentNumber"), meta.get("totalInstallments")
        if isinstance(n, int) and isinstance(total, int) and 1 <= n <= total:
            parcela = (n, total)  # o dado estruturado vale mais que o texto
        l = motor.Lancamento(motor.limpar_nome(base) or "Sem descrição", centavos(t["amount"]), parcela)
        (pagamentos if t.get("operationType") == "PAGAMENTO_FATURA" else lancs).append(l)
    return lancs, pagamentos


def converter_fatura(motor, transacoes, fatura):
    """Primeiro pelo `billId`. Antes do vencimento ele costuma não existir: aí usa a previsão da Pluggy.
    A previsão pode ser o mês do fechamento (Bradesco) ou o do vencimento: fica a soma mais próxima do total."""
    lancs, pagamentos = converter(motor, transacoes, fatura.get("id"))
    if lancs:
        return lancs, pagamentos
    venc = data_iso(fatura["dueDate"])
    total = centavos(fatura["totalAmount"])
    fechamento = venc - timedelta(days=10)
    meses = dict.fromkeys(f"{d:%Y-%m}" for d in (fechamento, venc))
    tentativas = [converter(motor, transacoes, fatura.get("id"), mes) for mes in meses]
    com_compras = [t for t in tentativas if t[0]]
    if not com_compras:
        return tentativas[0]
    return min(com_compras, key=lambda t: abs(motor.liquidar(t[0]).soma_bruta - total))


def resumo(transacoes, fatura):
    """Texto curto de diagnóstico: o que a Pluggy entregou (sem descrições nem dados pessoais)."""
    grupos = {}
    for t in transacoes:
        meta = t.get("creditCardMetadata") or {}
        if meta.get("billId") == fatura.get("id"):
            chave = "desta fatura"
        elif meta.get("billId"):
            chave = "de outra fatura"
        else:
            chave = f"sem vínculo, previsão {meta.get('billForecastDate')}"
        n, soma = grupos.get(chave, (0, 0))
        grupos[chave] = (n + 1, soma + centavos(t.get("amount") or 0))
    ultima = max((str(t.get("date"))[:10] for t in transacoes), default="nenhuma")
    partes = [f"{k}: {n} (R$ {v / 100:.2f})" for k, (n, v) in sorted(grupos.items())]
    return f"[diag v1] {len(transacoes)} transações; mais recente {ultima}; " + "; ".join(partes)


def janela(fatura):
    """Intervalo de datas onde procurar as transações da fatura."""
    venc = data_iso(fatura["dueDate"])
    return venc - timedelta(days=JANELA_DIAS), venc + timedelta(days=3)
