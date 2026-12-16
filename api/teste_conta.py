"""Testes da conta corrente: lógica pura + rotas do servidor com Pluggy simulada e planilha local (.xlsx)."""
import json, os, sys, tempfile
from datetime import date, timedelta

import openpyxl

import movimentacoes as mov

# ── lógica pura ─────────────────────────────────────────────────────────────
t = {"id": "a1", "date": "2026-11-10T00:00:00.000Z", "amount": -120.5, "type": "DEBIT", "description": " PIX MERCADO ", "operationType": "PIX"}
m = mov.movimento(t, "Itaú", "Conta Corrente")
assert m == {"id": "a1", "data": "2026-11-10", "banco": "Itaú", "conta": "Conta Corrente", "nome": "PIX MERCADO", "centavos": -12050, "forma": "Pix"}, m
# sinal pelo type, mesmo que o valor venha com o sinal "errado"
assert mov.movimento({**t, "amount": 50, "type": "DEBIT"}, "X", "c")["centavos"] == -5000
assert mov.movimento({**t, "amount": -50, "type": "CREDIT"}, "X", "c")["centavos"] == 5000
assert mov.movimento({**t, "amount": -50, "type": None}, "X", "c")["centavos"] == -5000      # sem type: vale o sinal
assert mov.movimento({**t, "status": "PENDING"}, "X", "c") is None
assert mov.movimento({**t, "amount": 0}, "X", "c") is None
assert mov.movimento({**t, "id": None}, "X", "c") is None
assert mov.movimento({**t, "date": "lixo"}, "X", "c") is None
assert mov.movimento({**t, "amount": "abc"}, "X", "c") is None
assert mov.periodo_da_fatura("2026-11-10") == "2026-10" and mov.periodo_da_fatura("2027-01-05") == "2026-12"

tab = [mov.COLUNAS, mov.linha(m), ["a1", "2026-11-11", "Itaú", "c", "repetido", -1, ""], ["a2", "10/11/2026", "Nubank", "c", "SALÁRIO", "5.000,50", "TED"],
       ["", "2026-11-10", "x", "x", "sem id", 1, ""], ["a3", "2026-11-10", "x", "x", "sem valor", "", ""], ["a4", 46000, "x", "x", "serial", 10.0, ""]]
ls = mov.interpretar(tab)
assert [x["id"] for x in ls] == ["a1", "a2", "a4"], ls
assert ls[1]["centavos"] == 500050 and ls[1]["data"] == "2026-11-10"
assert ls[2]["data"] == (date(1899, 12, 30) + timedelta(days=46000)).isoformat()

# conciliação: janela, valor exato, uma saída por fatura, mais próxima do vencimento
M = lambda i, d, c: {"id": i, "data": d, "centavos": c}
movs = [M("p1", "2026-12-08", -100000), M("p2", "2026-12-10", -100000), M("p3", "2026-12-31", -100000), M("e1", "2026-12-10", 100000),
        M("p4", "2027-01-15", -55555), M("p5", "2026-11-20", -77700)]
fats = [{"id": "F1", "vencimento": "2026-12-10", "total_centavos": 100000}, {"id": "F2", "vencimento": "2026-12-10", "total_centavos": 100000},
        {"id": "F3", "vencimento": "2026-12-10", "total_centavos": 55555}, {"id": "F4", "vencimento": "2026-12-10", "total_centavos": 77700},
        {"id": "F5", "vencimento": "2026-12-10", "total_centavos": 0}]
r = mov.conciliar(fats, movs, set(), 10, 20)
assert r["F1"]["id"] == "p2" and r["F2"]["id"] == "p1", r      # F1 pega a mais próxima (10/12); F2 fica com a outra (08/12)
assert "F3" not in r        # 15/01 está a 36 dias: fora da janela de 20 dias depois
assert "F4" not in r        # 20/11 está 20 dias ANTES: fora da janela de 10 dias antes
assert "F5" not in r
assert mov.conciliar(fats[:1], movs, {"p2", "p1"}, 10, 20) == {}      # ignoradas (neutras ou já usadas); p3 está a 21 dias
assert mov.conciliar(fats[:1], [M("p3", "2026-12-30", -100000)], set(), 10, 20)["F1"]["id"] == "p3"   # 20 dias depois: entra
assert mov.conciliar(fats[:1], [M("p3", "2026-12-31", -100000)], set(), 10, 20) == {}                   # 21 dias depois: não
print("lógica pura ok")

