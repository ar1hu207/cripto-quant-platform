"""O RSI da Analise do PC (`rsiSerie`, web/app/views/analise.js) embaixo da vela certa.

Sao dois graficos, um em cima do outro, e o de baixo copia a janela do de cima pela ORDEM do
ponto (logical range da biblioteca), nao pela hora. A serie do RSI comecava na vela 14, o primeiro
valor possivel, e saia inteira 14 velas a esquerda: parecia que o RSI virava antes do preco.
"""
import json
import random
import re
import subprocess

import pandas as pd
import pytest

import indicadores
from tests.test_front_alvos import NODE, WEB, _ler


def _rsi(velas):
    if not NODE:
        pytest.skip("sem node")
    js = _ler(WEB, "app", "views", "analise.js")
    fn = re.search(r"  function rsiSerie\(c, n\) \{.*?\n  \}\n", js, re.S).group(0)
    r = subprocess.run([NODE, "-e", f"{fn}console.log(JSON.stringify(rsiSerie({json.dumps(velas)},14)))"],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _velas(n):
    sorte, px, l = random.Random(7), 100.0, []
    for i in range(n):
        px *= 1 + sorte.uniform(-.02, .02)
        l.append({"time": 1000 + 3600 * i, "close": px})
    return l


def test_um_ponto_de_rsi_por_vela():
    velas = _velas(200)
    s = _rsi(velas)
    assert [p["time"] for p in s] == [v["time"] for v in velas]
    assert all("value" not in p for p in s[:14]), "sem 14 fechamentos nao ha RSI para mostrar"
    assert all(0 <= p["value"] <= 100 for p in s[14:])


def test_rsi_da_tela_bate_com_o_do_motor():
    """A semente e outra (media simples aqui, ewm la), mas com 200 velas ela ja se dissolveu."""
    velas = _velas(200)
    motor = indicadores.rsi(pd.Series([v["close"] for v in velas]))
    tela = _rsi(velas)
    for i in range(150, 200):
        assert tela[i]["value"] == pytest.approx(motor[i], abs=0.1), i


def test_par_com_poucas_velas_nao_inventa_rsi():
    assert _rsi(_velas(14)) == []
    assert len(_rsi(_velas(15))) == 15


def test_o_grafico_do_rsi_so_acompanha_o_de_cima():
    """As outras duas formas de a linha sair de baixo da vela: o eixo de preco mais largo que o do
    RSI (74 x 72 px no BTC) e a roda do mouse em cima do RSI, que dava zoom so nele."""
    js = _ler(WEB, "app", "views", "analise.js")
    rsi = re.search(r"S\.chR = LightweightCharts\.createChart\(.*?\}\)\);", js, re.S).group(0)
    assert "handleScroll: false" in rsi and "handleScale: false" in rsi
    segue = re.search(r"  function segue\(\) \{.*?\n  \}\n", js, re.S).group(0)
    assert "S.ch.priceScale('right').width()" in segue and "minimumWidth: w" in segue
    for gatilho in ("S.ch.timeScale().subscribeVisibleLogicalRangeChange(segue)",
                    "S.ch.timeScale().subscribeSizeChange(segue)", "S.chR.timeScale().subscribeSizeChange(segue)"):
        assert gatilho in js, gatilho
