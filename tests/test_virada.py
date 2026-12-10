# -*- coding: utf-8 -*-
"""[VIR-A] Radar de virada (virada.py): pivôs, fases, amplitude e funding de 30 dias.

O caminho sintético é montado para que os limiares fiquem longe da dúvida: velas de ±1 em torno
do fechamento dão ATR perto de 2,3 na queda, então 1,5 × ATR é ~3,5 e cada passo de 4 confirma."""
import numpy as np
import pandas as pd

import tendencia
import virada

DIA = virada.DIA_MS

QUEDA = list(np.linspace(200, 100, 81))                      # dias 0..80: −1,25 por dia
# repique (81-83), recuo que segura acima da mínima (84-86), fundo mais alto (87), rompe (88), alta
VIRA = QUEDA + [104, 108, 112, 109, 106, 104, 108, 114] + list(np.linspace(116, 220, 60))
FALHA = QUEDA + [104, 108, 104, 100, 97, 94]                 # repique e depois perde a mínima


def _df(closes, amp=1.0):
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"open": c, "high": c + amp, "low": c - amp, "close": c, "volume": 1.0},
                        index=pd.date_range("2024-01-01", periods=len(c), freq="D"))


def _raw(df, fim_ms):
    """As velas do DataFrame no formato do ccxt, a última FECHANDO em `fim_ms`."""
    ini = fim_ms - len(df) * DIA
    return [[ini + i * DIA, r.open, r.high, r.low, r.close, r.volume] for i, r in enumerate(df.itertuples())]


def _mudancas(f):
    """[(dia, fase)] em cada troca de fase, depois do aquecimento."""
    fs = [x if isinstance(x, str) else None for x in f.fase]
    return [(i, x) for i, x in enumerate(fs) if x is not None and (i == 0 or x != fs[i - 1])]


def _passeio(rng, n, vol=0.04):
    c = 100 * np.exp(np.cumsum(rng.normal(0, vol, n)))
    return pd.DataFrame({"open": c, "high": c * (1 + np.abs(rng.normal(0, vol / 2, n))),
                         "low": c * (1 - np.abs(rng.normal(0, vol / 2, n))), "close": c, "volume": 1.0},
                        index=pd.date_range("2018-01-01", periods=n, freq="D"))


# ------------------------------------------------------------------ pivôs

def test_zigzag_confirma_pelo_fechamento_e_guarda_o_extremo():
    # O primeiro é o topo de mentira da perna inicial (a série já começa caindo). Depois: a mínima
    # de 99 (dia 80) confirmada no primeiro dia de repique, o topo de 113 confirmado dois dias
    # depois dele, e a mínima de 103 do recuo confirmada na volta.
    assert virada.zigzag(_df(VIRA))[:4] == [(14, -1, 201.0, 0), (81, 1, 99.0, 80),
                                            (85, -1, 113.0, 83), (87, 1, 103.0, 86)]


def test_zigzag_e_causal():
    """O que foi confirmado até o dia k não muda com o que vem depois: sem isso o backtest olharia
    o futuro e a leitura ao vivo repintaria."""
    df = _passeio(np.random.default_rng(11), 600)
    todos = virada.zigzag(df)
    for k in (60, 150, 333, 599):
        assert virada.zigzag(df.iloc[:k]) == [p for p in todos if p[0] < k]


def test_serie_curta_nao_tem_pivo():
    assert virada.zigzag(_df([100.0] * virada.ATR_N)) == []


# ------------------------------------------------------------------ fases

def test_fases_da_virada_para_cima():
    f = virada.fases(_df(VIRA))
    assert _mudancas(f) == [(49, "queda"), (81, "repique"), (87, "fundo_mais_alto"),
                            (88, "rompeu"), (103, "alta")]
    assert f.stop.iloc[81] == 99.0                    # a mínima do fundo
    assert f.stop.iloc[87] == 103.0                   # o stop sobe para o fundo mais alto
    assert f.ref.iloc[87] == 113.0                    # o topo do repique, que o dia 88 rompe
    assert np.isnan(f.stop.iloc[80])                  # em queda não há tentativa viva