# ── servidor com Pluggy simulada ────────────────────────────────────────────
pasta = tempfile.mkdtemp()
xlsx = os.path.join(pasta, "p.xlsx")
wb = openpyxl.Workbook(); wb.active.title = "BD"; wb.active.append(["Período", "Instituição", "Lançamentos", "Restantes", "Valor"])
wb.active.append(["10/2026", "Itaú", "LOJA", "", 10.0]); wb.save(xlsx)

os.environ.update(PLANILHA_LOCAL=xlsx, PLUGGY_CLIENT_ID="x", PLUGGY_CLIENT_SECRET="y",
                  PLUGGY_ITEM_IDS="itau=11111111-1111-1111-1111-111111111111;nubank=22222222-2222-2222-2222-222222222222",
                  PORTA="0")
os.environ["PLANILHA_ID"] = "nao-usado"
os.chdir(pasta); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else ".")
import servidor, openfinance

hoje = date.today()
d = lambda n: (hoje - timedelta(days=n)).isoformat() + "T00:00:00.000Z"
venc = hoje - timedelta(days=2)          # fatura vencida há 2 dias
TX = {
    "cc-itau": [
        {"id": "t1", "date": d(3), "amount": -1234.56, "type": "DEBIT", "description": "PAGAMENTO FATURA", "operationType": "BOLETO"},
        {"id": "t2", "date": d(5), "amount": 5000, "type": "CREDIT", "description": "SALARIO", "operationType": "TED"},
        {"id": "t3", "date": d(1), "amount": -10, "type": "DEBIT", "description": "=HYPERLINK(\"x\")", "status": "PENDING"},   # pendente: fora
        {"id": "t4", "date": d(1), "amount": -10, "type": "DEBIT", "description": "=SOMA(1)", "operationType": "PIX"},         # começa com "="
    ],
    "cc-nu": [{"id": "n1", "date": d(2), "amount": -300, "type": "DEBIT", "description": "PIX AMIGO", "operationType": "PIX"}],
}
class Falsa:
    chamadas = 0
    def item(self, i): return {"status": "UPDATED"}
    def contas(self, i):
        if i.startswith("1111"):
            return [{"id": "cc-itau", "type": "BANK", "subtype": "CHECKING_ACCOUNT", "name": "Conta Corrente", "balance": 4321.09},
                    {"id": "cart-itau", "type": "CREDIT", "subtype": "CREDIT_CARD", "name": "Itaú Visa"}]
        return [{"id": "cc-nu", "type": "BANK", "name": "NuConta", "balance": -20.5}]
    def faturas(self, a):
        return [{"id": "b1", "dueDate": venc.isoformat() + "T00:00:00.000Z", "totalAmount": 1234.56},
                {"id": "b2", "dueDate": (hoje + timedelta(days=28)).isoformat(), "totalAmount": 999.0},
                {"id": "b3", "dueDate": venc.isoformat(), "totalAmount": None}]
    def transacoes(self, a, de, ate):
        Falsa.chamadas += 1
        return TX[a]
from pathlib import Path
servidor.ARQUIVO_META = Path(pasta) / "metadados.json"   # não suja a pasta do projeto
servidor._pluggy = Falsa()
cli = servidor.app.test_client()

# antes de sincronizar: aba não existe, tudo vazio, sem erro
r = cli.get("/api/conta/dados").get_json()
assert r["movimentos"] == [] and r["openfinance"]["ativo"] is True, r

r = cli.post("/api/conta/sincronizar", json={}).get_json()
assert (r["novas"], r["lidas"], r["conciliadas"]) == (5, 5 - 0, 1) or (r["novas"], r["conciliadas"]) == (4, 1), r
novas1 = r["novas"]
dados = cli.get("/api/conta/dados?forcar=1").get_json()
ids = sorted(m["id"] for m in dados["movimentos"])
assert ids == ["n1", "t1", "t2", "t4"], ids                       # pendente (t3) não entra
assert {m["id"]: m["valor"] for m in dados["movimentos"]}["t1"] == -1234.56
fat = {f["id"]: f for f in dados["faturas"]}
assert set(fat) == {"b1", "b2"}, fat                               # b3 sem total é ignorada
assert fat["b1"]["pago"]["mov_id"] == "t1" and fat["b1"]["periodo"] == mov.periodo_da_fatura(venc), fat["b1"]
assert fat["b2"]["pago"] is None
assert fat["b1"]["cobertura"] is False or fat["b1"]["cobertura"] is True        # existe o campo
assert dados["conta_desde"] == d(5)[:10]
assert sorted((s["banco"], s["saldo_centavos"]) for s in dados["saldos"]) == [("Itaú", 432109), ("Nubank", -2050)]

