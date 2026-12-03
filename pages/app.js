(() => {
  'use strict';

  /* ───────────── Utilitários ───────────── */
  const $ = (s, el = document) => el.querySelector(s);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  // Chave de comparação: sem acento, minúscula, espaços únicos (OReiDoPao = Oreidopao)
  const norm = (s) => String(s).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/\s+/g, ' ').trim();

  const nf = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const nfCompacto = new Intl.NumberFormat('pt-BR', { notation: 'compact', maximumFractionDigits: 1 });
  const moeda = (v) => `<span class="cur">R$</span>${nf.format(v)}`;
  const moedaTxt = (v) => `R$ ${nf.format(v)}`;
  const pct = (v) => `${(v * 100).toLocaleString('pt-BR', { maximumFractionDigits: 0 })}%`;

  const MESES = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro'];
  const MESES_CURTOS = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez'];
  const nomePeriodo = (id) => { const [a, m] = id.split('-'); return `${MESES[m - 1]} ${a}`; };
  const periodoCurto = (id) => { const [a, m] = id.split('-'); return `${MESES_CURTOS[m - 1]}/${a.slice(2)}`; };
  const indiceMes = (id) => { const [a, m] = id.split('-').map(Number); return a * 12 + (m - 1); };
  const somaMeses = (id, n) => { const t = indiceMes(id) + n; return `${Math.floor(t / 12)}-${String((t % 12) + 1).padStart(2, '0')}`; };
  const difMeses = (de, ate) => indiceMes(ate) - indiceMes(de);

  const svgI = (d) => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
  const ICONE = {
    esq: svgI('<path d="m15 18-6-6 6-6"/>'),
    dir: svgI('<path d="m9 18 6-6-6-6"/>'),
    baixo: svgI('<path d="m6 9 6 6 6-6"/>'),
    etiqueta: svgI('<path d="M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z"/><circle cx="7.5" cy="7.5" r=".6" fill="currentColor"/>'),
    repetir: svgI('<path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>'),
    atualizar: svgI('<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>'),
  };

  const LOGOS = { nubank: 'logos/nubank.svg', bradesco: 'logos/bradesco.svg', itau: 'logos/itau.svg' };
  const logo = (inst) => {
    const k = norm(inst);
    if (LOGOS[k]) return `<img class="logo" src="${LOGOS[k]}" alt="${esc(inst)}" title="${esc(inst)}" width="22" height="22">`;
    return `<span class="logo sem" role="img" aria-label="${esc(inst)}" title="${esc(inst)}">${esc((inst || '?').charAt(0).toUpperCase())}</span>`;
  };

  /* ───────────── Estado ───────────── */
  const state = {
    linhas: [],            // lançamentos reais vindos da planilha
    rotulos: {},           // chaveNome -> texto do rótulo
    recorrentes: new Set(),// chaveRec (instituição|nome)
    periodos: [],          // ids em ordem: reais + previstos
    reais: new Set(),
    ultimoReal: null,
    padrao: null,          // período "atual"
    sel: null,
    ultimoPorChave: new Map(),
    lancs: [],             // lançamentos do período selecionado (já com projeção)
    recolhidos: new Set(),
    cores: {},
  };
  try { state.cores = JSON.parse(localStorage.getItem('painel.cores') || '{}'); } catch { state.cores = {}; }

  /* ───────────── API ───────────── */
  // Endereço do servidor. No seu computador (localhost) fica vazio e usa o mesmo endereço da página.
  // Em produção, troque pelo endereço do seu serviço no Render, sem barra no final.
  const API_BASE = ['localhost', '127.0.0.1'].includes(location.hostname) ? '' : 'https://controle-de-despesas-lp4k.onrender.com';

  // O token de acesso é pedido uma vez e fica guardado só neste navegador.
  const Token = {
    ler() { try { return localStorage.getItem('painel.token') || ''; } catch { return ''; } },
    gravar(t) { try { localStorage.setItem('painel.token', t); } catch { /* sem storage */ } },
    limpar() { try { localStorage.removeItem('painel.token'); } catch { /* sem storage */ } },
  };
  const cabecalhos = (extra = {}) => { const t = Token.ler(); return t ? { ...extra, Authorization: `Bearer ${t}` } : extra; };

  const API = {
    async dados(forcar) {
      let r;
      try { r = await fetch(`${API_BASE}/api/dados${forcar ? '?forcar=1' : ''}`, { headers: cabecalhos() }); }
      catch { throw Object.assign(new Error('Não consegui falar com o servidor.'), { codigo: 'servidor' }); }
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw Object.assign(new Error(j.detalhe || 'Falha ao ler a planilha.'), { codigo: j.erro || 'leitura' });
      return j;
    },
    async post(url, corpo) {
      const r = await fetch(`${API_BASE}${url}`, { method: 'POST', headers: cabecalhos({ 'Content-Type': 'application/json' }), body: JSON.stringify(corpo) });
      if (r.status === 401) throw Object.assign(new Error('Token incorreto ou expirado.'), { codigo: 'nao_autorizado' });
      if (!r.ok) throw new Error('Falha ao salvar');
      return r.json();
    },
  };
  const msgFalhaSalvar = (e, padrao) => {
    if (e && e.codigo === 'nao_autorizado') { Token.limpar(); return 'Acesso expirado. Recarregue a página e informe o token de novo.'; }
    return padrao;
  };

  /* ───────────── Carga e preparação ───────────── */
  async function carregar(forcar = false) {
    const btn = $('#btnAtualizar');
    btn.classList.add('girando');
    // No plano gratuito do Render o servidor dorme e leva cerca de um minuto para acordar.
    const avisoLento = setTimeout(() => {
      const el = $('#lancamentos .vazio');
      if (el && el.textContent.startsWith('Carregando')) el.textContent = 'Carregando… se o servidor estava parado, isso pode levar cerca de um minuto.';
    }, 5000);
    try {
      const d = await API.dados(forcar);
      aplicar(d);
      renderTudo();
      if (forcar) toast('Planilha atualizada');
    } catch (e) {
      if (e.codigo === 'nao_autorizado') {
        const tinha = Boolean(Token.ler());
        Token.limpar();
        mostrarLogin(tinha ? 'Token incorreto ou expirado. Tente de novo.' : '');
      } else if (!state.linhas.length) mostrarErro(e);
      else toast(e.message);
    } finally {
      clearTimeout(avisoLento);
      btn.classList.remove('girando');
    }
  }

  function aplicar(d) {
    state.linhas = d.linhas.map((l) => {
      const chaveNome = norm(l.nome);
      const chaveInst = norm(l.instituicao);
      return { ...l, chaveNome, chaveInst, chaveRec: `${chaveInst}|${chaveNome}` };
    });
    state.rotulos = d.rotulos || {};
    state.recorrentes = new Set(d.recorrentes || []);
    construirPeriodos();
  }

  function construirPeriodos() {
    const ids = [...new Set(state.linhas.map((l) => l.periodo))].sort();
    state.reais = new Set(ids);
    state.ultimoReal = ids[ids.length - 1] || null;
    state.periodos = [...ids];
    if (!state.ultimoReal) return;

    // Quantos meses à frente vale a pena mostrar: até a última parcela existente (mínimo 12)
    const maxRest = Math.max(0, ...state.linhas.filter((l) => l.periodo === state.ultimoReal && l.restantes != null).map((l) => l.restantes));
    for (let k = 1; k <= Math.max(12, maxRest); k++) state.periodos.push(somaMeses(state.ultimoReal, k));

    // Para cada lançamento recorrente, o último período em que ele apareceu (serve de base da previsão)
    const mapa = new Map();
    for (const l of [...state.linhas].sort((a, b) => (a.periodo < b.periodo ? -1 : a.periodo > b.periodo ? 1 : 0))) {
      if (l.restantes != null) continue;
      const atual = mapa.get(l.chaveRec);
      if (!atual || l.periodo > atual.periodo) mapa.set(l.chaveRec, { periodo: l.periodo, linhas: [l] });
      else if (l.periodo === atual.periodo) atual.linhas.push(l);
    }
    state.ultimoPorChave = mapa;

    // Período "atual": o mais recente da base que não seja posterior ao mês de hoje
    const hoje = new Date();
    const mesHoje = `${hoje.getFullYear()}-${String(hoje.getMonth() + 1).padStart(2, '0')}`;
    state.padrao = [...ids].reverse().find((id) => id <= mesHoje) || ids[0];

    const doHash = location.hash.slice(1);
    if (!state.sel || !state.periodos.includes(state.sel)) {
      state.sel = state.periodos.includes(doHash) ? doHash : state.padrao;
    }
  }

  /* ───────────── Lançamentos e previsão ───────────── */
  const ehProjetado = (id) => !state.reais.has(id);

  function lancamentosDe(id) {
    const lista = state.reais.has(id)
      ? state.linhas.filter((l) => l.periodo === id).map((l) => ({ ...l, projetado: false }))
      : projetar(id);
    lista.forEach((l, i) => { l._i = i; });
    return lista;
  }

  // Previsão = parcelas que ainda restam + lançamentos marcados como recorrentes
  function projetar(id) {
    const k = difMeses(state.ultimoReal, id);
    if (k <= 0) return [];
    const out = [];
    for (const l of state.linhas) {
      if (l.periodo === state.ultimoReal && l.restantes != null && l.restantes >= k) {
        out.push({ ...l, restantes: l.restantes - k, projetado: true });
      }
    }
    for (const [chave, base] of state.ultimoPorChave) {
      if (!state.recorrentes.has(chave)) continue;
      for (const l of base.linhas) out.push({ ...l, projetado: true });
    }
    return out;
  }

  const rotuloDe = (l) => state.rotulos[l.chaveNome] || null;

  function rotulosExistentes() {
    const vistos = new Map();
    for (const t of Object.values(state.rotulos)) if (!vistos.has(norm(t))) vistos.set(norm(t), t);
    return [...vistos].map(([key, texto]) => ({ key, texto })).sort((a, b) => a.texto.localeCompare(b.texto, 'pt-BR'));
  }

  // Monta a lista final: linhas soltas + grupos (rótulo com 2+ lançamentos), tudo ordenado por valor
  function montar(lancs) {
    const porChave = new Map();
    for (const l of lancs) {
      l.rotulo = rotuloDe(l);
      l.rotuloKey = l.rotulo ? norm(l.rotulo) : null;
      if (l.rotuloKey) {
        if (!porChave.has(l.rotuloKey)) porChave.set(l.rotuloKey, []);
        porChave.get(l.rotuloKey).push(l);
      }
    }
    const porValor = (a, b) => b.valor - a.valor || a.nome.localeCompare(b.nome, 'pt-BR');
    const entradas = [];
    for (const l of lancs) {
      if (!l.rotuloKey || porChave.get(l.rotuloKey).length < 2) entradas.push({ tipo: 'linha', valor: l.valor, ordem: l.nome, l });
    }
    for (const [key, itens] of porChave) {
      if (itens.length < 2) continue;
      itens.sort(porValor);
      const porInst = new Map();
      let total = 0;
      for (const it of itens) { total += it.valor; porInst.set(it.instituicao, (porInst.get(it.instituicao) || 0) + it.valor); }
      const insts = [...porInst].sort((a, b) => b[1] - a[1]).map(([n]) => n);
      entradas.push({ tipo: 'grupo', key, rotulo: itens[0].rotulo, itens, valor: total, ordem: itens[0].rotulo, insts });
    }
    entradas.sort((a, b) => b.valor - a.valor || a.ordem.localeCompare(b.ordem, 'pt-BR'));
    return entradas;
  }

  /* ───────────── Cores por rótulo (estáveis) ───────────── */
  const PALETA = ['#6f8ff0', '#55c3a0', '#f2b35e', '#e97f86', '#a78bd9', '#58b4d1', '#c9a46a', '#8cbf68', '#e38bb4', '#7b8da6'];
  const SEM_ROTULO = '#dde1e6';
  function corDe(key) {
    if (key == null) return SEM_ROTULO;
    let idx = state.cores[key];
    if (idx == null) {
      const usados = new Set(Object.values(state.cores));
      idx = 0;
      while (usados.has(idx) && idx < PALETA.length) idx++;
      if (idx >= PALETA.length) idx = Object.keys(state.cores).length % PALETA.length;
      state.cores[key] = idx;
      try { localStorage.setItem('painel.cores', JSON.stringify(state.cores)); } catch { /* sem storage */ }
    }
    return PALETA[idx % PALETA.length];
  }
  const ordemCor = (key) => (key == null ? 999 : (corDe(key), state.cores[key]));

  // Soma por rótulo (os sem rótulo ficam juntos)
  function somarPorRotulo(lancs) {
    const m = new Map();
    for (const l of lancs) {
      const rot = rotuloDe(l);
      const k = rot ? norm(rot) : null;
      let e = m.get(k);
      if (!e) { e = { key: k, texto: rot || 'Sem rótulo', valor: 0, qtd: 0 }; m.set(k, e); }
      e.valor += l.valor; e.qtd++;
    }
    return [...m.values()];
  }

  // Cores fixas das instituições (chave = nome sem acento e em minúsculas)
  const CORES_INST = { bradesco: '#d21161', itau: '#ff6200', nubank: '#820ad1' };
  const corInst = (key) => (key == null ? SEM_ROTULO : CORES_INST[key] || corDe(`inst:${key}`));

  // Soma por instituição (lançamentos sem instituição ficam juntos)
  function somarPorInstituicao(lancs) {
    const m = new Map();
    for (const l of lancs) {
      const k = l.chaveInst || null;
      let e = m.get(k);
      if (!e) { e = { key: k, texto: (l.instituicao || '').trim() || 'Sem instituição', valor: 0, qtd: 0 }; m.set(k, e); }
      e.valor += l.valor; e.qtd++;
    }
    return [...m.values()];
  }

  /* ───────────── Renderização ───────────── */
  function renderTudo() {
    document.body.classList.remove('sem-dados');
    renderTopo();
    renderLista();
    renderKpis();
    renderPizza();
    renderRotulos();
    renderBarras();
  }

  function renderTopo() {
    const i = state.periodos.indexOf(state.sel);
    $('#txtPeriodo').textContent = state.sel ? nomePeriodo(state.sel) : '—';
    $('#selo').hidden = !state.sel || !ehProjetado(state.sel);
    $('#ant').innerHTML = ICONE.esq; $('#prox').innerHTML = ICONE.dir; $('#seta').innerHTML = ICONE.baixo;
    $('#btnAtualizar').innerHTML = ICONE.atualizar;
    $('#ant').disabled = i <= 0;
    $('#prox').disabled = i < 0 || i >= state.periodos.length - 1;
    $('#btnAtual').hidden = !state.sel || state.sel === state.padrao;
    const aviso = $('#aviso');
    aviso.hidden = !state.sel || !ehProjetado(state.sel);
    aviso.textContent = 'Previsão com base nas parcelas restantes e nos lançamentos marcados como recorrentes.';
  }

  function linhaHTML(l, detalhe) {
    const rec = state.recorrentes.has(l.chaveRec);
    const parcelado = l.restantes != null;
    const rest = !parcelado ? '' : l.restantes === 0 ? 'última parcela' : l.restantes === 1 ? '1 restante' : `${l.restantes} restantes`;
    return `<div class="linha${detalhe ? ' detalhe' : ''}" role="listitem" data-i="${l._i}">
      <div class="nome">
        <span class="txt" title="${esc(l.nome)}">${esc(l.nome)}</span>
        ${l.rotulo ? `<button class="chip" type="button" data-acao="rotular" title="Editar rótulo">${esc(l.rotulo)}</button>` : ''}
        <span class="acoes">
          ${l.rotulo ? '' : `<button class="ib" type="button" data-acao="rotular" aria-label="Definir rótulo de ${esc(l.nome)}" title="Definir rótulo">${ICONE.etiqueta}</button>`}
          ${parcelado ? '' : `<button class="ib${rec ? ' on' : ''}" type="button" data-acao="recorrente" aria-pressed="${rec}" aria-label="Recorrente: ${esc(l.nome)}" title="${rec ? 'Recorrente (clique para desmarcar)' : 'Marcar como recorrente'}">${ICONE.repetir}</button>`}
        </span>
      </div>
      <div class="valor">${moeda(l.valor)}</div>
      <div class="rest">${rest}</div>
      <div class="inst">${logo(l.instituicao)}</div>
    </div>`;
  }

  function grupoHTML(g) {
    const aberto = !state.recolhidos.has(g.key);
    return `<div class="grupo" role="listitem" data-key="${esc(g.key)}">
      <button class="grupo-topo" type="button" data-acao="alternar" aria-expanded="${aberto}">
        <span class="nome"><span class="chev">${ICONE.baixo}</span><span class="txt">${esc(g.rotulo)}</span><span class="qtd">${g.itens.length}</span></span>
        <span class="valor">${moeda(g.valor)}</span>
        <span class="rest"></span>
        <span class="inst">${g.insts.map(logo).join('')}</span>
      </button>
      <div class="detalhes" role="list"${aberto ? '' : ' hidden'}>${g.itens.map((l) => linhaHTML(l, true)).join('')}</div>
    </div>`;
  }

  function renderLista() {
    const el = $('#lancamentos');
    state.lancs = lancamentosDe(state.sel);
    if (!state.periodos.length) {
      el.innerHTML = '<p class="vazio">A planilha ainda não tem lançamentos.</p>';
      return;
    }
    if (!state.lancs.length) {
      el.innerHTML = ehProjetado(state.sel)
        ? '<p class="vazio">Nada previsto para este período. Marque lançamentos como recorrentes para incluí-los aqui.</p>'
        : '<p class="vazio">Nenhum lançamento neste período.</p>';
      return;
    }
    const entradas = montar(state.lancs);
    el.innerHTML = entradas.map((e) => (e.tipo === 'grupo' ? grupoHTML(e) : linhaHTML(e.l, false))).join('');
  }

  function renderKpis() {
    const total = state.lancs.reduce((s, l) => s + l.valor, 0);
    const qtd = state.lancs.length;
    $('#kpis').innerHTML = `
      <div class="kpi"><div class="num">${moeda(total)}</div><div class="leg">${ehProjetado(state.sel) ? 'Total previsto' : 'Total do período'}</div></div>
      <div class="kpi"><div class="num">${qtd}</div><div class="leg">${qtd === 1 ? 'lançamento' : 'lançamentos'}</div></div>`;
  }

  /* ── Pizza (total por instituição) ── */
  function arco(cx, cy, r, a0, a1) {
    const p = (a) => [cx + r * Math.sin(a), cy - r * Math.cos(a)];
    const [x0, y0] = p(a0), [x1, y1] = p(a1);
    return `M${cx} ${cy}L${x0.toFixed(2)} ${y0.toFixed(2)}A${r} ${r} 0 ${a1 - a0 > Math.PI ? 1 : 0} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}Z`;
  }
  const tipHTML = (titulo, valor, p) => esc(`<strong>${esc(titulo)}</strong><span>${moedaTxt(valor)}${p != null ? ` · ${pct(p)}` : ''}</span>`);

  function renderPizza() {
    const el = $('#pizza');
    const dados = somarPorInstituicao(state.lancs).filter((d) => d.valor > 0)
      .sort((a, b) => (a.key == null) - (b.key == null) || b.valor - a.valor);
    const total = dados.reduce((s, d) => s + d.valor, 0);
    if (!total) { el.innerHTML = '<p class="vazio-graf">Sem valores neste período.</p>'; return; }

    let ang = 0;
    const fatias = dados.map((d) => {
      const frac = d.valor / total;
      const a0 = ang; ang += frac * Math.PI * 2;
      const k = esc(d.key ?? '_');
      const attrs = `data-k="${k}" data-tip="${tipHTML(d.texto, d.valor, frac)}" fill="${corInst(d.key)}" stroke="#fff" stroke-width="2"`;
      return frac > 0.9999
        ? `<circle cx="80" cy="80" r="78" ${attrs}/>`
        : `<path d="${arco(80, 80, 78, a0, ang)}" ${attrs} stroke-linejoin="round"/>`;
    }).join('');

    const legenda = dados.map((d) => `
      <div class="leg-i" data-k="${esc(d.key ?? '_')}">
        <span class="ponto" style="background:${corInst(d.key)}"></span>
        <span class="rot" title="${esc(d.texto)}">${esc(d.texto)}</span>
        <span class="v">${moedaTxt(d.valor)}</span>
        <span class="p">${pct(d.valor / total)}</span>
      </div>`).join('');

    el.innerHTML = `<div class="pizza-wrap">
      <svg viewBox="0 0 160 160" role="img" aria-label="Valor por instituição, total de ${moedaTxt(total)}">${fatias}</svg>
      <div class="legenda">${legenda}</div>
    </div>`;
  }

  /* ── Barras horizontais (total por rótulo) ── */
  function renderRotulos() {
    const el = $('#rotulos');
    const dados = somarPorRotulo(state.lancs).filter((d) => d.valor > 0)
      .sort((a, b) => (a.key == null) - (b.key == null) || b.valor - a.valor);
    const total = dados.reduce((s, d) => s + d.valor, 0);
    if (!total) { el.innerHTML = '<p class="vazio-graf">Sem valores neste período.</p>'; return; }
    const maximo = Math.max(...dados.map((d) => d.valor));

    el.innerHTML = `<div class="hbarras" role="list" aria-label="Valor por rótulo, total de ${moedaTxt(total)}">${dados.map((d) => `
      <div class="hb-linha" role="listitem" data-k="${esc(d.key ?? '_')}" data-tip="${tipHTML(d.texto, d.valor, d.valor / total)}">
        <div class="hb-barra" style="--f:${(d.valor / maximo).toFixed(4)};background:${corDe(d.key)}"><span class="hb-rot">${esc(d.texto)}</span></div>
        <span class="hb-val">${moedaTxt(d.valor)}</span>
      </div>`).join('')}</div>`;
  }

  /* ── Barras empilhadas ── */
  function renderBarras() {
    const el = $('#barras');
    const N = 7;
    const idx = Math.max(0, state.periodos.indexOf(state.sel));
    const ini = Math.max(0, Math.min(idx - 3, state.periodos.length - N));
    const janela = state.periodos.slice(ini, ini + N);
    if (!janela.length) { el.innerHTML = ''; return; }

    const colunas = janela.map((id) => {
      const lancs = id === state.sel ? state.lancs : lancamentosDe(id);
      const segs = somarPorRotulo(lancs).filter((s) => s.valor > 0).sort((a, b) => ordemCor(a.key) - ordemCor(b.key));
      return { id, segs, total: segs.reduce((s, x) => s + x.valor, 0), proj: ehProjetado(id) };
    });

    const W = 440, H = 214, topo = 26, base = 30;
    const alturaUtil = H - topo - base;
    const maximo = Math.max(1, ...colunas.map((c) => c.total));
    const banda = W / colunas.length;
    const larg = Math.min(46, banda * 0.58);
    const yBase = H - base;

    let defs = '', corpo = '';
    colunas.forEach((c, i) => {
      const cx = banda * i + banda / 2;
      const x = cx - larg / 2;
      const h = (c.total / maximo) * alturaUtil;
      const sel = c.id === state.sel;
      let segs = '';
      let y = yBase;
      for (const s of c.segs) {
        const hs = (s.valor / maximo) * alturaUtil;
        y -= hs;
        segs += `<rect x="${x.toFixed(2)}" y="${y.toFixed(2)}" width="${larg.toFixed(2)}" height="${hs.toFixed(2)}" fill="${corDe(s.key)}" stroke="#fff" stroke-width="1" data-k="${esc(s.key ?? '_')}" data-tip="${tipHTML(`${s.texto} · ${periodoCurto(c.id)}`, s.valor, s.valor / c.total)}"/>`;
      }
      if (c.total > 0) defs += `<clipPath id="cb${i}"><rect x="${x.toFixed(2)}" y="${(yBase - h).toFixed(2)}" width="${larg.toFixed(2)}" height="${Math.max(h, 1).toFixed(2)}" rx="${Math.min(5, h / 2).toFixed(2)}"/></clipPath>`;
      const rotuloAria = `${nomePeriodo(c.id)}: ${moedaTxt(c.total)}${c.proj ? ', previsão' : ''}`;
      corpo += `<g class="barra${sel ? ' sel' : ''}" tabindex="0" role="button" data-p="${c.id}" aria-label="${esc(rotuloAria)}"${sel ? ' aria-current="true"' : ''}>
        <rect class="banda foco" x="${(banda * i + 3).toFixed(2)}" y="2" width="${(banda - 6).toFixed(2)}" height="${H - 4}" rx="8"/>
        ${c.total > 0 ? `<g class="${c.proj ? 'proj' : ''}" clip-path="url(#cb${i})">${segs}</g>` : ''}
        <text x="${cx.toFixed(2)}" y="${(yBase - h - 7).toFixed(2)}" text-anchor="middle" font-size="11" fill="${sel ? '#141414' : '#6b7280'}" font-weight="${sel ? 600 : 400}">${c.total > 0 ? nfCompacto.format(c.total) : ''}</text>
        <text x="${cx.toFixed(2)}" y="${H - 9}" text-anchor="middle" font-size="11.5" fill="${sel ? '#141414' : '#6b7280'}" font-weight="${sel ? 600 : 400}">${periodoCurto(c.id)}</text>
      </g>`;
    });

    const temProj = colunas.some((c) => c.proj);
    el.innerHTML = `<svg class="barras-svg" viewBox="0 0 ${W} ${H}" role="group" aria-label="Total por período, por rótulo">
        <defs>${defs}</defs>
        ${corpo}
        <line x1="0" x2="${W}" y1="${yBase + 0.5}" y2="${yBase + 0.5}" stroke="#dde1e6" stroke-width="1"/>
      </svg>
      ${temProj ? '<p class="nota-barras">As barras esmaecidas são previsões.</p>' : ''}`;
  }

  /* ───────────── Seleção de período ───────────── */
  function selecionar(id) {
    if (!state.periodos.includes(id)) return;
    state.sel = id;
    history.replaceState(null, '', `#${id}`);
    fecharPop();
    renderTudo();
  }
  const mover = (d) => {
    const i = state.periodos.indexOf(state.sel) + d;
    if (i >= 0 && i < state.periodos.length) selecionar(state.periodos[i]);
  };

  let menuAberto = null;
  function fecharMenu() {
    if (!menuAberto) return;
    menuAberto.remove(); menuAberto = null;
    $('#btnPeriodo').setAttribute('aria-expanded', 'false');
  }
  function abrirMenu() {
    if (menuAberto) { fecharMenu(); return; }
    fecharPop();
    const m = document.createElement('div');
    m.className = 'menu'; m.setAttribute('role', 'listbox'); m.setAttribute('aria-label', 'Períodos');
    let html = '', marcou = false;
    for (const id of state.periodos) {
      if (ehProjetado(id) && !marcou) { html += '<div class="menu-sep" role="presentation">Previsão</div>'; marcou = true; }
      html += `<button class="op" type="button" role="option" data-p="${id}" aria-selected="${id === state.sel}"><span>${nomePeriodo(id)}</span>${id === state.padrao ? '<small>atual</small>' : ''}</button>`;
    }
    m.innerHTML = html;
    $('.periodo').appendChild(m);
    menuAberto = m;
    $('#btnPeriodo').setAttribute('aria-expanded', 'true');
    const sel = $('[aria-selected="true"]', m);
    if (sel) { m.scrollTop = sel.offsetTop - m.clientHeight / 2 + sel.clientHeight / 2; sel.focus({ preventScroll: true }); }
    m.addEventListener('click', (e) => { const b = e.target.closest('.op'); if (b) { fecharMenu(); selecionar(b.dataset.p); $('#btnPeriodo').focus(); } });
    m.addEventListener('keydown', (e) => {
      const ops = [...m.querySelectorAll('.op')];
      const i = ops.indexOf(document.activeElement);
      if (e.key === 'ArrowDown') { e.preventDefault(); ops[Math.min(i + 1, ops.length - 1)].focus(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); ops[Math.max(i - 1, 0)].focus(); }
      else if (e.key === 'Escape') { e.stopPropagation(); fecharMenu(); $('#btnPeriodo').focus(); }
    });
  }

  /* ───────────── Rótulos ───────────── */
  let pop = null, popAncora = null;
  function fecharPop() { if (pop) { pop.remove(); pop = null; popAncora = null; } }

  // Posiciona o popover junto à âncora, dentro da área realmente visível.
  // No celular o teclado encolhe o visualViewport, então o cálculo é refeito quando ele abre.
  function posicionarPop() {
    if (!pop) return;
    const vv = window.visualViewport;
    const vx = vv ? vv.offsetLeft : 0, vy = vv ? vv.offsetTop : 0;
    const vw = vv ? vv.width : innerWidth, vh = vv ? vv.height : innerHeight;
    const pw = pop.offsetWidth, ph = pop.offsetHeight;
    const r = popAncora && popAncora.isConnected ? popAncora.getBoundingClientRect() : { top: vy + 8, bottom: vy + 8, left: vx + 8 };
    const minTop = vy + 8, maxTop = vy + vh - ph - 8;
    let top = r.bottom + 6;
    if (top > maxTop) top = r.top - ph - 6;
    top = Math.max(minTop, Math.min(top, maxTop));
    const left = Math.max(vx + 8, Math.min(r.left, vx + vw - pw - 8));
    pop.style.top = `${top}px`;
    pop.style.left = `${left}px`;
  }

  function abrirRotulo(l, ancora) {
    fecharPop(); fecharMenu();
    popAncora = ancora;
    const afetados = state.linhas.filter((x) => x.chaveNome === l.chaveNome).length;
    pop = document.createElement('div');
    pop.className = 'pop'; pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-label', `Rótulo de ${l.nome}`);
    pop.innerHTML = `
      <div class="pop-titulo" title="${esc(l.nome)}">${esc(l.nome)}</div>
      <input class="pop-input" type="text" maxlength="40" placeholder="Nome do rótulo" aria-label="Nome do rótulo" autocomplete="off" value="${esc(l.rotulo || '')}">
      <div class="pop-sug"></div>
      <p class="pop-nota">Vale para todos os lançamentos com este nome${afetados > 1 ? ` (${afetados} na planilha)` : ''}.</p>
      <div class="pop-botoes">
        ${l.rotulo ? '<button class="btn sec" type="button" data-p="remover">Remover</button>' : ''}
        <button class="btn" type="button" data-p="salvar">Salvar</button>
      </div>`;
    document.body.appendChild(pop);

    const input = $('.pop-input', pop);
    const sug = $('.pop-sug', pop);
    const pintarSugestoes = () => {
      const q = norm(input.value);
      const lista = rotulosExistentes().filter((r) => !q || r.key.includes(q)).slice(0, 12);
      sug.hidden = !lista.length;
      sug.innerHTML = lista.map((r) => `<button class="chip" type="button" data-s="${esc(r.texto)}">${esc(r.texto)}</button>`).join('');
    };
    pintarSugestoes();
    input.addEventListener('input', pintarSugestoes);

    pop.addEventListener('click', (e) => {
      const s = e.target.closest('[data-s]');
      if (s) { salvarRotulo(l, s.dataset.s); return; }
      const b = e.target.closest('[data-p]');
      if (!b) return;
      salvarRotulo(l, b.dataset.p === 'remover' ? '' : input.value);
    });
    pop.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); salvarRotulo(l, input.value); }
      else if (e.key === 'Escape') { e.stopPropagation(); fecharPop(); if (ancora.isConnected) ancora.focus(); }
    });

    posicionarPop();
    input.focus({ preventScroll: true }); input.select(); // preventScroll: o navegador não rola a página ao abrir o teclado
  }

  async function salvarRotulo(l, texto) {
    texto = texto.trim().replace(/\s+/g, ' ');
    if (texto) { const igual = rotulosExistentes().find((r) => r.key === norm(texto)); if (igual) texto = igual.texto; } // mantém a grafia já usada
    const antes = state.rotulos[l.chaveNome];
    fecharPop();
    if ((antes || '') === texto) return;
    if (texto) state.rotulos[l.chaveNome] = texto; else delete state.rotulos[l.chaveNome];
    renderTudo();
    try {
      await API.post('/api/rotulo', { chave: l.chaveNome, rotulo: texto });
    } catch (e) {
      if (antes) state.rotulos[l.chaveNome] = antes; else delete state.rotulos[l.chaveNome];
      renderTudo();
      toast(msgFalhaSalvar(e, 'Não foi possível salvar o rótulo. O servidor está no ar?'));
    }
  }

  async function alternarRecorrente(l) {
    if (l.restantes != null) return;
    const ligar = !state.recorrentes.has(l.chaveRec);
    if (ligar) state.recorrentes.add(l.chaveRec); else state.recorrentes.delete(l.chaveRec);
    renderTudo();
    try {
      await API.post('/api/recorrente', { chave: l.chaveRec, recorrente: ligar });
    } catch (e) {
      if (ligar) state.recorrentes.delete(l.chaveRec); else state.recorrentes.add(l.chaveRec);
      renderTudo();
      toast(msgFalhaSalvar(e, 'Não foi possível salvar. O servidor está no ar?'));
    }
  }

  /* ───────────── Avisos ───────────── */
  let tToast;
  function toast(msg) {
    const t = $('#toast');
    t.textContent = msg; t.hidden = false;
    clearTimeout(tToast); tToast = setTimeout(() => { t.hidden = true; }, 3600);
  }

  function mostrarErro(e) {
    const dicas = {
      servidor: 'Confira se o serviço no Render está no ar, se o endereço em <code>API_BASE</code> (app.js) está correto e se <code>ORIGEM_PERMITIDA</code> é exatamente o endereço desta página. No seu computador: rode <code>python servidor.py</code> e abra <code>http://localhost:5050</code>.',
      metadados: 'Confira as variáveis <code>R2_*</code> no Render e se o token do R2 tem permissão de leitura e escrita no bucket.',
      arquivo_credenciais: 'Coloque o JSON da conta de serviço na pasta do projeto como <code>credenciais.json</code> (ou defina <code>GOOGLE_CREDENTIALS</code>).',
      leitura: 'Confira o <code>PLANILHA_ID</code>, o nome da aba e se a planilha foi compartilhada com o e-mail da conta de serviço.',
    };
    $('#lancamentos').innerHTML = `<div class="erro">
      <strong>Não foi possível carregar os lançamentos.</strong>
      <p>${esc(e.message)}</p>
      <p>${dicas[e.codigo] || dicas.leitura}</p>
      <button class="btn" type="button" data-acao="tentar">Tentar de novo</button>
    </div>`;
    $('#kpis').innerHTML = ''; $('#pizza').innerHTML = ''; $('#rotulos').innerHTML = ''; $('#barras').innerHTML = '';
    renderTopo();
    document.body.classList.add('sem-dados');
  }

  function mostrarLogin(aviso) {
    $('#lancamentos').innerHTML = `<form class="erro" id="formLogin">
      <strong>Acesso ao painel</strong>
      <p>${esc(aviso || 'Informe o token de acesso para ver os lançamentos.')}</p>
      <div class="login-linha">
        <input id="campoToken" class="pop-input" type="password" autocomplete="current-password" placeholder="Token de acesso" aria-label="Token de acesso" required>
        <button class="btn" type="submit">Entrar</button>
      </div>
    </form>`;
    $('#kpis').innerHTML = ''; $('#pizza').innerHTML = ''; $('#rotulos').innerHTML = ''; $('#barras').innerHTML = '';
    renderTopo();
    document.body.classList.add('sem-dados');
    $('#campoToken').focus();
  }

  /* ───────────── Eventos ───────────── */
  $('#lancamentos').addEventListener('submit', (e) => {
    if (e.target.id !== 'formLogin') return;
    e.preventDefault();
    const t = $('#campoToken').value.trim();
    if (!t) return;
    Token.gravar(t);
    $('#lancamentos').innerHTML = '<p class="vazio">Carregando…</p>';
    carregar(true);
  });

  $('#ant').addEventListener('click', () => mover(-1));
  $('#prox').addEventListener('click', () => mover(1));
  $('#btnPeriodo').addEventListener('click', abrirMenu);
  $('#btnAtual').addEventListener('click', () => selecionar(state.padrao));
  $('#btnAtualizar').addEventListener('click', () => carregar(true));

  $('#lancamentos').addEventListener('click', (e) => {
    const b = e.target.closest('[data-acao]');
    if (!b) return;
    const acao = b.dataset.acao;
    if (acao === 'tentar') { carregar(true); return; }
    if (acao === 'alternar') {
      const g = b.closest('.grupo');
      const aberto = b.getAttribute('aria-expanded') !== 'true';
      b.setAttribute('aria-expanded', String(aberto));
      $('.detalhes', g).hidden = !aberto;
      if (aberto) state.recolhidos.delete(g.dataset.key); else state.recolhidos.add(g.dataset.key);
      return;
    }
    const l = state.lancs[Number(b.closest('.linha').dataset.i)];
    if (!l) return;
    if (acao === 'rotular') abrirRotulo(l, b);
    else if (acao === 'recorrente') alternarRecorrente(l);
  });

  // Barras: clicar ou Enter/Espaço troca de período
  $('#barras').addEventListener('click', (e) => { const g = e.target.closest('.barra'); if (g) selecionar(g.dataset.p); });
  $('#barras').addEventListener('keydown', (e) => {
    const g = e.target.closest('.barra');
    if (g && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); selecionar(g.dataset.p); setTimeout(() => $(`.barra[data-p="${g.dataset.p}"]`)?.focus(), 0); }
  });

  // Fechar popovers ao clicar fora / rolar
  document.addEventListener('click', (e) => {
    if (menuAberto && !e.target.closest('.periodo')) fecharMenu();
    if (pop && !e.target.closest('.pop') && !e.target.closest('[data-acao="rotular"]')) fecharPop();
  });
  // No celular, abrir o teclado dispara 'resize' e 'scroll'. Isso NÃO deve fechar o popover:
  // ele só é reposicionado. Mudança de largura (girar a tela) ou rolagem sem teclado ainda fecham.
  const telaToque = matchMedia('(pointer: coarse)');
  let larguraJanela = innerWidth;
  window.addEventListener('scroll', (e) => {
    if (!pop || pop.contains(e.target)) return;
    if (telaToque.matches && pop.contains(document.activeElement)) { posicionarPop(); return; }
    fecharPop();
  }, true);
  window.addEventListener('resize', () => {
    if (innerWidth !== larguraJanela) { larguraJanela = innerWidth; fecharPop(); } else posicionarPop();
  });
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', posicionarPop);
    window.visualViewport.addEventListener('scroll', posicionarPop);
  }

  // Setas ← → trocam de período
  document.addEventListener('keydown', (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || menuAberto || pop) return;
    if (e.target.closest && e.target.closest('.barra')) return;
    if (e.key === 'ArrowLeft') { mover(-1); }
    else if (e.key === 'ArrowRight') { mover(1); }
  });
  window.addEventListener('hashchange', () => { const id = location.hash.slice(1); if (id !== state.sel && state.periodos.includes(id)) selecionar(id); });

  // Dica flutuante e destaque cruzado pizza/legenda
  const tip = $('#tip');
  const posTip = (e) => {
    const w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = `${Math.min(e.clientX + 14, innerWidth - w - 8)}px`;
    tip.style.top = `${e.clientY + 16 + h > innerHeight ? e.clientY - h - 12 : e.clientY + 16}px`;
  };
  document.addEventListener('mouseover', (e) => {
    const t = e.target.closest('[data-tip]');
    if (t) { tip.innerHTML = t.dataset.tip; tip.hidden = false; posTip(e); }
    const k = e.target.closest('#pizza [data-k], #rotulos [data-k], #barras [data-k]');
    if (k) {
      const box = k.closest('#pizza, #rotulos, #barras');
      box.classList.add('dim');
      box.querySelectorAll(`[data-k="${CSS.escape(k.dataset.k)}"]`).forEach((n) => n.classList.add('ativo'));
    }
  });
  document.addEventListener('mousemove', (e) => { if (!tip.hidden) posTip(e); });
  document.addEventListener('mouseout', (e) => {
    if (e.target.closest('[data-tip]')) tip.hidden = true;
    const k = e.target.closest('#pizza [data-k], #rotulos [data-k], #barras [data-k]');
    if (k) {
      const box = k.closest('#pizza, #rotulos, #barras');
      box.classList.remove('dim');
      box.querySelectorAll('.ativo').forEach((n) => n.classList.remove('ativo'));
    }
  });

  renderTopo();
  carregar();
})();