def test_tentativa_que_perde_a_minima_volta_a_queda():
    f = virada.fases(_df(FALHA))
    # dia 84 fecha em 100 com mínima de 99: tocar o stop basta, como no backtest (pior caso)
    assert _mudancas(f) == [(49, "queda"), (81, "repique"), (84, "queda")]
    assert np.isnan(f.stop.iloc[84])


def test_virada_para_baixo_e_o_espelho():
    f = virada.fases(_df([300 - x for x in VIRA]))
    assert _mudancas(f) == [(49, "alta"), (81, "recuo"), (87, "topo_mais_baixo"),
                            (88, "perdeu"), (103, "queda")]
    assert f.stop.iloc[81] == 201.0 and f.ref.iloc[87] == 187.0


def test_d1_em_zero_mantem_o_regime():
    """Entre o fundo e a confirmação o d1 passa por "nenhum lado". É o trecho que o radar existe
    para nomear: a fase não pode sumir justamente ali."""
    f = virada.fases(_df(VIRA))
    zeros = f[(f.d1 == 0) & (f.index > f.index[81])]
    assert len(zeros) > 0
    assert (zeros.regime == -1).all() and (zeros.fase == "rompeu").all()


def test_aquecimento_nao_tem_fase():
    f = virada.fases(_df(VIRA))
    assert not any(isinstance(x, str) for x in f.fase.iloc[:49])


def test_o_d1_e_o_do_tendencia():
    """Paridade: o d1 dia a dia tem de ser o que `tendencia.lados` devolve com as velas até ali."""
    c = 100 * np.exp(np.cumsum(np.random.default_rng(38).normal(0, 0.03, 220)))
    s = virada.lado_d1(c)
    for i in range(len(c)):
        raw = [[k * DIA, x, x, x, x, 1.0] for k, x in enumerate(c[:i + 1])]
        meu = None if s[i] != s[i] else int(s[i])
        assert tendencia.lados(raw, (i + 1) * DIA)["d1"] == meu, i


def test_janela_de_500_velas_da_a_mesma_leitura():
    """Produção lê 500 diárias (`tendencia.LIMITE`); a pesquisa lê a história inteira. O zigzag
    depende do caminho, então a leitura de hoje tem de ser a mesma nas duas, senão o que foi
    medido não é o que roda."""
    rng = np.random.default_rng(7)
    for _ in range(40):
        df = _passeio(rng, 2000)
        a, b = virada.fases(df).iloc[-1], virada.fases(df.iloc[-tendencia.LIMITE:]).iloc[-1]
        assert a.fase == b.fase
        assert a.stop == b.stop or (np.isnan(a.stop) and np.isnan(b.stop))


def test_tentativas_so_com_o_d1_fora_do_lado():
    # entram os dois fundos confirmados com o d1 em venda; ficam de fora o topo do dia 85 (o d1 já
    # está vendido: não é topo candidato) e o pivô do dia 14 (aquecimento)
    t = virada.tentativas(_df(VIRA))
    assert [p for p in t if p[0] < 100] == [(81, 1, 99.0, 80), (87, 1, 103.0, 86)]


# ------------------------------------------------------------------ leitura de hoje

def test_fase_de_le_so_vela_fechada():
    df = _df(VIRA[:90])
    fim = 2_000 * DIA
    raw = _raw(df, fim)
    forma = [[fim, 1.0, 1.0, 1.0, 1.0, 1.0]]                  # abriu hoje, preço absurdo
    assert virada.fase_de(raw + forma, fim + 1) == virada.fase_de(raw, fim + 1)


def test_fase_de_campos():
    r = virada.fase_de(_raw(_df(VIRA[:84]), 2_000 * DIA), 2_000 * DIA)   # último dia: 83, fecha em 112
    assert r["fase"] == "repique" and r["regime"] == -1 and r["d1"] == -1
    assert r["stop"] == 99.0 and r["close"] == 112.0
    assert r["dist_stop_pct"] == round((112 - 99) / 112 * 100, 2)
    assert r["dias_extremo"] == 3                              # a mínima foi no dia 80


