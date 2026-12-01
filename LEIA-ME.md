# Painel de faturas: Cloudflare Pages + Render + R2

Esta versão separa o painel em três partes:

| Parte | Onde fica | O que é |
|---|---|---|
| Página | Cloudflare Pages | pasta `pages/` (index.html, style.css, app.js, logos/) |
| API | Render | pasta `api/` (servidor.py): lê a planilha com a conta de serviço |
| Rótulos e recorrências | Cloudflare R2 | arquivo `metadados.json` dentro de um bucket privado |

A chave da conta de serviço fica só no Render. A página nunca a recebe.

## O que mudou em relação à versão local

- **app.js**: chama a API pelo endereço do Render (`API_BASE`), envia um token em cada chamada e mostra uma tela de acesso quando o token falta ou está errado. Avisa quando o servidor gratuito está acordando.
- **servidor.py**: exige o token (`API_TOKEN`), só aceita chamadas da sua página (`ORIGEM_PERMITIDA`) e guarda os rótulos no R2. Tem a rota `/saude` para o Render verificar se está no ar.
- **Trava de segurança**: no Render, o servidor se recusa a iniciar se faltar `API_TOKEN`, `ORIGEM_PERMITIDA` ou as variáveis do R2. Assim é impossível publicá-lo aberto por esquecimento.
- **index.html**: ganhou `noindex`, para o painel não aparecer em buscadores. Fora isso, página e estilos não mudaram.

O uso local continua funcionando (veja "Testar no seu computador").

## Passo a passo

A ordem importa. Há uma dependência circular (a página precisa do endereço do Render, e o Render precisa do endereço da página), resolvida no passo 3.

### 1. Repositório Git

Suba o conteúdo desta pasta para um repositório no GitHub (pode ser privado). O `.gitignore` já impede o envio de `credenciais.json` e `metadados.json`. **Nunca** coloque a credencial no repositório.

### 2. Cloudflare R2

1. No painel da Cloudflare, abra **R2** e crie um bucket (por exemplo, `painel-faturas`). Deixe-o **privado**: não ative acesso público nem domínio público.
2. Em **R2 → Manage API tokens → Create API token**, escolha a permissão **Object Read & Write** e restrinja o token a esse bucket.
3. Anote: **Access Key ID**, **Secret Access Key** e o **Account ID** (aparece na visão geral do R2). O endereço da API será `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`, sem o nome do bucket no final.

O arquivo `metadados.json` não precisa ser criado: o servidor o cria na primeira gravação.

### 3. Render (API)

1. **New → Web Service**, conectando o repositório.
2. Configure:
   - **Root Directory**: `api`
   - **Runtime**: Python 3
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `gunicorn servidor:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 60`
   - **Health Check Path**: `/saude`
3. Em **Environment → Secret Files**, crie um arquivo chamado `credenciais.json` e cole o conteúdo do JSON da conta de serviço. Ele fica disponível em `/etc/secrets/credenciais.json`.
4. Em **Environment Variables**, defina:

| Variável | Valor |
|---|---|
| `GOOGLE_CREDENTIALS` | `/etc/secrets/credenciais.json` |
| `PLANILHA_ID` | o trecho da URL da planilha entre `/d/` e `/edit` |
| `ABA` | `BD` (opcional; é o padrão) |
| `API_TOKEN` | um token longo e aleatório (veja abaixo) |
| `ORIGEM_PERMITIDA` | por enquanto, `https://temporario.pages.dev` (você troca no passo 6) |
| `R2_ENDPOINT` | `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` |
| `R2_ACCESS_KEY_ID` | do passo 2 |
| `R2_SECRET_ACCESS_KEY` | do passo 2 |
| `R2_BUCKET` | nome do bucket |

Para gerar o token: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Guarde-o: é a "senha" que você digitará na página.

5. Confirme que a planilha está compartilhada com o e-mail da conta de serviço (campo `client_email` do JSON). Basta leitura.
6. Faça o deploy e anote o endereço do serviço (`https://algo.onrender.com`). Abrir `/saude` nele deve mostrar `ok`.

### 4. Apontar a página para a API

Em `pages/app.js`, troque `https://SEU-SERVICO.onrender.com` pelo endereço do passo 3 (sem barra no final) e faça o commit.

### 5. Cloudflare Pages

1. **Workers & Pages → Create → Pages → Connect to Git** e escolha o repositório.
2. Configure: **Framework preset**: None, **Build command**: vazio, **Build output directory**: `pages`.
3. Faça o deploy e anote o endereço (`https://seu-projeto.pages.dev`).

### 6. Liberar a página na API

No Render, troque `ORIGEM_PERMITIDA` pelo endereço exato do Pages, sem barra no final (por exemplo, `https://seu-projeto.pages.dev`). O serviço reinicia sozinho. Se usar domínio próprio, use o domínio. Vários endereços podem ser separados por vírgula.

### 7. Usar

Abra a página, informe o token uma vez e pronto: o navegador o lembra.

## Testar no seu computador

Nada muda: sem `API_TOKEN` e sem as variáveis do R2, o servidor funciona aberto, guarda os rótulos em `api/metadados.json` e serve a página.

```
cd api
pip install -r requirements.txt openpyxl
# com a planilha de exemplo:
PLANILHA_LOCAL=../exemplo/BD_de_custos.xlsx python servidor.py
# ou com o Google (credenciais.json dentro de api/ e PLANILHA_ID preenchido):
python servidor.py
```

Abra http://localhost:5050. No Windows PowerShell, use `$env:PLANILHA_LOCAL="../exemplo/BD_de_custos.xlsx"; python servidor.py`.

## Levar rótulos já existentes para o R2

Se você já tem um `metadados.json` do uso local, envie-o ao bucket pelo painel da Cloudflare (**Objects → Upload**) com exatamente esse nome.

## Cuidados

- **Plano gratuito do Render**: o serviço dorme após 15 minutos sem uso, e a primeira abertura depois disso leva cerca de um minuto. A página avisa enquanto espera. Os planos pagos não dormem.
- **Um worker só**: mantenha `--workers 1`. O cache e a trava de gravação dos rótulos funcionam por processo.
- **Trocar o token**: altere `API_TOKEN` no Render. Cada navegador pedirá o novo token na próxima abertura.
- **Computador compartilhado**: o token fica guardado no navegador. Não o salve em máquinas de outras pessoas.
- **Endereços de pré-visualização do Pages** (os que mudam a cada deploy) não passam na verificação de origem. Use o endereço de produção.
- **Credencial vazada**: revogue a chave da conta de serviço no Google Cloud, gere outra e atualize o Secret File.
