"""
Conta corrente: movimentações bancárias do Open Finance e conciliação com as faturas dos cartões.

Só funções puras (nada aqui fala com a rede, com a planilha ou com o R2): quem chama é o servidor.

Aba "Conta" da planilha (uma linha por movimentação, sempre acrescentada ao final):
    A = ID (da Pluggy; evita duplicar ao sincronizar de novo) | B = data (AAAA-MM-DD)
    C = banco | D = conta | E = descrição
    F = valor em reais, COM sinal (entrada positiva, saída negativa) | G = forma (Pix, TED, Boleto...)
"""
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

COLUNAS = ["ID", "Data", "Banco", "Conta", "Descrição", "Valor", "Forma"]
_FORMAS = {"PIX": "Pix", "TED": "TED", "DOC": "DOC", "BOLETO": "Boleto", "TRANSFERENCIA": "Transferência",
           "TRANSFER": "Transferência", "DEBITO": "Débito", "CARTAO": "Cartão", "SAQUE": "Saque"}


def _sem_acento(txt):
    t = unicodedata.normalize("NFD", str(txt))
    return "".join(c for c in t if unicodedata.category(c) != "Mn").lower().strip()


def centavos(valor):
    return int((Decimal(str(valor)) * 100).to_integral_value(ROUND_HALF_UP))


def data_da_celula(v):
    """Aceita 'AAAA-MM-DD' (com ou sem hora), 'DD/MM/AAAA', número serial do Sheets e datetime. None se não entender."""
    try:
        if isinstance(v, datetime):
            return v.date()
        if isinstance(v, date):
            return v
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return date(1899, 12, 30) + timedelta(days=int(v))
        s = str(v).strip()
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
        if m:
            return date(int(m[3]), int(m[2]), int(m[1]))
    except (ValueError, OverflowError):
        pass
    return None


def forma_legivel(operacao):
    if not operacao:
        return ""
    chave = _sem_acento(operacao).upper().replace(" ", "_")
    return _FORMAS.get(chave) or str(operacao).strip().replace("_", " ").capitalize()


def movimento(t, banco, conta):
    """Transação da Pluggy (conta bancária) → movimentação. None se não serve (pendente, sem valor ou sem id).
    O sinal vem do `type` (CREDIT entra, DEBIT sai); se faltar, vale o sinal do próprio valor."""
    if t.get("status") == "PENDING" or t.get("amount") is None or not t.get("id"):
        return None
    try:
        c = centavos(t["amount"])
    except (ArithmeticError, ValueError):
        return None
    tipo = str(t.get("type") or "").upper()
    if tipo == "DEBIT":
        c = -abs(c)
    elif tipo == "CREDIT":
        c = abs(c)
    d = data_da_celula(t.get("date"))
    if c == 0 or d is None:
        return None
    nome = re.sub(r"[\x00-\x1f]", " ", str(t.get("description") or t.get("descriptionRaw") or "")).strip()
    return {
        "id": str(t["id"]),
        "data": d.isoformat(),
        "banco": banco,
        "conta": str(conta or "").strip(),
        "nome": (nome or "Sem descrição")[:120],
        "centavos": c,
        "forma": forma_legivel(t.get("operationType")),
    }


def linha(m):
    """Movimentação → linha da aba (mesma ordem de COLUNAS)."""
    return [m["id"], m["data"], m["banco"], m["conta"], m["nome"], round(m["centavos"] / 100, 2), m["forma"]]


def interpretar(tabela):
    """Linhas da aba "Conta" → lista de movimentações. Ignora cabeçalho, linhas incompletas e IDs repetidos."""
    if not tabela:
        return []
    cab = [_sem_acento(c) for c in tabela[0]]

    def col(nome, padrao):
        return cab.index(nome) if nome in cab else padrao

    i_id, i_dat, i_ban, i_con = col("id", 0), col("data", 1), col("banco", 2), col("conta", 3)
    i_nom, i_val, i_for = col("descricao", 4), col("valor", 5), col("forma", 6)
    saida, vistos = [], set()
    for bruta in tabela[1:]:
        bruta = list(bruta) + [""] * 7
        mid, d = str(bruta[i_id]).strip(), data_da_celula(bruta[i_dat])
        v = bruta[i_val]
        if isinstance(v, str):
            s = re.sub(r"[^\d,.\-]", "", v)
            if "," in s:
                s = s.replace(".", "").replace(",", ".")
            try:
                v = float(s)
            except ValueError:
                v = None
        if not mid or mid in vistos or d is None or v is None or isinstance(v, bool) or not centavos(v):
            continue
        vistos.add(mid)
        saida.append({
            "id": mid, "data": d.isoformat(), "banco": str(bruta[i_ban]).strip(), "conta": str(bruta[i_con]).strip(),
            "nome": str(bruta[i_nom]).strip() or "Sem descrição", "centavos": centavos(v), "forma": str(bruta[i_for]).strip(),
        })
    return saida