def test_fase_de_sem_historia_nao_inventa_leitura():
    r = virada.fase_de(_raw(_df(VIRA[:49]), 2_000 * DIA), 2_000 * DIA)
    assert r["fase"] is None and r["stop"] is None and r["d1"] is None


# ------------------------------------------------------------------ amplitude

def _mercado(passos, n_moedas=10):
    """Todas as moedas andam juntas: `passos` é a lista de +1 (dia de alta) e −1 (de baixa)."""
    c = 100 * np.cumprod([1.0] + [1.01 if p > 0 else 0.99 for p in passos])
    return pd.DataFrame({f"M{k}": c for k in range(n_moedas)},
                        index=pd.date_range("2024-01-01", periods=len(c), freq="D"))


PASSOS = [-1] * 15 + [1] * 6 + [-1] * 6


def test_amplitude_impulso_de_alta_e_de_baixa():
    a = virada.amplitude(_mercado(PASSOS))
    imp = a.impulso.dropna()
    # a média sai de 0 e passa de 0,615 no 5º dia de alta (0,18 / 0,33 / 0,45 / 0,55 / 0,63);
    # cai abaixo de 0,385 no 3º dia de baixa depois de ter estado acima de 0,60
    assert imp.index[0] == a.index[20] and imp.iloc[0] == 1.0
    assert a.index[24] in imp.index and imp.loc[a.index[24]] == -1.0
    assert a.lado.iloc[:20].isna().all()
    assert (a.lado.iloc[20:24] == 1.0).all() and (a.lado.iloc[24:] == -1.0).all()


def test_amplitude_precisa_de_oito_moedas():
    assert virada.amplitude(_mercado(PASSOS, n_moedas=7)).lado.isna().all()


def test_amplitude_e_causal():
    m = _mercado(PASSOS)
    inteiro, parte = virada.amplitude(m), virada.amplitude(m.iloc[:22])
    pd.testing.assert_frame_equal(inteiro.iloc[:22], parte)


def test_amplitude_de_hoje():
    m = _mercado(PASSOS)
    fim = 2_000 * DIA
    mapa = {a: [[fim - (len(m) - i) * DIA, x, x, x, x, 1.0] for i, x in enumerate(m[a])] for a in m}
    r = virada.amplitude_de(mapa, fim)
    assert r["lado"] == -1 and r["n"] == 10 and 0 < r["z"] < virada.AMP_BAIXA
    assert virada.amplitude_de({}, fim) == {"z": None, "lado": None, "n": 0}


# ------------------------------------------------------------------ funding de 30 dias

def _fund(agora, intervalo_h, taxa, dias=40):
    passo = intervalo_h * 3_600_000
    return [(agora - k * passo, taxa) for k in range(int(dias * 24 / intervalo_h))]


def test_funding30_e_taxa_por_dia_e_nao_depende_do_intervalo():
    agora = 3_000 * DIA
    oito = virada.funding30(_fund(agora, 8, -0.0003), agora)       # 3 registros por dia
    quatro = virada.funding30(_fund(agora, 4, -0.00015), agora)    # 6 por dia, metade da taxa
    assert abs(oito - (-0.0009)) < 1e-12
    assert abs(quatro - oito) < 1e-12


def test_funding30_sem_cobertura_nao_e_zero():
    agora = 3_000 * DIA
    assert virada.funding30(_fund(agora, 8, 0.0001, dias=20), agora) is None    # listada há 20 dias
    assert virada.funding30([], agora) is None


def test_funding30_nao_le_o_futuro():
    agora = 3_000 * DIA
    regs = _fund(agora, 8, 0.0001)
    futuro = [(agora + 8 * 3_600_000, 99.0)]
    assert virada.funding30(regs + futuro, agora) == virada.funding30(regs, agora)


# ------------------------------------------------------------------ exaustão no fundo

