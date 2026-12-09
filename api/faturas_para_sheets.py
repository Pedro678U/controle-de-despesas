#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Extrai os lançamentos de faturas de cartão (Nubank, Bradesco e Itaú) em PDF e
grava na planilha do Google Sheets.

Ao executar (python faturas_para_sheets.py) abrem 3 caixas de diálogo:
    1. nomes dos arquivos sem extensão, separados por espaço (ex.: Nubank Bradesco Itau)
    2. pasta dos arquivos (em branco = pasta onde este script está)
    3. período das faturas (vale para todas; ex.: 11/2026)

Aba "BD" (uma linha por lançamento, sempre acrescentada ao final):
    A = período | B = instituição (Bradesco, Itaú ou Nubank, lida do PDF)
    C = nome do lançamento, SEM o sufixo de parcela
    D = parcelas restantes (total − atual; ex.: 01/04 → 3; vazio se não for parcelado)
    E = valor

Regra de negativos: cada lançamento negativo cancela UM positivo de mesmo valor
(os dois deixam de ser gravados). Se não houver positivo igual, cancela o conjunto de
positivos de mesmo nome que some o mesmo valor (ex.: estorno das 15 parcelas de uma
compra). Negativo sem nenhum par é apenas descartado. Pagamentos da fatura nunca são
gravados.

Lê o texto embutido do PDF original. Se a página for só imagem (ex.: PDF "impresso"
com Microsoft Print to PDF), usa OCR (Tesseract) como alternativa.

PDFs protegidos por senha: para cada arquivo o script tenta, nesta ordem, sem senha,
as senhas de --senha (pode repetir), da variável PDF_SENHAS (separadas por ";") e da
constante SENHAS_PDF. Se nenhuma servir, pede a senha numa caixa mascarada (em branco
ou Cancelar = pula só aquele arquivo). A senha que funcionar é testada primeiro nos
arquivos seguintes, então bancos que usam a mesma senha só pedem uma vez.

