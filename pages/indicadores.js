/* Indicadores estatísticos e preditivos do painel (funções puras: não tocam na página nem na rede).
   Usado por app.js (cartões) e conta.js (conta); testável em Node.

   Convenção em todo o painel: a "referência" de um indicador é a MÉDIA DOS ATÉ 3 MESES ANTERIORES, para uma oscilação
   isolada de um único mês não virar tendência. Percentuais são frações (0,12 = 12%); pontos percentuais, em pontos (8 = 8 p.p.). */
(function (raiz) {
  'use strict';

  const soma = (a) => a.reduce((s, x) => s + x, 0);
  const finitos = (a) => a.filter((x) => typeof x === 'number' && Number.isFinite(x));
  const media = (a) => (a.length ? soma(a) / a.length : null);
  const desvio = (a) => {   // desvio padrão amostral; precisa de 2+ valores
    if (a.length < 2) return null;
    const m = media(a);
    return Math.sqrt(soma(a.map((x) => (x - m) ** 2)) / (a.length - 1));
  };

  /** O valor atual frente à média das referências. { ref, n, delta, pct }; pct é null se a média for 0. */
  function variacao(atual, refs) {
    const r = finitos(refs || []);
    if (typeof atual !== 'number' || !Number.isFinite(atual) || !r.length) return null;
    const ref = media(r);
    return { ref, n: r.length, delta: atual - ref, pct: ref ? (atual - ref) / Math.abs(ref) : null };
  }

  /** Para taxas (frações): a diferença em pontos percentuais frente à média das referências. { ref, n, pp }. */
  function variacaoPontos(atual, refs) {
    const r = finitos(refs || []);
    if (typeof atual !== 'number' || !Number.isFinite(atual) || !r.length) return null;
    const ref = media(r);
    return { ref, n: r.length, pp: (atual - ref) * 100 };
  }

  /** Volatilidade em cada ponto da série (totais mensais em ordem cronológica): a média do valor ABSOLUTO da variação
   *  mês a mês nas últimas `janela` transições. Devolve, para cada posição, { pct, n } ou null (menos de 2 valores). */
  function volatilidades(totais, janela = 3) {
    const t = (totais || []).map((x) => (Number.isFinite(x) ? x : null));
    return t.map((_, fim) => {
      const vs = [];
      for (let i = Math.max(1, fim - janela + 1); i <= fim; i++) {
        if (t[i] != null && t[i - 1] != null && t[i - 1] > 0) vs.push(Math.abs(t[i] - t[i - 1]) / t[i - 1]);
      }
      return vs.length ? { pct: media(vs), n: vs.length } : null;
    });
  }
  const volatilidade = (totais, janela = 3) => volatilidades(totais, janela).pop() || null;

  /** Heurística de leitura (baixa / moderada / alta); os cortes são uma convenção do painel, não uma norma. */
  const classeVolatilidade = (pct) => (pct < 0.10 ? 'baixa' : pct < 0.25 ? 'moderada' : 'alta');

  /** Tendência linear (mínimos quadrados) dos últimos N valores. { inclinacao por período, r2, n, proximo } ou null (<4 valores). */
  function tendencia(valores, N = 6) {
    const y = finitos(valores || []).slice(-N);
    const n = y.length;
    if (n < 4) return null;
    const mx = (n - 1) / 2, my = media(y);
    let sxy = 0, sxx = 0, syy = 0;
    y.forEach((v, i) => { sxy += (i - mx) * (v - my); sxx += (i - mx) ** 2; syy += (v - my) ** 2; });
    const inclinacao = sxy / sxx;
    return { inclinacao, r2: syy ? (sxy * sxy) / (sxx * syy) : 0, n, proximo: my + inclinacao * (n - mx) };
  }

  /** Quanto cada chave (instituição, rótulo...) contribuiu para a diferença entre o atual e a média das referências.
   *  `atual`: { chave: valor }; `refs`: [{ chave: valor }, ...] (chave ausente no mês = 0). Ordenado do maior impacto ao menor. */
  function contribuicoes(atual, refs) {
    const chaves = new Set([...Object.keys(atual || {}), ...(refs || []).flatMap((r) => Object.keys(r || {}))]);
    const lista = [];
    for (const k of chaves) {
      const a = (atual && atual[k]) || 0;
      const ref = (refs || []).length ? media(refs.map((r) => (r && r[k]) || 0)) : 0;
      if (Math.abs(a - ref) > 0.005) lista.push({ chave: k, atual: a, ref, delta: a - ref });
    }
    return lista.sort((x, y) => Math.abs(y.delta) - Math.abs(x.delta));
  }

  /** Estimativa do total da fatura de um período futuro: o já comprometido (parcelas e recorrentes) mais o gasto
   *  variável médio dos meses de referência. A faixa aplica a volatilidade; nunca fica abaixo do comprometido. */
  function estimativaCartoes(comprometido, variaveis, vol) {
    const v = finitos(variaveis || []);
    if (!v.length) return null;
    const variavel = media(v);
    const estimativa = comprometido + variavel;
    const p = vol && Number.isFinite(vol.pct) ? vol.pct : 0;
    return {
      estimativa, variavel, comprometido, n: v.length, vol: p,
      baixo: Math.max(comprometido, estimativa * (1 - p)), alto: estimativa * (1 + p),
      pctComprometido: estimativa > 0 ? comprometido / estimativa : null,
    };
  }

  /** Fechamento do mês em andamento: o acumulado até hoje + a média do que costuma ocorrer DEPOIS desta data nos meses de
   *  referência. O desvio (para a faixa) só existe com 3+ meses; com menos, a amostra é pequena demais para uma faixa honesta. */
  function projecaoMes(acumulado, restos) {
    const r = finitos(restos || []);
    if (!r.length) return null;
    const resto = media(r);
    return { previsto: acumulado + resto, resto, n: r.length, desvio: r.length >= 3 ? desvio(r) : null };
  }

  const API = { soma, media, desvio, variacao, variacaoPontos, volatilidades, volatilidade, classeVolatilidade, tendencia, contribuicoes, estimativaCartoes, projecaoMes };
  if (typeof module !== 'undefined' && module.exports) module.exports = API; else raiz.Indicadores = API;
})(typeof window !== 'undefined' ? window : globalThis);