def test_fundo_em_minima_nova_tem_varredura_e_contagem():
    # A queda de 80 dias fecha todo dia abaixo do fechamento de 4 dias antes (T) e a mínima do dia
    # 80 perde a de três dias antes, que o primeiro fechamento do repique recupera (S). Volume
    # constante: sem clímax. Sem fundo anterior: sem divergência. O segundo fundo NÃO renovou a
    # mínima: nenhuma marca, que é o caso que a VIRADA-1 mediu perdendo.
    assert virada.fundos_com_marcas(_df(VIRA))[:2] == [(81, 99.0, 80, ("S", "T")), (87, 103.0, 86, ())]


def test_climax_de_volume_e_tres_vezes_a_media():
    df = _df(VIRA).assign(volume_usdt=1.0)
    df.loc[df.index[80], "volume_usdt"] = 3.0
    assert "V" in virada.fundos_com_marcas(df)[0][3]
    df.loc[df.index[80], "volume_usdt"] = 2.99
    assert "V" not in virada.fundos_com_marcas(df)[0][3]


def test_sem_volume_em_usdt_vale_volume_vezes_fechamento():
    df = _df(VIRA)                                    # só a coluna `volume`, como o diário do spot
    df.loc[df.index[80], "volume"] = 5.0              # 5 × 100 contra a média de ~113 dos 20 dias
    assert "V" in virada.fundos_com_marcas(df)[0][3]


def test_divergencia_pede_minima_menor_e_rsi_maior():
    # Segundo fundo abaixo do primeiro, feito numa queda lenta depois do repique: o RSI dela é
    # maior que o do fim de 80 dias de queda seguida.
    f = virada.fundos_com_marcas(_df(QUEDA + [104, 108, 112, 110, 108, 106, 104, 102, 100, 98, 97,
                                              101, 105, 109]))
    assert f[0][2] == 80 and "D" not in f[0][3]
    assert f[1][2] == 91 and "D" in f[1][3]


def test_fundo_sem_vinte_dias_de_historia_nao_tem_leitura():
    f = virada.fundos_com_marcas(_df(list(np.linspace(130, 100, 19)) + [104, 108, 112]))
    assert f and f[0][2] < virada.EX_JANELA and f[0][3] is None


def test_marcas_sao_causais():
    rng = np.random.default_rng(23)
    df = _passeio(rng, 600).assign(volume_usdt=np.exp(rng.normal(0, 1, 600)))
    todos = virada.fundos_com_marcas(df)
    assert any(m for _, _, _, m in todos)
    for k in (80, 200, 417, 599):
        assert virada.fundos_com_marcas(df.iloc[:k]) == [p for p in todos if p[0] < k]


def test_forca_de():
    assert [virada.forca_de(m) for m in (None, (), ("S",), ("S", "T"), ("V", "S", "D"))] == \
        [None, "sem", "fraca", "forte", "forte"]


def test_leitura_de_qualifica_a_tentativa_viva():
    fim = 2_000 * DIA
    r = virada.leitura_de(_raw(_df(VIRA[:84]), fim), fim)        # repique vivo desde o dia 81
    assert r["fase"] == "repique" and r["marcas"] == ["S", "T"] and r["forca"] == "forte"
    assert r["dias_confirmacao"] == 2 and r["entrada"] == 104.0
    assert r["var_entrada_pct"] == round((112 / 104 - 1) * 100, 2)
    r = virada.leitura_de(_raw(_df(VIRA[:88]), fim), fim)        # a tentativa viva é o fundo mais alto
    assert r["fase"] == "fundo_mais_alto" and r["marcas"] == [] and r["forca"] == "sem"


def test_leitura_de_fora_da_tentativa_nao_tem_marca():
    fim = 2_000 * DIA
    for corte in (80, 110):                                      # em `queda` e já em `alta`
        r = virada.leitura_de(_raw(_df(VIRA[:corte]), fim), fim)
        assert r["marcas"] is None and r["forca"] is None and r["dias_confirmacao"] is None