Opções úteis (pulam a caixa correspondente): --arquivos, --pasta, --periodo, --senha.
Use --dry-run para só visualizar e --sem-gui para responder pelo terminal.
Veja o requirements.txt e os comentários da seção CONFIGURAÇÃO.
"""
from __future__ import annotations

import argparse
import getpass
import os
import re
import shlex
import sys
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
import pytesseract
from pdfminer.pdfdocument import PDFPasswordIncorrect
from PIL import Image
from pytesseract import Output

try:                                    # pdfplumber ≥ 0.10 embrulha erros do pdfminer
    from pdfplumber.utils.exceptions import PdfminerException
except ImportError:                     # versões antigas: a exceção já vem pura
    class PdfminerException(Exception):
        pass

# ═════════════════════════════════════════════════════════════════════════════
# CONFIGURAÇÃO
# ═════════════════════════════════════════════════════════════════════════════
PASTA_SCRIPT = Path(__file__).resolve().parent
VERSAO = "2026-12-05a (senha em PDF · Itaú sem espaços · grupos de negativos · encargos Nubank · API · mesmas variáveis do Render)"

# ID da planilha (o trecho entre /d/ e /edit na URL) ou a URL completa.
# Lê SHEET_ID ou PLANILHA_ID (o nome que o painel usa no Render).
ID_PLANILHA = (os.environ.get("SHEET_ID") or os.environ.get("PLANILHA_ID")
               or "1QhHfyymsidtu1Ote1KRVlNFEhG4vrhDe9PUd-tnGSTI")


def _credenciais_padrao() -> str:
    """Mesma ordem do painel: variável GOOGLE_CREDENTIALS (no Render é /etc/secrets/credenciais.json),
    depois um credenciais.json ao lado deste script e, por fim, o caminho antigo do seu PC."""
    if os.environ.get("GOOGLE_CREDENTIALS"):
        return os.environ["GOOGLE_CREDENTIALS"]
    ao_lado = PASTA_SCRIPT / "credenciais.json"
    return str(ao_lado) if ao_lado.is_file() else "C:\\Users\\Pedro\\Downloads\\credentials.json"


# JSON da conta de serviço do Google (a planilha precisa estar compartilhada
# com o e-mail dessa conta, como Editor). Caminho relativo vale a partir da
# pasta atual ou da pasta deste script.
ARQUIVO_CREDENCIAIS = _credenciais_padrao()
NOME_ABA = "BD"                      # a aba precisa existir na planilha

# Senhas de PDF a tentar automaticamente (além de --senha e da variável PDF_SENHAS,
# esta com valores separados por ";"). Deixe vazio e informe pela caixa de diálogo se
# preferir não guardar senhas no arquivo.
SENHAS_PDF: list[str] = []

# Windows: se o Tesseract não estiver no PATH, defina TESSERACT_CMD, por ex.:
#   setx TESSERACT_CMD "C:\Program Files\Tesseract-OCR\tesseract.exe"
if os.environ.get("TESSERACT_CMD"):
    pytesseract.pytesseract.tesseract_cmd = os.environ["TESSERACT_CMD"]

DPI = 300
IDIOMA_OCR = os.environ.get("OCR_LANG", "eng")

# O OCR às vezes cola palavras ("BIKECENTERRI") ou lê uma letra errada.
# Cada item é (regex, substituição), aplicado ao nome (já sem o sufixo de parcela).
CORRECOES_NOME: list[tuple[str, str]] = [
    (r"BIKE\s*CENTER\s*RIBEIRAO.*", "BIKE CENTER RIBEIRAO C"),  # Bradesco
    (r"BIKE\s*CENT\s*E\s*R\s*RI\b", "BIKE CENTER RI"),         # Itaú (CENT ER / CENTE R)
    (r"\bCANC\s*PARCELA\s*S?\b", "CANC PARCELA S"),             # Itaú
    (r"\bNOITA\b", "NO ITA"),                                   # Itaú
    (r"WLAMIR\s*PEIXOTO", "WLAMIR PEIXOTO"),                    # Bradesco
    (r"^SAMSUNG\s*NO\s*ITA\b", "SAMSUNG NO ITA"),                # Itaú (cola "NO")
    (r"^CLICKBUS.*", "CLICKBUS"),                               # Itaú (cola cidade/país)
    (r"^APPLE\.COM/BILL.*", "APPLE.COM/BILL"),                  # Itaú (cola a cidade)
]

# Posições (fração da largura da página) usadas para separar as colunas.
NUBANK_X_NOME = 0.30        # nome do estabelecimento começa depois do ícone/cartão
BRADESCO_CAIXA = (0.04, 0.0, 0.61, 1.0)   # lado esquerdo (tabela de lançamentos)
BRADESCO_X_DATA_MAX = 0.11
BRADESCO_X_NOME_MIN = 0.105
BRADESCO_X_CIDADE = 0.34    # a partir daqui é a coluna "Cidade"
ITAU_CAIXAS = ((0.0, 0.0, 0.58, 1.0), (0.58, 0.0, 1.0, 1.0))  # coluna esq., dir.

# Nubank: a seção "Pagamentos e Financiamentos" é ignorada, EXCETO estes encargos de
# atraso (positivos), gravados como extras: ficam fora do abatimento de negativos, então
# nunca disputam par com um negativo de mesmo valor (ex.: "Encerramento de dívida").
NUBANK_ENCARGOS = re.compile(r"^(IOF|Multa|Juros)\s+de\s+atraso\b", re.I)

# Negativos com esses nomes são pagamentos da fatura: nunca cancelam compras.
RE_PAGAMENTO = re.compile(r"^(PAG|PGTO|PAGTO|PAGAMENTO)\b", re.I)

# ═════════════════════════════════════════════════════════════════════════════
# MODELOS E UTILIDADES
# ═════════════════════════════════════════════════════════════════════════════
BANCOS = ("Bradesco", "Itaú", "Nubank")


@dataclass
class Palavra:
    txt: str
    x0: float
    x1: float
    cy: float = 0.0   # centro vertical (fração da altura)


@dataclass
class Lancamento:
    nome: str                                  # sem o sufixo de parcela (é o que vai p/ a BD)
    centavos: int
    parcela: tuple[int, int] | None = None     # (atual, total): "01/04" ou "1/4" → (1, 4)


@dataclass
class Resultado:
    lancamentos: list[Lancamento] = field(default_factory=list)
    extras: list[Lancamento] = field(default_factory=list)  # ex.: encargos (fora do abatimento)
    total_informado: int | None = None
    total_fatura: int | None = None     # "Total a pagar" da fatura (só p/ conferência informativa)


def sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s)
                   if not unicodedata.combining(c))


def chave(pals: list[Palavra]) -> str:
    """Texto da linha em minúsculas e sem acento (para buscar palavras-chave)."""
    return sem_acento(" ".join(p.txt for p in pals)).lower()


def chave_compacta(pals: list[Palavra]) -> str:
    """Como `chave`, mas sem NENHUM espaço. Alguns PDFs (ex.: Itaú) têm títulos com o
    texto picado ('La nça me nt os : co m pr as e sa qu es') ou palavras coladas; só
    dá para reconhecê-los ignorando os espaços."""
    return re.sub(r"\s+", "", chave(pals))


def brl(c: int) -> str:
    s = f"{abs(c) / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{'-' if c < 0 else ''}R$ {s}"


RE_VALOR = re.compile(r"^(-)?(?:R[\$S5])?(-)?(\d{1,3}(?:\.\d{3})+|\d+),(\d{2})(-)?$")
PREFIXOS_MOEDA = {"R$", "RS", "R5", "-R$", "-RS", "-R5"}


def parse_valor(txt: str) -> int | None:
    m = RE_VALOR.match(txt.replace(" ", ""))
    if not m:
        return None
    c = int(m.group(3).replace(".", "")) * 100 + int(m.group(4))
    return -c if (m.group(1) or m.group(2) or m.group(5)) else c


def valor_final(pals: list[Palavra]) -> tuple[int, int] | None:
    """Valor monetário no fim da linha → (centavos, nº de palavras consumidas).
    Entende "R$ 3,80", "-R$ 232,83", "-213,38" e "975,87 -" (sinal depois)."""
    toks = [p.txt for p in pals]
    n = len(toks)
    if n == 0:
        return None
    fim, negativo = n, False
    if n >= 2 and toks[-1] == "-":
        fim, negativo = n - 1, True
    v = parse_valor(toks[fim - 1])
    if v is None:
        return None
    consumidas = n - fim + 1
    if fim >= 2 and toks[fim - 2].upper() in PREFIXOS_MOEDA:
        consumidas += 1
        if toks[fim - 2].startswith("-"):
            negativo = True
    return (-abs(v) if negativo else v), consumidas


# Nubank: "... - Parcela 8/9" (sem zero à esquerda, ex.: 1/4).
RE_PARCELA_NUBANK = re.compile(r"\s*-?\s*parcela\s+(\d{1,3})\s*/\s*(\d{1,3})\s*$", re.I)
# Itaú e Bradesco: "... 01/04" ou colado ("RIBEIRAO02/15"), sempre com 2 dígitos.
RE_PARCELA_FIM = re.compile(r"\s*([0-9OQIl]{2})/(\d{2})$")
_TROCA_DIGITO = str.maketrans("OQIl", "0011")


def separa_parcela(nome: str) -> tuple[str, tuple[int, int] | None]:
    """Separa o sufixo de parcela do nome.
    'BIKE CENTER RI 02/15'          → ('BIKE CENTER RI', (2, 15))
    'Wlamir Peixoto - Parcela 1/7'  → ('Wlamir Peixoto', (1, 7))
    Sufixo inválido (atual = 0 ou maior que o total) é mantido no nome."""
    for regex in (RE_PARCELA_NUBANK, RE_PARCELA_FIM):
        m = regex.search(nome)
        if m:
            atual = int(m.group(1).translate(_TROCA_DIGITO))
            total = int(m.group(2))
            if 1 <= atual <= total:
                return nome[:m.start()].rstrip(" -"), (atual, total)
    return nome, None


def limpar_nome(nome: str) -> str:
    nome = re.sub(r"\s+", " ", nome).strip()
    nome = re.sub(r"^[^\w]+", "", nome)       # lixo do OCR no começo
    nome = re.sub(r"[\s\-–]+$", "", nome)     # hífen/espaço sobrando no fim
    for padrao, subst in CORRECOES_NOME:
        nome = re.sub(padrao, subst, nome)
    return nome


def juntar(pals: list[Palavra]) -> str:
    return " ".join(p.txt for p in pals)


# ═════════════════════════════════════════════════════════════════════════════
# LEITURA DO PDF: texto embutido (preferido) ou OCR (PDF impresso como imagem)
# ═════════════════════════════════════════════════════════════════════════════
X_TOLERANCIA = 1.5           # pt: distância máxima entre letras para formar uma palavra
X_TOLERANCIAS_RESERVA = (3.0, 5.0)   # usadas se a 1ª leitura não achar nenhum lançamento
TOLERANCIA_LINHA = 0.003     # fração da altura (~2,5 pt) para juntar palavras na mesma linha
MIN_PALAVRAS_TEXTO = 20      # abaixo disso a página é tratada como imagem → OCR


def normaliza_traco(txt: str) -> str:
    return txt.replace("–", "-").replace("−", "-").replace("—", "-")


def linhas_do_texto(palavras: list[Palavra], caixa) -> list[list[Palavra]]:
    """Agrupa as palavras do texto embutido em linhas (dentro da caixa, em frações da página)."""
    esq, topo, dir_, base = caixa
    sel = sorted((p for p in palavras
                  if esq <= (p.x0 + p.x1) / 2 < dir_ and topo <= p.cy < base), key=lambda p: p.cy)
    linhas: list[list[Palavra]] = []
    for p in sel:
        if linhas and abs(p.cy - sum(q.cy for q in linhas[-1]) / len(linhas[-1])) <= TOLERANCIA_LINHA:
            linhas[-1].append(p)
        else:
            linhas.append([p])
    return [sorted(l, key=lambda p: p.x0) for l in linhas]


def ocr_linhas(img: Image.Image, caixa=(0.0, 0.0, 1.0, 1.0), psm: int = 6) -> list[list[Palavra]]:
    """OCR de uma região (frações da página). Devolve linhas de cima p/ baixo,
    cada uma com suas palavras da esquerda p/ a direita e x normalizado (0–1)."""
    esq, topo, dir_, base = caixa
    W, H = img.size
    ox, oy = int(esq * W), int(topo * H)
    recorte = img.crop((ox, oy, int(dir_ * W), int(base * H)))
    d = pytesseract.image_to_data(recorte, lang=IDIOMA_OCR, config=f"--psm {psm}",
                                  output_type=Output.DICT)
    grupos: dict[tuple, list[tuple[int, Palavra]]] = defaultdict(list)
    for i, txt in enumerate(d["text"]):
        txt = txt.strip()
        if not txt or float(d["conf"][i]) < 0:
            continue
        p = Palavra(normaliza_traco(txt), (d["left"][i] + ox) / W,
                    (d["left"][i] + d["width"][i] + ox) / W)
        grupos[(d["block_num"][i], d["par_num"][i], d["line_num"][i])].append((d["top"][i] + oy, p))
    linhas = []
    for itens in grupos.values():
        y = sum(t for t, _ in itens) / len(itens)
        linhas.append((y, sorted((p for _, p in itens), key=lambda p: p.x0)))
    linhas.sort(key=lambda t: t[0])
    return [pals for _, pals in linhas]


class Pagina:
    """Uma página do PDF. Usa o texto embutido; sem ele, cai para OCR.
    Nos dois casos entrega linhas de Palavra com x normalizado (0–1)."""

    def __init__(self, caminho: str, indice: int, palavras: list[Palavra] | None,
                 senha: str = ""):
        self.caminho, self.indice, self.palavras = caminho, indice, palavras
        self.senha = senha
        self._img: Image.Image | None = None

    @property
    def modo(self) -> str:
        return "texto" if self.palavras is not None else "OCR"

    def imagem(self) -> Image.Image:
        if self._img is None:
            pdf = pdfium.PdfDocument(self.caminho, password=self.senha or None)
            try:
                self._img = pdf[self.indice].render(scale=DPI / 72).to_pil().convert("L")
            finally:
                pdf.close()
        return self._img

    def linhas(self, caixa=(0.0, 0.0, 1.0, 1.0)) -> list[list[Palavra]]:
        if self.palavras is not None:
            return linhas_do_texto(self.palavras, caixa)
        return ocr_linhas(self.imagem(), caixa)

    def texto(self) -> str:
        if self.palavras is not None:
            return " ".join(p.txt for p in self.palavras)
        img = self.imagem()
        menor = img.resize((img.width * 2 // 3, img.height * 2 // 3), Image.LANCZOS)
        return pytesseract.image_to_string(menor, lang=IDIOMA_OCR, config="--psm 3")


def pdf_abre_com(caminho: str, senha: str) -> bool:
    """True se o PDF abre com essa senha ('' = sem senha). Outros erros (arquivo
    corrompido etc.) não são engolidos: sobem normalmente."""
    try:
        with pdfplumber.open(caminho, password=senha or None):
            return True
    except PDFPasswordIncorrect:        # pdfplumber antigo
        return False
    except PdfminerException as e:      # pdfplumber ≥ 0.10 embrulha o erro do pdfminer
        if e.args and isinstance(e.args[0], PDFPasswordIncorrect):
            return False
        raise


def descobrir_senha(caminho: Path, conhecidas: list[str], ui: "Interface") -> str | None:
    """Devolve a senha que abre o PDF ('' se ele não tem senha), ou None se o usuário
    desistir. Tenta sem senha, depois as conhecidas e, por fim, pergunta. A senha que
    funcionar vai para o início de `conhecidas` (a lista é alterada)."""
    for senha in ["", *conhecidas]:
        if pdf_abre_com(str(caminho), senha):
            if senha:
                conhecidas.remove(senha)
                conhecidas.insert(0, senha)
            return senha
    erro = ""
    while True:
        senha = ui.senha("PDF protegido por senha",
                         f"{erro}O arquivo {caminho.name} tem senha.\n"
                         "Informe a senha (em branco ou Cancelar = pular este arquivo):")
        if not senha:
            return None
        if pdf_abre_com(str(caminho), senha):
            conhecidas.insert(0, senha)
            return senha
        erro = "Senha incorreta.\n\n"


def carregar_paginas(caminho: str, senha: str = "", x_tol: float | None = None) -> list[Pagina]:
    x_tol = X_TOLERANCIA if x_tol is None else x_tol
    paginas = []
    with pdfplumber.open(caminho, password=senha or None) as pdf:
        for i, pg in enumerate(pdf.pages):
            W, H = float(pg.width), float(pg.height)
            palavras = [Palavra(normaliza_traco(w["text"]), w["x0"] / W, w["x1"] / W,
                                (w["top"] + w["bottom"]) / 2 / H)
                        for w in pg.extract_words(x_tolerance=x_tol, y_tolerance=2)]
            tem_texto = sum(1 for p in palavras if re.search(r"\w", p.txt)) >= MIN_PALAVRAS_TEXTO
            paginas.append(Pagina(caminho, i, palavras if tem_texto else None, senha))
    return paginas


def detectar_banco(paginas: list[Pagina]) -> str | None:
    """Conta menções ao nome de cada banco no texto de todas as páginas."""
    t = sem_acento("\n".join(p.texto() for p in paginas)).lower()
    pontos = {
        "Bradesco": len(re.findall(r"bradesco", t)),
        "Itaú": len(re.findall(r"ita[uü]\b|itau", t)),
        "Nubank": len(re.findall(r"nubank|nupay|nu pagamentos", t)),
    }
    melhor = max(pontos, key=pontos.get)
    return melhor if pontos[melhor] > 0 else None


# ═════════════════════════════════════════════════════════════════════════════
# PARSERS (um por banco)
# ═════════════════════════════════════════════════════════════════════════════
def parse_nubank(paginas, exigir_cabecalho: bool = True) -> Resultado:
    r = Resultado()
    secao, subtotal, achou = "lancamentos", 0, False
    coletando = not exigir_cabecalho
    no_resumo = False
    for pg in paginas:
        for pals in pg.linhas():
            t = chave(pals)
            # "Total a pagar" do RESUMO DA FATURA (a tabela de parcelamento também tem
            # uma linha "Total a pagar", por isso só vale a que vem depois do resumo)
            if t.startswith("resumo da fatura"):
                no_resumo = True
                continue
            if no_resumo and t.startswith("total a pagar"):
                v = valor_final(pals)
                if v:
                    r.total_fatura, no_resumo = v[0], False
                continue
            # capa e resumo da fatura também têm valores em R$: só vale o que vem
            # depois do cabeçalho "TRANSAÇÕES DE 01 OUT A 01 NOV"
            if re.match(r"transa.{1,3}es\b", t):
                coletando = True
                continue
            if not coletando:
                continue
            v = valor_final(pals)
            if v is None:
                continue
            centavos, qtd = v
            corpo = pals[:-qtd]
            nome_pals = [p for p in corpo if p.x0 >= NUBANK_X_NOME]
            # remove ruído do ícone e os 4 dígitos do cartão antes do nome
            while nome_pals and (not re.search(r"\w", nome_pals[0].txt)
                                 or re.fullmatch(r"\d{4}", nome_pals[0].txt)):
                nome_pals.pop(0)
            if not nome_pals:
                # linha sem nome = cabeçalho de seção ("Pedro H B Santos  R$ 653,55")
                if corpo and sem_acento(corpo[0].txt).lower().startswith("pagamento"):
                    secao = "pagamentos"
                else:
                    secao, subtotal, achou = "lancamentos", subtotal + centavos, True
                continue
            if secao == "pagamentos":
                nome = limpar_nome(juntar(nome_pals))
                if centavos > 0 and NUBANK_ENCARGOS.match(nome):
                    r.extras.append(Lancamento(nome, centavos))
                continue
            base, parcela = separa_parcela(juntar(nome_pals))
            r.lancamentos.append(Lancamento(limpar_nome(base), centavos, parcela))
    r.total_informado = subtotal if achou else None
    return r


RE_DATA_BR = re.compile(r"^[0-9OIl]{2}/[0-9OIl1!]{1,2}$")


def parse_bradesco(paginas) -> Resultado:
    r = Resultado()
    for pg in paginas:
        for pals in pg.linhas(BRADESCO_CAIXA):
            texto = chave(pals)
            v = valor_final(pals)
            if v is None:
                continue
            centavos, qtd = v
            if "total da fatura" in texto:
                r.total_informado = centavos
                continue
            if not (RE_DATA_BR.match(pals[0].txt) and pals[0].x0 <= BRADESCO_X_DATA_MAX):
                continue
            nome_pals = [p for p in pals[1:-qtd]
                         if p.x0 >= BRADESCO_X_NOME_MIN and p.x0 < BRADESCO_X_CIDADE]
            if not nome_pals:
                continue
            base, parcela = separa_parcela(juntar(nome_pals))
            r.lancamentos.append(Lancamento(limpar_nome(base), centavos, parcela))
    return r


RE_DATA_ITAU = re.compile(r"^[0-9OIl]{2}/[0-9OIl]{2}$")


def junta_data(pals: list[Palavra]) -> list[Palavra]:
    """Alguns PDFs do Itaú picam a data ('07/1' + '0'). Se a 1ª palavra não é uma data
    mas as duas primeiras, juntas, são, devolve a linha com elas fundidas."""
    if len(pals) >= 2 and not RE_DATA_ITAU.match(pals[0].txt) \
            and RE_DATA_ITAU.match(pals[0].txt + pals[1].txt):
        fundida = Palavra(pals[0].txt + pals[1].txt, pals[0].x0, pals[1].x1, pals[0].cy)
        return [fundida, *pals[2:]]
    return pals


def parse_itau(paginas) -> Resultado:
    r = Resultado()
    secao = None
    for pg in paginas:
        for caixa in ITAU_CAIXAS:           # página com 2 colunas: esquerda e depois direita
            for pals in pg.linhas(caixa):
                t = chave_compacta(pals)      # sem espaços: títulos do Itaú vêm picados
                # ── mudanças de seção ──
                if "pagamentosefetuados" in t:
                    secao = "ignorar"
                    continue
                if re.search(r"lan.{0,2}amentos:?comprasesaques", t):
                    secao = "lancamentos"
                    continue
                if re.search(r"lan.{0,2}amentosnocartao|totaldoslan.{0,2}amentosatuais", t):
                    v = valor_final(pals)
                    if v and r.total_informado is None:
                        r.total_informado = v[0]
                    secao = "ignorar"
                    continue
                if re.search(r"comprasparceladas|limitesdecredito", t):
                    secao = "ignorar"
                    continue
                if "encargoscobradosnestafatura" in t:
                    secao = "encargos"
                    continue
                pals = junta_data(pals)
                v = valor_final(pals)
                if v is None:
                    continue
                centavos, qtd = v
                # ── encargos: grava só o total ──
                if secao == "encargos":
                    if "totaldeencargos" in t:
                        r.extras.append(Lancamento("Total de encargos", centavos))
                        secao = "ignorar"
                    continue
                # ── lançamentos: "DD/MM  ESTABELECIMENTO  valor" ──
                if secao == "lancamentos" and RE_DATA_ITAU.match(pals[0].txt):
                    nome_pals = pals[1:-qtd]
                    if not nome_pals:
                        continue
                    base, parcela = separa_parcela(juntar(nome_pals))
                    r.lancamentos.append(Lancamento(limpar_nome(base), centavos, parcela))
    return r


def parse_nubank_seguro(paginas) -> Resultado:
    """Tenta com o cabeçalho; se o OCR não o reconhecer, lê tudo."""
    r = parse_nubank(paginas, True)
    return r if r.lancamentos else parse_nubank(paginas, False)


PARSERS = {"Nubank": parse_nubank_seguro, "Bradesco": parse_bradesco, "Itaú": parse_itau}

# ═════════════════════════════════════════════════════════════════════════════
# REGRA DOS NEGATIVOS
# ═════════════════════════════════════════════════════════════════════════════
@dataclass
class Liquidacao:
    finais: list[Lancamento]
    pares: list[tuple[Lancamento, Lancamento]]   # (negativo, positivo cancelado)
    negativos_sem_par: list[Lancamento]
    pagamentos: list[Lancamento]
    soma_bruta: int                              # soma de tudo o que foi lido, sem pagamentos
    # (negativo, positivos que ele cancelou juntos), ex.: -1.164,03 = 15 parcelas
    grupos: list[tuple[Lancamento, list[Lancamento]]] = field(default_factory=list)


def subconjunto_soma(valores: list[int], alvo: int) -> list[int] | None:
    """Índices de um subconjunto de `valores` (centavos) que soma exatamente `alvo`.
    Preferência determinística pelos primeiros da lista (os mais antigos)."""
    alcancaveis: dict[int, tuple[int, ...]] = {0: ()}
    for i, v in enumerate(valores):
        for soma, idx in list(alcancaveis.items()):
            nova = soma + v
            if nova <= alvo and nova not in alcancaveis:
                alcancaveis[nova] = idx + (i,)
        if alvo in alcancaveis:
            return list(alcancaveis[alvo])
    return None


def liquidar(lancs: list[Lancamento]) -> Liquidacao:
    """Cada negativo remove UM positivo de mesmo valor (preferindo o de mesma
    parcela, ex.: 'CANC ... 03/15' ↔ '... 03/15').
    Se não houver positivo com o mesmo valor, o negativo pode cancelar VÁRIOS
    positivos de mesmo nome cuja soma seja igual a ele (ex.: Bradesco estorna as 15
    parcelas de uma compra num único lançamento de -1.164,03). Sem nenhum par,
    só o negativo sai."""
    positivos = [l for l in lancs if l.centavos > 0]
    usados: set[int] = set()
    pares, sem_par, pagamentos, grupos = [], [], [], []
    pendentes = []
    for neg in (l for l in lancs if l.centavos < 0):
        if RE_PAGAMENTO.search(neg.nome):
            pagamentos.append(neg)
            continue
        cands = [p for p in positivos if id(p) not in usados and p.centavos == -neg.centavos]
        if not cands:
            pendentes.append(neg)
            continue
        escolhido = next((p for p in cands if neg.parcela and p.parcela == neg.parcela), cands[0])
        usados.add(id(escolhido))
        pares.append((neg, escolhido))
    # segunda passada: negativos sem positivo igual → grupo de positivos de mesmo nome
    for neg in pendentes:
        mesmos = [p for p in positivos
                  if id(p) not in usados and p.nome.lower() == neg.nome.lower()]
        idx = subconjunto_soma([p.centavos for p in mesmos], -neg.centavos)
        if not idx or len(idx) < 2:
            sem_par.append(neg)
            continue
        grupo = [mesmos[i] for i in idx]
        usados.update(id(p) for p in grupo)
        grupos.append((neg, grupo))
    finais = [p for p in positivos if id(p) not in usados]
    soma = sum(l.centavos for l in lancs if l not in pagamentos)
    return Liquidacao(finais, pares, sem_par, pagamentos, soma, grupos)


# ═════════════════════════════════════════════════════════════════════════════
# PARCELAS RESTANTES
# ═════════════════════════════════════════════════════════════════════════════
def parcelas_restantes(l: Lancamento) -> int | str:
    """total − atual (01/04 → 3; 1/4 → 3; 12/12 → 0). Vazio ('') se não for parcelado."""
    if not l.parcela:
        return ""
    atual, total = l.parcela
    return total - atual


# ═════════════════════════════════════════════════════════════════════════════
# GOOGLE SHEETS
# ═════════════════════════════════════════════════════════════════════════════
class ErroPlanilha(Exception):
    pass


def caminho_credenciais(c: str) -> str:
    p = Path(c).expanduser()
    if p.is_file():
        return str(p)
    q = PASTA_SCRIPT / p
    return str(q) if q.is_file() else str(p)


def abrir_planilha(id_planilha: str, credenciais: str):
    import gspread
    gc = gspread.service_account(filename=caminho_credenciais(credenciais))
    return gc.open_by_url(id_planilha) if id_planilha.startswith("http") else gc.open_by_key(id_planilha)


def verificar_planilha(sh, aba: str) -> None:
    """Confere se a aba existe (falha cedo, antes de ler os PDFs)."""
    import gspread
    try:
        sh.worksheet(aba)
    except gspread.exceptions.WorksheetNotFound:
        raise ErroPlanilha(f"A aba '{aba}' não existe na planilha.")


def gravar_bd(sh, aba: str, linhas: list[list]) -> None:
    # RAW: o período fica como texto exatamente como digitado e os valores como número.
    sh.worksheet(aba).append_rows(linhas, value_input_option="RAW", table_range="A1")


# ═════════════════════════════════════════════════════════════════════════════
# INTERFACE: caixas de diálogo (tkinter) com alternativa pelo terminal
# ═════════════════════════════════════════════════════════════════════════════
class Cancelado(Exception):
    pass


class Interface:
    def __init__(self, usar_gui: bool = True):
        self.raiz = None
        if usar_gui:
            try:
                import tkinter as tk
                from tkinter import messagebox, simpledialog
                self.raiz = tk.Tk()
                self.raiz.withdraw()
                self._sd, self._mb = simpledialog, messagebox
            except Exception:
                print("(Não consegui abrir caixas de diálogo; vou perguntar pelo terminal.)")
                self.raiz = None

    def _frente(self) -> None:
        try:
            self.raiz.attributes("-topmost", True)
            self.raiz.update()
        except Exception:
            pass

    def texto(self, titulo: str, mensagem: str, inicial: str = "") -> str:
        """Pergunta um texto. Devolve '' se deixado em branco; levanta Cancelado se cancelar."""
        if self.raiz:
            self._frente()
            r = self._sd.askstring(titulo, mensagem, initialvalue=inicial, parent=self.raiz)
        else:
            print(f"\n{titulo}\n{mensagem}")
            try:
                r = input(f"[Enter = {inicial}] > " if inicial else "> ")
            except EOFError:
                r = None
            if r is not None and not r.strip():
                r = inicial
        if r is None:
            raise Cancelado()
        return r.strip()

    def obrigatorio(self, titulo: str, mensagem: str, inicial: str = "") -> str:
        while True:
            r = self.texto(titulo, mensagem, inicial)
            if r:
                return r
            self.aviso(titulo, "Este campo não pode ficar em branco.")

    def senha(self, titulo: str, mensagem: str) -> str:
        """Pergunta uma senha (digitação oculta). Em branco ou Cancelar → ''."""
        if self.raiz:
            self._frente()
            r = self._sd.askstring(titulo, mensagem, show="*", parent=self.raiz)
        else:
            print(f"\n{titulo}\n{mensagem}")
            try:
                r = getpass.getpass("> ")
            except EOFError:
                r = None
        return (r or "").strip()

    def sim_nao(self, titulo: str, mensagem: str, padrao_sim: bool = True) -> bool:
        if self.raiz:
            self._frente()
            return bool(self._mb.askyesno(titulo, mensagem, default="yes" if padrao_sim else "no",
                                          parent=self.raiz))
        r = input(f"\n{mensagem}\n[{'S/n' if padrao_sim else 's/N'}]: ").strip().lower()
        return padrao_sim if not r else r.startswith("s")

    def aviso(self, titulo: str, mensagem: str) -> None:
        if self.raiz:
            self._frente()
            self._mb.showinfo(titulo, mensagem, parent=self.raiz)
        else:
            print(f"\n{titulo}: {mensagem}")

    def fechar(self) -> None:
        if self.raiz:
            try:
                self.raiz.destroy()
            except Exception:
                pass


def lista_nomes(txt: str) -> list[str]:
    """'Nubank Bradesco  Itau' → ['Nubank','Bradesco','Itau'] (aceita vírgulas, aspas e '.pdf')."""
    txt = txt.replace(",", " ")
    try:
        partes = shlex.split(txt)
    except ValueError:
        partes = txt.split()
    vistos: list[str] = []
    for p in partes:
        p = re.sub(r"\.pdf$", "", p, flags=re.I)
        if p and p.lower() not in (v.lower() for v in vistos):
            vistos.append(p)
    return vistos


def localizar_pdf(pasta: Path, nome: str) -> Path | None:
    """Acha 'nome.pdf' na pasta ignorando maiúsculas/minúsculas e acentos."""
    alvo = sem_acento(nome).lower()
    for f in sorted(pasta.iterdir()):
        if f.is_file() and f.suffix.lower() == ".pdf" and sem_acento(f.stem).lower() == alvo:
            return f
    return None


def resolver_pasta(txt: str) -> Path:
    txt = txt.strip().strip("\"'")
    return Path(os.path.expanduser(txt)).resolve() if txt else PASTA_SCRIPT


# ═════════════════════════════════════════════════════════════════════════════
# FLUXO PRINCIPAL
# ═════════════════════════════════════════════════════════════════════════════
def mostrar_previa(banco: str, periodo: str, res: Resultado, liq: Liquidacao, finais) -> bool:
    """Imprime o resumo. Devolve True se a soma lida bate com o total da fatura."""
    print(f"\n─── {banco} · {periodo} " + "─" * 40)
    for i, l in enumerate(finais, 1):
        extra = ""
        if l.parcela:
            a, t = l.parcela
            extra = f"   [parcela {a}/{t} → {t - a} restante(s)]"
        print(f"{i:>3}. {l.nome:<40} {brl(l.centavos):>14}{extra}")
    if liq.pares:
        total = sum(p.centavos for _, p in liq.pares)
        print(f"\n  ↺ {len(liq.pares)} par(es) negativo/positivo cancelado(s) "
              f"(não gravados; {brl(total)} de cada lado)")
    for neg, grupo in liq.grupos:
        print(f"  ↺ {neg.nome}  {brl(neg.centavos)} cancelou {len(grupo)} lançamentos de mesmo nome "
              f"(soma {brl(sum(p.centavos for p in grupo))}; não gravados)")
    for l in liq.negativos_sem_par:
        print(f"  ⊘ negativo sem par descartado: {l.nome}  {brl(l.centavos)}")
    for l in liq.pagamentos:
        print(f"  ⊘ pagamento descartado: {l.nome}  {brl(l.centavos)}")

    ok = True
    if res.total_informado is not None:
        ok = liq.soma_bruta == res.total_informado
        print(f"\n  Soma lida: {brl(liq.soma_bruta)} | total na fatura: "
              f"{brl(res.total_informado)} → {'OK ✔' if ok else 'DIVERGENTE ✘ (revise a leitura)'}")
    else:
        print("\n  (não consegui ler o total da fatura para conferir)")
    a_gravar = sum(l.centavos for l in finais)
    if res.total_fatura is not None:       # informativo: não altera a confirmação
        dif = a_gravar - res.total_fatura
        print(f"  Total a pagar da fatura: {brl(res.total_fatura)} | a gravar: {brl(a_gravar)} → "
              + ("bate ✔" if dif == 0 else f"difere em {brl(dif)}"))
    print(f"  TOTAL A GRAVAR ({len(finais)} linhas): {brl(a_gravar)}")
    return ok


class BancoNaoIdentificado(Exception):
    pass


@dataclass
class Analise:
    banco: str
    modo: str                    # "texto" ou "ocr"
    res: Resultado
    liq: Liquidacao
    finais: list[Lancamento]     # o que seria gravado (positivos que sobraram + extras)
    bate: bool | None            # soma lida == total da fatura? None = total não lido
    paginas: list[Pagina]


def analisar_fatura(caminho: str | Path, senha: str = "", banco: str | None = None,
                    log=lambda msg: None) -> Analise:
    """Lê uma fatura (PDF) e devolve os lançamentos já com os negativos abatidos.
    Não imprime nem pergunta nada: quem chama decide o que mostrar (CLI ou API).
    Levanta BancoNaoIdentificado se não achar o banco e `banco` não for informado.
    `senha` precisa ser a senha correta ('' se o PDF não tem senha)."""
    caminho = str(caminho)
    paginas = carregar_paginas(caminho, senha)
    texto = all(p.modo == "texto" for p in paginas)
    log(f"Leitura: {'texto embutido' if texto else 'OCR (PDF sem texto)'}")
    if banco is None:
        banco = detectar_banco(paginas)
        if banco is None:
            raise BancoNaoIdentificado()
        log(f"Banco detectado: {banco}")
    log("Lendo lançamentos…")
    res = PARSERS[banco](paginas)
    if not res.lancamentos and not res.extras and texto:
        # PDFs que separam as letras de um jeito diferente: tenta com mais tolerância
        for tol in X_TOLERANCIAS_RESERVA:
            log(f"Nada encontrado; relendo com tolerância de espaçamento maior ({tol})…")
            paginas = carregar_paginas(caminho, senha, tol)
            res = PARSERS[banco](paginas)
            if res.lancamentos or res.extras:
                break
    liq = liquidar(res.lancamentos)
    finais = liq.finais + res.extras
    bate = None if res.total_informado is None else liq.soma_bruta == res.total_informado
    return Analise(banco, "texto" if texto else "ocr", res, liq, finais, bate, paginas)


def diagnostico(banco: str, paginas: list[Pagina]) -> None:
    """Imprime, página a página e coluna a coluna, as linhas que o parser recebe
    (palavras separadas por '|')."""
    caixas = {"Itaú": ITAU_CAIXAS, "Bradesco": (BRADESCO_CAIXA,)}.get(banco, ((0.0, 0.0, 1.0, 1.0),))
    print(f"\n─── DEBUG · {banco} ───")
    for pg in paginas:
        for k, caixa in enumerate(caixas, 1):
            for pals in pg.linhas(caixa):
                print(f"  p{pg.indice + 1} c{k}: " + " | ".join(p.txt for p in pals))
    print("─── fim do DEBUG ───\n")


def processar(caminho: Path, periodo: str, args, sh, ui: Interface) -> bool:
    """Processa uma fatura. Devolve True se gravou na planilha."""
    print(f"\n▶ {caminho.name}")
    senha = descobrir_senha(caminho, args.senhas, ui)
    if senha is None:
        print("  Senha não informada, fatura ignorada.")
        return False
    if senha:
        print("  PDF protegido por senha: desbloqueado.")

    vistas: set[str] = set()
    def log(msg: str) -> None:             # não repete mensagens se for preciso reler
        if msg not in vistas:
            vistas.add(msg)
            print(f"  {msg}")

    try:
        a = analisar_fatura(caminho, senha, log=log)
    except BancoNaoIdentificado:
        resp = ui.texto("Banco não identificado",
                        f"Não encontrei o nome do banco em {caminho.name}.\nInforme ({'/'.join(BANCOS)}):")
        banco = next((b for b in BANCOS if sem_acento(b).lower() == sem_acento(resp).lower()), None)
        if banco is None:
            print("  Banco inválido, fatura ignorada.")
            return False
        a = analisar_fatura(caminho, senha, banco=banco, log=log)
    banco, res, liq, finais = a.banco, a.res, a.liq, a.finais

    if args.debug:
        diagnostico(banco, a.paginas)
    if not res.lancamentos and not res.extras:
        print("  Nenhum lançamento encontrado.")
        if not args.debug:
            print("  Dica: rode de novo com --debug para ver como o leitor enxerga as linhas.")
        return False

    bate = mostrar_previa(banco, periodo, res, liq, finais)

    if args.dry_run:
        print("  (dry-run: nada foi gravado)")
        return False

    total = brl(sum(l.centavos for l in finais))
    conferencia = ("soma conferida com o total da fatura ✔" if bate and res.total_informado is not None
                   else "ATENÇÃO: soma DIVERGENTE do total da fatura" if res.total_informado is not None
                   else "total da fatura não pôde ser conferido")
    if not ui.sim_nao("Gravar na planilha?",
                      f"{banco} · {periodo}\n{len(finais)} lançamentos · {total}\n{conferencia}\n\nGravar?",
                      padrao_sim=bate):
        print("  Não gravado.")
        return False

    linhas = [[periodo, banco, l.nome, parcelas_restantes(l), round(l.centavos / 100, 2)] for l in finais]
    gravar_bd(sh, args.aba, linhas)
    print(f"  ✔ {len(linhas)} linhas gravadas na aba '{args.aba}'.")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Faturas de cartão (PDF) → Google Sheets")
    ap.add_argument("--arquivos", help='nomes sem extensão, ex.: "Nubank Bradesco Itau" (pula a 1ª caixa)')
    ap.add_argument("--pasta", help="pasta dos PDFs; vazio = pasta do script (pula a 2ª caixa)")
    ap.add_argument("--periodo", help="período das faturas, ex.: 11/2026 (pula a 3ª caixa)")
    ap.add_argument("--senha", action="append", default=[], metavar="SENHA",
                    help="senha de PDF protegido; pode repetir (--senha A --senha B)")
    ap.add_argument("--debug", action="store_true",
                    help="mostra as linhas como o leitor as enxerga (para diagnosticar leitura)")
    ap.add_argument("--dry-run", action="store_true", help="só mostra o resultado, não grava")
    ap.add_argument("--sem-gui", action="store_true", help="pergunta pelo terminal, sem caixas de diálogo")
    ap.add_argument("--sheet-id", default=ID_PLANILHA, help="ID ou URL da planilha")
    ap.add_argument("--credenciais", default=ARQUIVO_CREDENCIAIS, help="JSON da conta de serviço")
    ap.add_argument("--aba", default=NOME_ABA)
    args = ap.parse_args()

    if not args.dry_run and not args.sheet_id:
        ap.error("informe o ID da planilha (--sheet-id, variável SHEET_ID ou a constante ID_PLANILHA)")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print(f"faturas_para_sheets · versão {VERSAO}")

    # senhas candidatas, sem repetição e na ordem: linha de comando, ambiente, constante
    args.senhas = []
    for s in [*args.senha, *os.environ.get("PDF_SENHAS", "").split(";"), *SENHAS_PDF]:
        if s and s not in args.senhas:
            args.senhas.append(s)

    ui = Interface(usar_gui=not args.sem_gui)
    try:
        # 1) nomes dos arquivos
        if args.arquivos is not None:
            nomes = lista_nomes(args.arquivos)
        else:
            while True:
                nomes = lista_nomes(ui.obrigatorio(
                    "Faturas (1/3)",
                    "Nome dos arquivos, sem extensão, separados por espaço.\nEx.: Nubank Bradesco Itau",
                    "Nubank Bradesco Itau"))
                if nomes:
                    break
        # 2) pasta (em branco = pasta do script)
        while True:
            txt = args.pasta if args.pasta is not None else ui.texto(
                "Faturas (2/3)", "Pasta dos arquivos.\nDeixe em branco para usar a pasta do script:")
            pasta = resolver_pasta(txt)
            if pasta.is_dir():
                break
            if args.pasta is not None:
                print(f"Pasta não encontrada: {pasta}")
                return 1
            ui.aviso("Pasta não encontrada", f"A pasta não existe:\n{pasta}")
        # 3) período (vale para todas as faturas)
        periodo = (args.periodo or "").strip() or ui.obrigatorio(
            "Faturas (3/3)", "Período das faturas (vale para todas).\nEx.: 11/2026")

        # localizar os PDFs
        caminhos, faltando = [], []
        for nome in nomes:
            f = localizar_pdf(pasta, nome)
            (caminhos if f else faltando).append(f or nome)
        if faltando:
            disponiveis = ", ".join(p.name for p in sorted(pasta.glob("*.pdf"))) or "nenhum PDF"
            ui.aviso("Arquivos não encontrados",
                     f"Não achei em {pasta}:\n  " + "\n  ".join(f"{n}.pdf" for n in faltando)
                     + f"\n\nPDFs na pasta: {disponiveis}")
        if not caminhos:
            return 1

        sh = None
        if not args.dry_run:
            sh = abrir_planilha(args.sheet_id, args.credenciais)
            verificar_planilha(sh, args.aba)
        gravadas = 0
        for caminho in caminhos:
            gravadas += processar(caminho, periodo, args, sh, ui)
        ui.aviso("Concluído", f"{gravadas} de {len(caminhos)} fatura(s) gravada(s)"
                              + (" (dry-run: nada foi gravado)." if args.dry_run else "."))
        return 0
    except Cancelado:
        print("\nCancelado.")
        return 1
    except ErroPlanilha as e:
        print(f"\n✘ {e}")
        ui.aviso("Planilha", str(e))
        return 1
    finally:
        ui.fechar()


if __name__ == "__main__":
    sys.exit(main())
