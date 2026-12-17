(() => {
  'use strict';
  const P = window.Painel;
  if (!P) return;   // app.js não carregou: nada a fazer
  const { $, esc, norm, moeda, moedaTxt, pct, nomePeriodo, periodoCurto, indiceMes, somaMeses, ICONE, svgI, logo, corDe, ordemCor, tipHTML, API, Token, toast, msgFalhaSalvar, state: base, dataBR, diaMes, hojeISO } = P;
  const nfCompacto = new Intl.NumberFormat('pt-BR', { notation: 'compact', maximumFractionDigits: 1 });
  const I = window.Indicadores;
  const { setaHTML, fmtPct, leit } = P;
  P.carregarConta = () => { if (!S.carregado) carregar(false, true); };   // carga de fundo: a renda média alimenta os cartões

  const ICO = {
    nuvem: svgI('<path d="M4 14.9A7 7 0 1 1 15.7 8h1.8a4.5 4.5 0 0 1 2.5 8.2"/><path d="M12 12v9"/><path d="m8 17 4 4 4-4"/>'),
    neutra: svgI('<circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/>'),
    cartao: svgI('<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20"/>'),
  };
  const COR_ENT = '#3aa86b', COR_SAI = '#e5564a';   // barras; o texto usa --entrada / --saida (mais escuros)
  const SEM_ROTULO = '#dde1e6';
  const DIAS = ['domingo', 'segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado'];

  /* ───────────── Estado ───────────── */
  const S = {
    movs: [], neutras: new Set(), contadas: new Set(), motivos: {}, nomesOk: false, saldos: [], faturas: [], desde: null,
    periodos: [], sel: null, padrao: null,
    tipo: 'todas', busca: '', conta: '',
    carregado: false, carregando: false, ativo: false, lista: [], openfinance: null,
  };

  /* ───────────── Carga ───────────── */
  async function carregar(forcar = false, silencioso = false) {
    if (S.carregando) return;
    S.carregando = true;
    const btn = $('#cBtnAtualizar');
    btn.classList.add('girando');
    try {
      const d = await API.buscar(`/api/conta/dados${forcar ? '?forcar=1' : ''}`);
      aplicar(d);
      S.carregado = true;
      preparar();
      publicar();
      render();
      if (forcar) toast('Movimentações atualizadas');
    } catch (e) {
      if (silencioso) { /* carga de fundo: a tela da conta mostra o erro quando for aberta */ }
      else if (e.codigo === 'nao_autorizado') { Token.limpar(); mostrar('cartoes'); toast('Acesso expirado. Informe o token de novo.'); }
      else if (!S.carregado) mostrarErro(e);
      else toast(e.message);
    } finally {
      S.carregando = false;
      btn.classList.remove('girando');
    }
  }

  function aplicar(d) {
    S.movs = d.movimentos.map((m) => ({ ...m, periodo: m.data.slice(0, 7), chaveNome: norm(m.nome) }));
    S.neutras = new Set(d.neutras || []);
    S.contadas = new Set(d.contadas || []);
    S.motivos = d.motivos_neutra || {};
    S.nomesOk = Boolean(d.nomes_configurados);
    S.saldos = d.saldos || [];
    S.faturas = d.faturas || [];
    S.desde = d.conta_desde || null;
    S.openfinance = d.openfinance || null;
    if (d.rotulos) base.rotulos = d.rotulos;   // os rótulos são os mesmos dos cartões
    const mesHoje = hojeISO().slice(0, 7);
    S.periodos = [...new Set([...S.movs.map((m) => m.periodo), mesHoje])].sort();
    S.padrao = mesHoje;
    if (!S.sel || !S.periodos.includes(S.sel)) S.sel = hashPeriodo() || S.padrao;
  }

  const hashPeriodo = () => { const m = /^#conta-(\d{4}-\d{2})$/.exec(location.hash); return m && S.periodos.includes(m[1]) ? m[1] : null; };

  /* ───────────── Derivados ───────────── */
  // pagamento de fatura identificado: id da movimentação → fatura
  const pagamentos = () => {
    const m = new Map();
    for (const f of S.faturas) if (f.pago) m.set(f.pago.mov_id, f);
    return m;
  };

  function preparar() {
    const pg = pagamentos();
    for (const m of S.movs) {
      m.auto = m.auto_neutra || null;
      m.neutra = S.neutras.has(m.id) || (Boolean(m.auto) && !S.contadas.has(m.id));
      m.fatura = pg.get(m.id) || null;
      m.rotulo = base.rotulos[m.chaveNome] || null;
      m.conta_ = `${m.banco}|${m.conta}`;
    }
  }
  const conta = (m) => !m.neutra;   // entra nos totais e gráficos? (pagamento de fatura sempre entra; neutras não)

  function doPeriodo(id) { return S.movs.filter((m) => m.periodo === id); }

  function filtrar(lista) {
    const q = norm(S.busca);
    return lista.filter((m) => (S.tipo === 'todas' || (S.tipo === 'entradas') === (m.valor > 0))
      && (!S.conta || m.conta_ === S.conta)
      && (!q || norm(m.nome).includes(q) || (m.rotulo && norm(m.rotulo).includes(q))));
  }

  const soma = (lista) => {
    let ent = 0, sai = 0;
    for (const m of lista) { if (!conta(m)) continue; if (m.valor > 0) ent += m.valor; else sai -= m.valor; }
    return { ent: Math.round(ent * 100) / 100, sai: Math.round(sai * 100) / 100 };
  };

  /* ───────────── Renderização ───────────── */
  function render() {
    if (!S.ativo) return;
    document.body.classList.remove('sem-dados');
    preparar();
    renderTopo();
    renderFiltros();
    renderLista();
    renderKpis();
    renderLeituras();
    renderRotulos();
    renderBarras();
    renderSaldos();
  }

  function renderTopo() {
    const i = S.periodos.indexOf(S.sel);
    $('#cTxtPeriodo').textContent = S.sel ? nomePeriodo(S.sel) : '—';
    $('#cAnt').innerHTML = ICONE.esq; $('#cProx').innerHTML = ICONE.dir; $('#cSeta').innerHTML = ICONE.baixo;
    $('#cBtnAtualizar').innerHTML = ICONE.atualizar;
    $('#cBtnSync').innerHTML = ICO.nuvem;
    $('#cBtnSync').hidden = !(S.openfinance && S.openfinance.ativo);
    $('#cAnt').disabled = i <= 0;
    $('#cProx').disabled = i < 0 || i >= S.periodos.length - 1;
    $('#cBtnAtual').hidden = !S.sel || S.sel === S.padrao;
  }

  function renderFiltros() {
    $('#cFiltros').hidden = !S.movs.length;
    const contas = [...new Map(S.movs.map((m) => [m.conta_, `${m.banco} · ${m.conta || 'Conta'}`])).entries()];
    const sel = $('#cConta');
    sel.hidden = contas.length < 2;
    if (!sel.hidden) {
      sel.innerHTML = `<option value="">Todas as contas</option>${contas.map(([k, t]) => `<option value="${esc(k)}"${k === S.conta ? ' selected' : ''}>${esc(t)}</option>`).join('')}`;
    }
  }

  const autoAtiva = (m) => Boolean(m.auto) && !S.neutras.has(m.id);   // neutra só por ser transferência entre contas suas
  const brl = (v) => `${v < 0 ? '−' : ''}${moedaTxt(Math.abs(v))}`;
  const valorHTML = (v) => `${v < 0 ? '<span class="sin">−</span>' : ''}${moeda(Math.abs(v))}`;

  function linhaHTML(m) {
    const cls = m.valor > 0 ? 'ent' : 'sai';
    const chips = [
      m.fatura ? `<span class="chip fixo fatura" title="Pagamento da fatura ${esc(m.fatura.banco)} com vencimento em ${dataBR(m.fatura.vencimento)}">${ICO.cartao}Fatura ${esc(m.fatura.banco)}</span>` : '',
      m.neutra ? `<span class="chip fixo neutra" title="${esc(autoAtiva(m) ? S.motivos[m.auto] || 'Transferência entre suas contas' : 'Marcada por você: não entra nos totais')}">${autoAtiva(m) ? 'entre suas contas' : 'neutra'}</span>` : '',
      m.rotulo ? `<button class="chip" type="button" data-acao="rotular" title="Editar rótulo">${esc(m.rotulo)}</button>` : '',
    ].join('');
    return `<div class="linha conta-linha${m.neutra ? ' esmaecida' : ''}" role="listitem" data-id="${esc(m.id)}">
      <div class="nome">
        <span class="txt" title="${esc(m.nome)}">${esc(m.nome)}</span>
        ${chips}
        <span class="acoes">
          ${m.rotulo ? '' : `<button class="ib" type="button" data-acao="rotular" aria-label="Definir rótulo de ${esc(m.nome)}" title="Definir rótulo">${ICONE.etiqueta}</button>`}
          <button class="ib${m.neutra ? ' on' : ''}" type="button" data-acao="neutra" aria-pressed="${m.neutra}" aria-label="Neutra: ${esc(m.nome)}" title="${m.neutra ? 'Neutra: não entra nos totais (clique para contar)' : 'Marcar como neutra (não entra nos totais)'}">${ICO.neutra}</button>
        </span>
      </div>
      <div class="valor ${cls}">${valorHTML(m.valor)}</div>
      <div class="rest">${esc(m.forma || '')}</div>
      <div class="inst">${logo(m.banco)}</div>
    </div>`;
  }

  function rotuloDia(iso) {
    const [a, mes, d] = iso.split('-').map(Number);
    const dow = DIAS[new Date(a, mes - 1, d).getDay()];
    const hoje = hojeISO();
    const ontem = new Date(); ontem.setDate(ontem.getDate() - 1);
    const o = `${ontem.getFullYear()}-${String(ontem.getMonth() + 1).padStart(2, '0')}-${String(ontem.getDate()).padStart(2, '0')}`;
    const pre = iso === hoje ? 'Hoje' : iso === o ? 'Ontem' : dow;
    return `${pre}, ${String(d).padStart(2, '0')}/${String(mes).padStart(2, '0')}`;
  }

  function renderLista() {
    const el = $('#cLista');
    const aviso = $('#cAviso');
    aviso.hidden = true;
    S.lista = [];
    if (!S.movs.length) {
      const pode = S.openfinance && S.openfinance.ativo;
      el.innerHTML = `<div class="vazio-conta"><p class="vazio">Ainda não há movimentações da conta.</p>${pode
        ? '<button class="btn" type="button" data-acao="sincronizar">Sincronizar com o Open Finance</button>'
        : '<p class="vazio">O Open Finance não está configurado neste servidor (PLUGGY_CLIENT_ID, PLUGGY_CLIENT_SECRET e PLUGGY_ITEM_IDS).</p>'}</div>`;
      return;
    }
    const doMes = doPeriodo(S.sel);
    const neutras = doMes.filter((m) => m.neutra);
    const avisos = [];
    if (neutras.length) avisos.push(`${neutras.length} ${neutras.length === 1 ? 'movimentação neutra' : 'movimentações neutras'} (transferências entre suas contas, por exemplo) ficaram fora dos totais.`);
    if (!S.nomesOk) avisos.push('Para reconhecer também transferências de e para contas suas que não estão conectadas, defina CONTA_MEUS_NOMES no servidor.');
    if (avisos.length) { aviso.textContent = avisos.join(' '); aviso.hidden = false; }
    const lista = filtrar(doMes).sort((a, b) => b.data.localeCompare(a.data) || a.valor - b.valor || a.nome.localeCompare(b.nome, 'pt-BR'));
    S.lista = lista;
    if (!lista.length) { el.innerHTML = `<p class="vazio">${doMes.length ? 'Nenhuma movimentação com esses filtros.' : 'Nenhuma movimentação neste período.'}</p>`; return; }
    let html = '', dia = null;
    for (const m of lista) {
      if (m.data !== dia) {
        dia = m.data;
        const t = soma(lista.filter((x) => x.data === dia));
        const liq = Math.round((t.ent - t.sai) * 100) / 100;
        html += `<div class="dia" role="presentation"><span>${rotuloDia(dia)}</span><span class="dia-liq ${liq > 0 ? 'ent' : liq < 0 ? 'sai' : ''}">${liq === 0 ? '' : valorHTML(liq)}</span></div>`;
      }
      html += linhaHTML(m);
    }
    el.innerHTML = html;
  }

  /* ───────────── Indicadores: estatística e previsão ───────────── */
  // Referência de toda seta: a MÉDIA DOS ATÉ 3 MESES COMPLETOS ANTERIORES. No mês em andamento, compara-se o acumulado até hoje
  // com o acumulado dos meses de referência até o mesmo dia (mês parcial contra mês inteiro mostraria uma queda que não existe).
  const mesHoje = () => hojeISO().slice(0, 7);
  const round2 = (x) => Math.round(x * 100) / 100;
  const corteDe = () => (S.sel === mesHoje() ? Number(hojeISO().slice(8, 10)) : null);
  const ateCorte = (corte) => (m) => !corte || Number(m.data.slice(8, 10)) <= corte;

  // O histórico da aba cobre o mês inteiro? (o primeiro mês sincronizado costuma vir pela metade)
  function mesCompleto(p) {
    if (p >= mesHoje()) return false;
    if (!S.desde) return true;
    const mesDesde = S.desde.slice(0, 7);
    return p > mesDesde || (p === mesDesde && Number(S.desde.slice(8, 10)) <= 3);
  }
  const referencias = () => S.periodos.filter((p) => p < S.sel && mesCompleto(p)).slice(-3);
  const somaP = (p, corte = null) => soma(filtrar(doPeriodo(p)).filter(ateCorte(corte)));
  const completosAte = () => S.periodos.filter((p) => mesCompleto(p) && p <= S.sel);

  // Renda média (3 últimos meses completos, sem neutras): alimenta o "peso na renda" da tela dos cartões.
  function publicar() {
    const compl = S.periodos.filter(mesCompleto).slice(-3);
    const ents = compl.map((p) => S.movs.filter((m) => m.periodo === p && !m.neutra && m.valor > 0).reduce((s, m) => s + m.valor, 0));
    P.conta = { rendaMedia: ents.length ? I.media(ents) : null, n: ents.length };
    document.dispatchEvent(new CustomEvent('conta:dados'));
  }

  function renderKpis() {
    const corte = corteDe(), refs = referencias();
    const t = somaP(S.sel, corte);
    const rs = refs.map((p) => somaP(p, corte));
    const sal = (x) => round2(x.ent - x.sai);
    const liq = sal(t);
    const qtd = filtrar(doPeriodo(S.sel)).filter(ateCorte(corte)).length;
    const seta = (v, o) => setaHTML(v, { corte, ...o });

    const cob = t.sai > 0 ? t.ent / t.sai : null;
    const vCob = cob == null ? null : I.variacaoPontos(cob, rs.filter((x) => x.sai > 0).map((x) => x.ent / x.sai));
    const poup = t.ent > 0 ? (t.ent - t.sai) / t.ent : null;

    const vols = I.volatilidades(completosAte().map((p) => somaP(p).sai));
    const vol = vols.length ? vols[vols.length - 1] : null;
    const vVol = vol ? setaHTML(I.variacaoPontos(vol.pct, vols.slice(-4, -1).filter(Boolean).map((x) => x.pct)), { pol: 'gasto', modo: 'pp' }) : '';
    const tipVol = vol ? ` data-tip="${esc(`<strong>Volatilidade das saídas</strong><span>Média de quanto as saídas mudam de um mês completo para o outro (em módulo), nas últimas 3 variações. Base atual: ${vol.n} ${vol.n === 1 ? 'variação' : 'variações'}${vol.n < 3 ? ' (poucos dados)' : ''}.</span>`)}"` : '';
    const tipCob = ` data-tip="${esc('<strong>Entradas ÷ saídas</strong><span>Acima de 100%, as entradas cobrem as saídas do período.</span>')}"`;

    $('#cKpis').innerHTML = `
      <div class="kpi largo"><div class="num ${liq > 0 ? 'ent' : liq < 0 ? 'sai' : ''}">${valorHTML(liq)}</div>
        <div class="leg">Saldo do período · ${qtd} ${qtd === 1 ? 'movimentação' : 'movimentações'} ${seta(I.variacao(liq, rs.map(sal)), { pol: 'ganho', modo: 'abs' })}</div></div>
      <div class="kpi"><div class="num peq ent">${moeda(t.ent)}</div><div class="leg">Entradas ${seta(I.variacao(t.ent, rs.map((x) => x.ent)), { pol: 'ganho' })}</div></div>
      <div class="kpi"><div class="num peq sai">${moeda(t.sai)}</div><div class="leg">Saídas ${seta(I.variacao(t.sai, rs.map((x) => x.sai)), { pol: 'gasto' })}</div></div>
      <div class="kpi"><div class="num peq">${cob == null ? '—' : fmtPct(cob)}</div><div class="leg"><span${tipCob}>Entradas ÷ saídas</span> ${cob == null ? '' : seta(vCob, { pol: 'ganho', modo: 'pp' })}</div>
        ${poup == null ? '' : `<div class="leg">${poup >= 0 ? `poupança de ${fmtPct(poup)} da renda` : `gasto ${fmtPct(-poup)} acima da renda`}</div>`}</div>
      <div class="kpi"><div class="num peq">${vol ? fmtPct(vol.pct) : '—'}</div><div class="leg"><span${tipVol}>Volatilidade${vol ? ` ${I.classeVolatilidade(vol.pct)}` : ''}</span> ${vVol}</div></div>`;
  }

  // Leituras que cruzam variáveis: projeção do fechamento, peso dos cartões, o que mais mudou e a tendência do saldo.
  function renderLeituras() {
    const bloco = $('#cBlocoLeituras'), el = $('#cLeituras');
    const corte = corteDe(), refs = referencias();
    const lista = filtrar(doPeriodo(S.sel)).filter(ateCorte(corte));
    const t = soma(lista);
    const itens = [];

    if (corte && refs.length) {   // mês em andamento: acumulado + o que costuma acontecer depois de hoje
      const restos = refs.map((p) => { const cheio = somaP(p), parc = somaP(p, corte); return { ent: cheio.ent - parc.ent, sai: cheio.sai - parc.sai }; });
      const pe = I.projecaoMes(t.ent, restos.map((r) => r.ent)), ps = I.projecaoMes(t.sai, restos.map((r) => r.sai));
      if (pe && ps) {
        const saldo = round2(pe.previsto - ps.previsto);
        const dp = pe.desvio != null && ps.desvio != null ? Math.hypot(pe.desvio, ps.desvio) : null;
        const faixa = dp != null ? `faixa de ${brl(saldo - dp)} a ${brl(saldo + dp)} (±1 desvio padrão)` : `sem faixa: só ${pe.n} ${pe.n === 1 ? 'mês' : 'meses'} de histórico (a faixa precisa de 3)`;
        itens.push(leit('Fechamento projetado do mês', `<span class="${saldo >= 0 ? 't-bom' : 't-ruim'}">${brl(saldo)}</span>`,
          `Entradas ≈ ${moedaTxt(pe.previsto)} e saídas ≈ ${moedaTxt(ps.previsto)}: o que já ocorreu mais o que costuma acontecer depois do dia ${corte} nos ${pe.n} ${pe.n === 1 ? 'mês anterior' : 'meses anteriores'}; ${faixa}.`));
      }
    }

    const pagas = lista.filter((m) => m.fatura && !m.neutra);
    if (pagas.length) {
      const f = pagas.reduce((s, m) => s - m.valor, 0);
      itens.push(leit('Peso dos cartões', `${t.sai > 0 ? fmtPct(f / t.sai) : '—'}<small> das saídas</small>`,
        `${moedaTxt(f)} em ${pagas.length} ${pagas.length === 1 ? 'fatura paga' : 'faturas pagas'}${t.ent > 0 ? `, ${fmtPct(f / t.ent)} das entradas` : ''}.`));
    }

    if (refs.length) {   // o que explica a variação das saídas frente à média
      const cat = (m) => (m.fatura ? 'Faturas de cartão' : m.rotulo || 'Sem rótulo');
      const porCat = (p) => {
        const o = {};
        for (const m of filtrar(doPeriodo(p)).filter(ateCorte(corte))) { if (m.neutra || m.valor >= 0) continue; const k = cat(m); o[k] = (o[k] || 0) - m.valor; }
        return o;
      };
      const c = I.contribuicoes(porCat(S.sel), refs.map(porCat));
      const fmtD = (x) => `${esc(x.chave)} <span class="${x.delta > 0 ? 't-ruim' : 't-bom'}">${x.delta > 0 ? '+' : '−'}${moedaTxt(Math.abs(x.delta))}</span>`;
      const sobe = c.find((x) => x.delta > 0), desce = c.find((x) => x.delta < 0);
      const sufixo = corte ? ` (até o dia ${corte})` : '';
      if (sobe) itens.push(leit('Saída que mais subiu frente à média', fmtD(sobe), `média de ${moedaTxt(sobe.ref)} nos meses anteriores${sufixo}; agora ${moedaTxt(sobe.atual)}.`));
      if (desce) itens.push(leit('Saída que mais caiu frente à média', fmtD(desce), `média de ${moedaTxt(desce.ref)} nos meses anteriores${sufixo}; agora ${moedaTxt(desce.atual)}.`));
    }

    const tr = I.tendencia(completosAte().map((p) => { const x = somaP(p); return x.ent - x.sai; }));
    if (tr) {
      itens.push(leit('Tendência do saldo mensal', `<span class="${tr.inclinacao >= 0 ? 't-bom' : 't-ruim'}">${tr.inclinacao >= 0 ? '+' : '−'}${moedaTxt(Math.abs(tr.inclinacao))}</span><small> por mês</small>`,
        `nos últimos ${tr.n} meses completos (ajuste R² ${tr.r2.toLocaleString('pt-BR', { maximumFractionDigits: 2 })}); mantida a tendência, o próximo saldo mensal fica perto de ${brl(tr.proximo)}.`));
    }

    bloco.hidden = !itens.length;
    el.innerHTML = itens.join('') + (itens.length ? '<p class="nota-barras">As setas comparam com a média dos 3 meses completos anteriores. No mês em andamento, comparam o acumulado até o mesmo dia.</p>' : '');
  }

  /* ── Barras horizontais por rótulo (saídas, ou entradas se o filtro for "Entradas") ── */
  function renderRotulos() {
    const entradas = S.tipo === 'entradas';
    $('#t-c-rotulos').textContent = entradas ? 'Entradas por rótulo' : 'Saídas por rótulo';
    const el = $('#cRotulos');
    const mapa = new Map();
    for (const m of filtrar(doPeriodo(S.sel))) {
      if (!conta(m) || (m.valor > 0) !== entradas) continue;
      const k = m.rotulo ? norm(m.rotulo) : null;
      let e = mapa.get(k);
      if (!e) { e = { key: k, texto: m.rotulo || 'Sem rótulo', valor: 0 }; mapa.set(k, e); }
      e.valor += Math.abs(m.valor);
    }
    const dados = [...mapa.values()].sort((a, b) => (a.key == null) - (b.key == null) || b.valor - a.valor);
    const total = dados.reduce((s, d) => s + d.valor, 0);
    if (!total) { el.innerHTML = '<p class="vazio-graf">Sem valores neste período.</p>'; return; }
    const max = Math.max(...dados.map((d) => d.valor));
    el.innerHTML = `<div class="hbarras" role="list" aria-label="${entradas ? 'Entradas' : 'Saídas'} por rótulo, total de ${moedaTxt(total)}">${dados.map((d) => `
      <div class="hb-linha" role="listitem" data-tip="${tipHTML(d.texto, d.valor, d.valor / total)}">
        <div class="hb-barra" style="--f:${(d.valor / max).toFixed(4)};background:${d.key == null ? SEM_ROTULO : corDe(d.key)}"><span class="hb-rot">${esc(d.texto)}</span></div>
        <span class="hb-val">${moedaTxt(d.valor)}</span>
      </div>`).join('')}</div>`;
  }

  /* ── Entradas e saídas por período (duas barras por mês) ── */
  function renderBarras() {
    const el = $('#cBarras');
    const N = 6;
    const idx = Math.max(0, S.periodos.indexOf(S.sel));
    const ini = Math.max(0, Math.min(idx - 2, S.periodos.length - N));
    const janela = S.periodos.slice(ini, ini + N);
    if (!janela.length || !S.movs.length) { el.innerHTML = '<p class="vazio-graf">Sem valores ainda.</p>'; return; }
    const colunas = janela.map((id) => ({ id, ...soma(doPeriodo(id)) }));
    const W = 440, H = 214, topo = 26, base_ = 30;
    const util = H - topo - base_, yBase = H - base_;
    const max = Math.max(1, ...colunas.flatMap((c) => [c.ent, c.sai]));
    const banda = W / colunas.length, larg = Math.min(22, banda * 0.3);
    let corpo = '';
    colunas.forEach((c, i) => {
      const cx = banda * i + banda / 2, sel = c.id === S.sel;
      const barra = (valor, x, cor, rot) => {
        const h = valor > 0 ? Math.max(2, (valor / max) * util) : 0;
        return h ? `<rect x="${x.toFixed(2)}" y="${(yBase - h).toFixed(2)}" width="${larg.toFixed(2)}" height="${h.toFixed(2)}" rx="4" fill="${cor}" data-tip="${tipHTML(`${rot} · ${periodoCurto(c.id)}`, valor)}"/>` : '';
      };
      const liq = c.ent - c.sai;
      corpo += `<g class="barra${sel ? ' sel' : ''}" tabindex="0" role="button" data-p="${c.id}" aria-label="${esc(`${nomePeriodo(c.id)}: entradas ${moedaTxt(c.ent)}, saídas ${moedaTxt(c.sai)}`)}"${sel ? ' aria-current="true"' : ''}>
        <rect class="banda foco" x="${(banda * i + 3).toFixed(2)}" y="2" width="${(banda - 6).toFixed(2)}" height="${H - 4}" rx="8"/>
        ${barra(c.ent, cx - larg - 1.5, COR_ENT, 'Entradas')}${barra(c.sai, cx + 1.5, COR_SAI, 'Saídas')}
        <text x="${cx.toFixed(2)}" y="${(yBase - Math.max(c.ent, c.sai) / max * util - 7).toFixed(2)}" text-anchor="middle" font-size="11" fill="${sel ? '#141414' : '#6b7280'}" font-weight="${sel ? 600 : 400}">${c.ent || c.sai ? (liq >= 0 ? '+' : '−') + nfCompacto.format(Math.abs(liq)) : ''}</text>
        <text x="${cx.toFixed(2)}" y="${H - 9}" text-anchor="middle" font-size="11.5" fill="${sel ? '#141414' : '#6b7280'}" font-weight="${sel ? 600 : 400}">${periodoCurto(c.id)}</text>
      </g>`;
    });
    el.innerHTML = `<svg class="barras-svg" viewBox="0 0 ${W} ${H}" role="group" aria-label="Entradas e saídas por período">${corpo}
        <line x1="0" x2="${W}" y1="${yBase + 0.5}" y2="${yBase + 0.5}" stroke="#dde1e6" stroke-width="1"/></svg>
      <p class="nota-barras"><span class="ponto-leg" style="background:${COR_ENT}"></span>Entradas <span class="ponto-leg" style="background:${COR_SAI}"></span>Saídas · o número no topo é o saldo do mês.</p>`;
  }

  /* ── Saldo nas contas (do último Sincronizar) ── */
  function renderSaldos() {
    const el = $('#cSaldos');
    if (!S.saldos.length) { el.innerHTML = '<p class="vazio-graf">Aparece depois da primeira sincronização.</p>'; return; }
    const total = S.saldos.reduce((s, c) => s + c.saldo_centavos, 0) / 100;
    const quando = S.saldos.map((c) => c.em).sort().pop();
    el.innerHTML = `<div class="saldos">${S.saldos.slice().sort((a, b) => a.banco.localeCompare(b.banco, 'pt-BR') || a.conta.localeCompare(b.conta, 'pt-BR')).map((c) => `
      <div class="saldo-lin">${logo(c.banco)}<span class="saldo-nome" title="${esc(c.conta)}">${esc(c.banco)} · ${esc(c.conta)}</span><span class="saldo-val ${c.saldo_centavos < 0 ? 'sai' : ''}">${valorHTML(c.saldo_centavos / 100)}</span></div>`).join('')}
      ${S.saldos.length > 1 ? `<div class="saldo-lin total"><span></span><span class="saldo-nome">Total</span><span class="saldo-val ${total < 0 ? 'sai' : ''}">${valorHTML(total)}</span></div>` : ''}
    </div>
    <p class="nota-barras">Atualizado em ${dataBR(quando)} às ${quando.slice(11, 16)}, na última sincronização.</p>`;
  }

  function mostrarErro(e) {
    const dicas = {
      servidor: 'Confira se o serviço no Render está no ar e se <code>API_BASE</code> (app.js) está correto.',
      metadados: 'Confira as variáveis <code>R2_*</code> no Render e as permissões do token do R2.',
      arquivo_credenciais: 'Coloque o JSON da conta de serviço na pasta do projeto como <code>credenciais.json</code> (ou defina <code>GOOGLE_CREDENTIALS</code>).',
      leitura: 'Confira o <code>PLANILHA_ID</code>, o nome da aba <code>ABA_CONTA</code> e se a planilha foi compartilhada com o e-mail da conta de serviço.',
    };
    $('#cLista').innerHTML = `<div class="erro"><strong>Não foi possível carregar as movimentações.</strong><p>${esc(e.message)}</p><p>${dicas[e.codigo] || dicas.leitura}</p>
      <button class="btn" type="button" data-acao="tentar">Tentar de novo</button></div>`;
    $('#cKpis').innerHTML = ''; $('#cRotulos').innerHTML = ''; $('#cBarras').innerHTML = ''; $('#cSaldos').innerHTML = '';
    $('#cFiltros').hidden = true;
  }

  /* ───────────── Troca de tela ───────────── */
  function mostrar(tela) {
    const conta_ = tela === 'conta';
    S.ativo = conta_;
    document.body.dataset.tela = tela;
    $('#telaCartoes').hidden = conta_;
    $('#telaConta').hidden = !conta_;
    document.querySelectorAll('.aba').forEach((b) => { if (b.dataset.tela === tela) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); });
    P.fecharPop(); P.fecharMenu(); fecharMenuConta();
    if (conta_) {
      history.replaceState(null, '', `#conta${S.sel ? `-${S.sel}` : ''}`);
      if (!S.carregado) carregar(); else render();
    } else {
      history.replaceState(null, '', base.sel ? `#${base.sel}` : location.pathname + location.search);
    }
    window.scrollTo(0, 0);
  }
  document.addEventListener('click', (e) => { const a = e.target.closest('.aba'); if (a && a.dataset.tela !== document.body.dataset.tela) mostrar(a.dataset.tela); });

  /* ───────────── Período ───────────── */
  function selecionar(id) {
    if (!S.periodos.includes(id)) return;
    S.sel = id;
    history.replaceState(null, '', `#conta-${id}`);
    P.fecharPop();
    render();
  }
  const mover = (d) => { const i = S.periodos.indexOf(S.sel) + d; if (i >= 0 && i < S.periodos.length) selecionar(S.periodos[i]); };

  let menu = null;
  function fecharMenuConta() { if (menu) { menu.remove(); menu = null; $('#cBtnPeriodo').setAttribute('aria-expanded', 'false'); } }
  function abrirMenuConta() {
    if (menu) { fecharMenuConta(); return; }
    P.fecharPop();
    const m = document.createElement('div');
    m.className = 'menu'; m.setAttribute('role', 'listbox'); m.setAttribute('aria-label', 'Períodos');
    m.innerHTML = [...S.periodos].reverse().map((id) => `<button class="op" type="button" role="option" data-p="${id}" aria-selected="${id === S.sel}"><span>${nomePeriodo(id)}</span>${id === S.padrao ? '<small>atual</small>' : ''}</button>`).join('');
    $('#telaConta .periodo').appendChild(m);
    menu = m;
    $('#cBtnPeriodo').setAttribute('aria-expanded', 'true');
    const sel = $('[aria-selected="true"]', m);
    if (sel) { m.scrollTop = sel.offsetTop - m.clientHeight / 2 + sel.clientHeight / 2; sel.focus({ preventScroll: true }); }
    m.addEventListener('click', (e) => { const b = e.target.closest('.op'); if (b) { fecharMenuConta(); selecionar(b.dataset.p); $('#cBtnPeriodo').focus(); } });
    m.addEventListener('keydown', (e) => {
      const ops = [...m.querySelectorAll('.op')], i = ops.indexOf(document.activeElement);
      if (e.key === 'ArrowDown') { e.preventDefault(); ops[Math.min(i + 1, ops.length - 1)].focus(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); ops[Math.max(i - 1, 0)].focus(); }
      else if (e.key === 'Escape') { e.stopPropagation(); fecharMenuConta(); $('#cBtnPeriodo').focus(); }
    });
  }

  /* ───────────── Ações na lista ───────────── */
  // Neutra liga/desliga à mão; o que o servidor neutralizou sozinho (transferência entre contas suas) pode ser mandado contar.
  async function alternarNeutra(m) {
    const ligar = !m.neutra;
    const antesN = new Set(S.neutras), antesC = new Set(S.contadas);
    if (ligar) { S.neutras.add(m.id); S.contadas.delete(m.id); } else { S.neutras.delete(m.id); S.contadas.add(m.id); }
    preparar(); publicar();
    render();
    try { await API.post('/api/conta/neutra', { id: m.id, neutra: ligar }); }
    catch (e) {
      S.neutras = antesN; S.contadas = antesC;
      preparar(); publicar();
      render();
      toast(msgFalhaSalvar(e, 'Não foi possível salvar. O servidor está no ar?'));
    }
  }

  $('#cLista').addEventListener('click', (e) => {
    const b = e.target.closest('[data-acao]');
    if (!b) return;
    const acao = b.dataset.acao;
    if (acao === 'tentar') { carregar(true); return; }
    if (acao === 'sincronizar') { abrirSync(); return; }
    const m = S.movs.find((x) => x.id === b.closest('.linha')?.dataset.id);
    if (!m) return;
    if (acao === 'rotular') P.abrirRotulo(m, b);
    else if (acao === 'neutra') alternarNeutra(m);
  });

  /* ───────────── Filtros ───────────── */
  $('#cFiltros').addEventListener('click', (e) => {
    const b = e.target.closest('[data-tipo]');
    if (!b) return;
    S.tipo = b.dataset.tipo;
    document.querySelectorAll('#cFiltros [data-tipo]').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
    render();
  });
  $('#cBusca').addEventListener('input', (e) => { S.busca = e.target.value; renderLista(); renderKpis(); renderLeituras(); renderRotulos(); });
  $('#cConta').addEventListener('change', (e) => { S.conta = e.target.value; render(); });

  /* ───────────── Sincronização com o Open Finance ───────────── */
  const dlg = $('#cSync');
  $('#cSyncFechar').innerHTML = ICONE.fechar;
  function abrirSync() { P.fecharPop(); fecharMenuConta(); if (!dlg.open) dlg.showModal(); }

  function resultadoHTML(r) {
    const msgs = [];
    msgs.push(`<p class="imp-msg ${r.novas ? 'imp-certo' : ''}">${r.novas ? `${r.novas} ${r.novas === 1 ? 'movimentação nova gravada' : 'movimentações novas gravadas'}` : 'Nenhuma movimentação nova'} (de ${dataBR(r.de)} a ${dataBR(r.ate)}).</p>`);
    if (r.conciliadas) msgs.push(`<p class="imp-msg imp-certo">${ICONE.check}${r.conciliadas === 1 ? '1 fatura marcada como paga' : `${r.conciliadas} faturas marcadas como pagas`}.</p>`);
    if (r.aviso) msgs.push(`<p class="imp-msg imp-erro">${esc(r.aviso)}</p>`);
    return `<article class="imp-item">${msgs.join('')}</article>${bancosHTML(r.resultados)}`;
  }

  function bancosHTML(resultados) {
    return (resultados || []).map((x) => `<article class="imp-item"><div class="imp-resumo">${x.banco ? logo(x.banco) : ''}<strong>${esc(x.titulo)}</strong>
      <span class="imp-total">${x.status === 'ok' ? `${x.novas || 0} novas · ${x.lidas || 0} lidas` : ''}</span></div>
      ${x.status === 'ok' ? '' : `<p class="imp-msg ${x.status === 'sem_conta' ? '' : 'imp-erro'}">${esc(x.mensagem || 'Não foi possível consultar este banco.')}</p>`}</article>`).join('');
  }

  async function sincronizar() {
    const botao = $('#cSyncGo'), res = $('#cSyncRes');
    const dias = $('#cSyncDias').value;
    botao.disabled = true; botao.textContent = 'Sincronizando…';
    res.innerHTML = '<article class="imp-item"><p class="imp-msg"><span class="imp-spin"></span>Consultando os bancos… pode levar alguns instantes.</p></article>';
    try {
      const r = await API.enviar('/api/conta/sincronizar', dias ? { dias: Number(dias) } : {});
      res.innerHTML = resultadoHTML(r);
      await carregar(true);
      P.recarregarCartoes();   // a tela dos cartões passa a mostrar as faturas pagas
    } catch (e) {
      if (e.codigo === 'nao_autorizado') { Token.limpar(); dlg.close(); mostrar('cartoes'); toast('Acesso expirado. Informe o token de novo.'); }
      else res.innerHTML = `<article class="imp-item"><p class="imp-msg imp-erro">${esc(e.message)}</p></article>${bancosHTML(e.dados && e.dados.resultados)}`;
    } finally {
      botao.disabled = false; botao.textContent = 'Sincronizar';
    }
  }
  $('#cBtnSync').addEventListener('click', abrirSync);
  $('#cSyncGo').addEventListener('click', sincronizar);
  $('#cSyncFechar').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });

  /* ───────────── Eventos gerais ───────────── */
  $('#cAnt').addEventListener('click', () => mover(-1));
  $('#cProx').addEventListener('click', () => mover(1));
  $('#cBtnPeriodo').addEventListener('click', abrirMenuConta);
  $('#cBtnAtual').addEventListener('click', () => selecionar(S.padrao));
  $('#cBtnAtualizar').addEventListener('click', () => carregar(true));
  $('#cBarras').addEventListener('click', (e) => { const g = e.target.closest('.barra'); if (g) selecionar(g.dataset.p); });
  $('#cBarras').addEventListener('keydown', (e) => {
    const g = e.target.closest('.barra');
    if (g && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); selecionar(g.dataset.p); setTimeout(() => $(`#cBarras .barra[data-p="${g.dataset.p}"]`)?.focus(), 0); }
  });
  document.addEventListener('click', (e) => { if (menu && !e.target.closest('#telaConta .periodo')) fecharMenuConta(); });
  document.addEventListener('keydown', (e) => {
    if (!S.ativo || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || menu || dlg.open || e.target.closest?.('.barra')) return;
    if (e.key === 'ArrowLeft') mover(-1); else if (e.key === 'ArrowRight') mover(1);
  });
  // Rótulo salvo/removido (app.js redesenha os cartões e avisa): a conta se atualiza junto
  document.addEventListener('painel:render', () => { if (S.ativo) render(); });
  window.addEventListener('hashchange', () => {
    if (!S.ativo) { if (/^#conta/.test(location.hash)) mostrar('conta'); return; }
    const id = hashPeriodo();
    if (id && id !== S.sel) selecionar(id);
  });

  if (/^#conta/.test(location.hash)) mostrar('conta');   // link direto para a tela da conta
  else P.carregarConta();                                  // em segundo plano, para o "peso na renda" dos cartões
})();