# a aba foi criada com cabeçalho e a descrição "=SOMA(1)" ficou texto
ws = openpyxl.load_workbook(xlsx)["Conta"]
print([c.value for c in ws[1]], ws.max_row); assert [c.value for c in ws[1]] == mov.COLUNAS
achou = [c for row in ws.iter_rows(min_row=2) for c in row if c.value == "=SOMA(1)"]
assert achou and achou[0].data_type == "s", achou

# sincronizar de novo não duplica nada e não perde o pagamento ligado
r = cli.post("/api/conta/sincronizar", json={}).get_json()
assert r["novas"] == 0, r
dados = cli.get("/api/conta/dados?forcar=1").get_json()
assert len(dados["movimentos"]) == 4 and {f["id"]: f for f in dados["faturas"]}["b1"]["pago"]["mov_id"] == "t1"

# neutra: grava no R2/arquivo local e preserva faturas/saldos ao salvar rótulo (chaves extras)
assert cli.post("/api/conta/neutra", json={"id": "t2", "neutra": True}).get_json()["neutras"] == ["t2"]
cli.post("/api/rotulo", json={"chave": "salario", "rotulo": "Renda"})
dados = cli.get("/api/conta/dados").get_json()
assert dados["neutras"] == ["t2"] and dados["rotulos"] == {"salario": "Renda"} and len(dados["faturas"]) == 2 and len(dados["saldos"]) == 2, dados
assert cli.post("/api/conta/neutra", json={"id": "t2", "neutra": False}).get_json()["neutras"] == []
assert cli.post("/api/conta/neutra", json={"id": ""}).status_code == 400

# /api/dados (cartões) devolve as faturas conciliadas e a BD continua intacta
dd = cli.get("/api/dados?forcar=1").get_json()
assert len(dd["faturas"]) == 2 and len(dd["linhas"]) == 1 and dd["conta_desde"], dd

# parâmetro dias, validação e janela
for ruim in (0, 366, "30", True, 1.5):
    assert cli.post("/api/conta/sincronizar", json={"dias": ruim}).status_code == 400, ruim
r = cli.post("/api/conta/sincronizar", json={"dias": 30}).get_json()
assert r["de"] == (hoje - timedelta(days=30)).isoformat()

# /api/openfinance/faturas (cartões) continua funcionando depois da refatoração do _of_item
servidor._pluggy.item = lambda i: {"status": "LOGIN_ERROR", "error": {"code": "X"}}
rr = cli.get("/api/openfinance/faturas?periodo=2026-10").get_json()
assert rr["resultados"][0]["status"] == "erro" and "X" in rr["resultados"][0]["mensagem"], rr
servidor._pluggy.item = lambda i: {"status": "UPDATED", "error": {"code": "USER_AUTHORIZATION_EXPIRED"}}
servidor._cache_of.update(chave=None)
rr = cli.get("/api/openfinance/faturas?periodo=2026-10").get_json()
assert rr["resultados"][0]["status"] == "consentimento_expirado", rr
# na conta, todos os bancos com problema → 502 com o motivo
r = cli.post("/api/conta/sincronizar", json={})
assert r.status_code == 502 and "venceu" in r.get_json()["detalhe"], r.get_json()

# limite da Pluggy no meio: relatório marca o erro e o que já veio é gravado
servidor._pluggy.item = lambda i: {"status": "UPDATED"}
orig = Falsa.transacoes
def estoura(self, a, de, ate):
    if a == "cc-nu": raise openfinance.PluggyErro("limite", "Limite de consultas da Pluggy atingido.")
    return orig(self, a, de, ate)
Falsa.transacoes = estoura
TX["cc-itau"].append({"id": "t9", "date": d(0), "amount": -1, "type": "DEBIT", "description": "NOVA", "operationType": "PIX"})
r = cli.post("/api/conta/sincronizar", json={}).get_json()
assert r["novas"] == 1 and [x["status"] for x in r["resultados"]] == ["ok", "erro"], r
print("servidor ok")