def periodo_da_fatura(vencimento):
    """A fatura que vence em um mês pertence ao período do mês anterior (vence em nov/2026 → 2026-10),
    o mesmo critério da importação de faturas."""
    d = vencimento if isinstance(vencimento, date) else date.fromisoformat(str(vencimento)[:10])
    return f"{d.year - 1}-12" if d.month == 1 else f"{d.year}-{d.month - 1:02d}"


def conciliar(faturas, movimentos, ignorar, antes, depois):
    """Liga cada fatura a UMA saída de valor exatamente igual ao total, dentro da janela
    [vencimento − antes, vencimento + depois] dias. Devolve {id_da_fatura: movimentação}.

    • `faturas`: [{"id", "vencimento" (AAAA-MM-DD), "total_centavos"}], só as ainda sem pagamento;
    • `ignorar`: ids de movimentações que não podem ser usadas (já ligadas a outra fatura ou marcadas como neutras);
    • com mais de uma candidata, vale a mais próxima do vencimento; cada movimentação serve a uma fatura só."""
    livres = [m for m in movimentos if m["centavos"] < 0 and m["id"] not in ignorar]
    usados, achados = set(), {}
    for f in sorted(faturas, key=lambda x: (x["vencimento"], str(x["id"]))):
        total = f.get("total_centavos") or 0
        if total <= 0:
            continue
        venc = date.fromisoformat(f["vencimento"])
        ini, fim = venc - timedelta(days=antes), venc + timedelta(days=depois)
        cands = [m for m in livres if m["id"] not in usados and -m["centavos"] == total
                 and ini <= date.fromisoformat(m["data"]) <= fim]
        if cands:
            melhor = min(cands, key=lambda m: (abs((date.fromisoformat(m["data"]) - venc).days), m["data"], m["id"]))
            usados.add(melhor["id"])
            achados[f["id"]] = melhor
    return achados


# ───────────── Transferências entre as próprias contas (neutras por padrão) ─────────────
FORMAS_TRANSFERENCIA = {"Pix", "TED", "DOC", "Transferência"}
MOTIVOS_NEUTRA = {
    "titular": "Transferência entre suas contas (o seu nome aparece na descrição)",
    "par": "Par de transferências entre suas contas (mesmo valor, sinais opostos, no mesmo dia)",
}


def _palavras(txt):
    return re.findall(r"[a-z0-9]+", _sem_acento(txt))


def contem_nome(descricao, nome):
    """O nome (lista de palavras, ex.: ['maria','souza','lima']) aparece na descrição? Aceita, no meio do nome,
    a inicial no lugar da palavra ('MARIA S LIMA') e o nome cortado pelo banco no fim ('MARIA SOUZA 20/09'):
    o corte só vale com 3+ palavras do nome e se a palavra seguinte não for outro nome (data, número ou fim do texto)."""
    d, n = _palavras(descricao), nome
    for i, w in enumerate(d):
        if w != n[0]:
            continue
        pos, casadas = i, 0
        for k, t in enumerate(n):
            if pos >= len(d):
                break
            palavra = d[pos]
            if palavra == t or (0 < k < len(n) - 1 and len(palavra) == 1 and palavra == t[0]):
                casadas += 1
                pos += 1
            else:
                break
        if casadas == len(n):
            return True
        if casadas >= 3 and casadas == len(n) - 1 and (pos >= len(d) or not d[pos][0].isalpha()):
            return True
    return False


def neutras_automaticas(movimentos, nomes, dias=1):
    """Movimentações que são transferência entre contas suas. Devolve {id: "titular" | "par"}.
    • titular: o nome do dono (`nomes`: ["MARIA SOUZA LIMA", ...]) aparece na descrição. Pega também o dinheiro que veio de/foi
      para uma conta sua que NÃO está conectada (aí não existe a outra ponta para formar par);
    • par: entre Pix/TED/DOC/Transferência, uma entrada e uma saída de mesmo valor, em contas diferentes, com até `dias`
      de diferença, e só se cada uma tiver UMA única parceira possível (na dúvida, não neutraliza)."""
    achados = {}
    nomes_p = [p for p in (_palavras(n) for n in nomes or []) if len(p) >= 2]
    for m in movimentos:
        if any(contem_nome(m["nome"], p) for p in nomes_p):
            achados[m["id"]] = "titular"
    cands = [m for m in movimentos if m["forma"] in FORMAS_TRANSFERENCIA]
    por_valor = {}
    for m in cands:
        por_valor.setdefault(abs(m["centavos"]), []).append(m)
    dia = {m["id"]: date.fromisoformat(m["data"]) for m in cands}
    parceiras = {}
    for a in cands:
        parceiras[a["id"]] = [b["id"] for b in por_valor[abs(a["centavos"])]
                              if b["centavos"] == -a["centavos"] and (b["banco"], b["conta"]) != (a["banco"], a["conta"])
                              and abs((dia[b["id"]] - dia[a["id"]]).days) <= dias]
    for a in cands:
        p = parceiras[a["id"]]
        if len(p) == 1 and parceiras[p[0]] == [a["id"]]:
            achados.setdefault(a["id"], "par")
            achados.setdefault(p[0], "par")
    return achados
