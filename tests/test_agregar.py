"""Testes da agregacao do CSV da ANP.

O CSV e lido por indice de coluna (a ANP nao documenta um cabecalho estavel).
O risco disso e uma mudanca de layout produzir numeros errados em silencio --
estes testes travam o comportamento de falhar alto em vez de gravar lixo.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import update_dashboard as ud  # noqa: E402

# Cabecalho real da ANP (lido do arquivo em 2026-08). Os testes usam o cabecalho
# de verdade porque a rotina agora confere os NOMES das colunas, e nao so quantas
# sao: um cabecalho generico ("c0;c1;...") deve mesmo ser rejeitado.
CAB_ANP = [
    "Ano", "Mes", "Agente Regulado", "Codigo do Produto", "Nome do Produto",
    "Descricao do Produto", "Regiao Origem", "UF Origem", "Regiao Destinatario",
    "UF Destino", "Mercado Destinatario", "Quantidade de Produto (mil m3)",
    "extra1", "extra2", "extra3",
]
CAB = ";".join(CAB_ANP)


def csv_bytes(*linhas, cabecalho=CAB):
    return ("\n".join([cabecalho, *linhas]) + "\n").encode("latin-1")


def linha(ano=2026, mes=5, comp="DISTRIB A", uf="SP", mkt="TRR",
          prod="Diesel B", qtd="1.234,50"):
    campos = [""] * 15
    campos[ud.COL_ANO], campos[ud.COL_MES] = str(ano), str(mes)
    campos[ud.COL_COMP], campos[ud.COL_UF] = comp, uf
    campos[ud.COL_MKT], campos[ud.COL_QTD] = mkt, qtd
    campos[ud.COL_PROD] = prod
    return ";".join(campos)


CHAVE = ("2026-05", "DISTRIB A", "SP", "TRR", "Diesel B")


def test_soma_por_chave():
    agg = ud.agregar(csv_bytes(linha(qtd="10,5"), linha(qtd="4,5")))
    assert agg[CHAVE] == pytest.approx(15.0)


def test_mes_recebe_zero_a_esquerda():
    agg = ud.agregar(csv_bytes(linha(mes=3, qtd="1,0")))
    assert ("2026-03", "DISTRIB A", "SP", "TRR", "Diesel B") in agg


def test_cabecalho_curto_derruba():
    """Coluna a menos = layout mudou; melhor falhar do que somar a coluna errada."""
    curto = ("c0;c1;c2\n" + "2026;5;X\n").encode("latin-1")
    with pytest.raises(RuntimeError, match="colunas"):
        ud.agregar(curto)


def test_csv_vazio_derruba():
    with pytest.raises(RuntimeError):
        ud.agregar(b"")


def test_sem_linhas_de_dados_derruba():
    with pytest.raises(RuntimeError, match="linhas de dados"):
        ud.agregar((CAB + "\n").encode("latin-1"))


def test_muitas_linhas_invalidas_derrubam():
    """Se a coluna de mes virar texto, a rotina para em vez de gravar lixo."""
    ruins = [linha(mes=99) for _ in range(50)]
    with pytest.raises(RuntimeError, match="layout"):
        ud.agregar(csv_bytes(*ruins))


def test_poucas_linhas_invalidas_sao_toleradas():
    boas = [linha(qtd="1,0") for _ in range(300)]
    agg = ud.agregar(csv_bytes(*boas, linha(mes=13)))
    assert agg[CHAVE] == pytest.approx(300.0)


def test_regressao_de_meses_derruba():
    anterior = {"months": ["2026-04", "2026-05"], "rows": [0] * 10}
    novo = {"months": ["2026-04"], "rows": [0] * 10}
    with pytest.raises(RuntimeError, match="regressao"):
        ud.conferir_contra_anterior(novo, anterior)


def test_regressao_de_combinacoes_derruba():
    anterior = {"months": ["2026-05"], "campos": ud.CAMPOS, "rows": [0] * (6 * 1000)}
    novo = {"months": ["2026-05"], "campos": ud.CAMPOS, "rows": [0] * (6 * 800)}
    with pytest.raises(RuntimeError, match="regressao"):
        ud.conferir_contra_anterior(novo, anterior)


def test_crescimento_normal_passa():
    anterior = {"months": ["2026-04"], "campos": ud.CAMPOS, "rows": [0] * (6 * 1000)}
    novo = {"months": ["2026-04", "2026-05"], "campos": ud.CAMPOS, "rows": [0] * (6 * 1100)}
    ud.conferir_contra_anterior(novo, anterior)  # nao levanta


def test_mudanca_de_esquema_nao_derruba():
    """O data.js antigo tem 5 campos por linha; o novo tem 6. Comparar os dois
    como se fossem o mesmo formato inventaria uma queda de combinacoes."""
    anterior = {"months": ["2026-04"], "rows": [0] * (5 * 1000)}   # sem "campos"
    novo = {"months": ["2026-04"], "campos": ud.CAMPOS, "rows": [0] * (6 * 1100)}
    ud.conferir_contra_anterior(novo, anterior)  # nao levanta


def test_produto_entra_na_chave():
    """Dois produtos na mesma companhia/UF/mercado nao podem virar uma linha so."""
    agg = ud.agregar(csv_bytes(linha(prod="Diesel B", qtd="10,0"),
                               linha(prod="Gasolina C", qtd="4,0")))
    assert agg[("2026-05", "DISTRIB A", "SP", "TRR", "Diesel B")] == pytest.approx(10.0)
    assert agg[("2026-05", "DISTRIB A", "SP", "TRR", "Gasolina C")] == pytest.approx(4.0)


def test_data_js_expoe_produtos_e_esquema():
    agg = ud.agregar(csv_bytes(linha(prod="Diesel B", qtd="10,0"),
                               linha(prod="Gasolina C", qtd="4,0")))
    d = ud.gerar_data_js(agg)
    assert d["prods"] == ["Diesel B", "Gasolina C"]
    assert d["campos"] == ud.CAMPOS
    assert len(d["rows"]) == 2 * len(ud.CAMPOS)
    # o indice de produto tem de apontar para o nome certo
    passo = len(ud.CAMPOS)
    achou = {d["prods"][d["rows"][i + 4]]: d["rows"][i + 5] for i in range(0, len(d["rows"]), passo)}
    assert achou == {"Diesel B": 100000, "Gasolina C": 40000}


def test_sem_anterior_nao_bloqueia():
    ud.conferir_contra_anterior({"months": ["2026-05"], "rows": []}, None)


def test_mensagem_de_linhas_invalidas_mostra_exemplos():
    """"17.951 linhas invalidas (campo nao numerico)" diz QUANTAS, nao O QUE.

    Veio do run #28 (07/12/2026): 2,2% das linhas do membro historico foram
    recusadas e a mensagem nao trazia uma unica linha de exemplo, entao nao
    dava para saber se a ANP tinha mudado o separador decimal, passado a usar
    vazio, ou deslocado uma coluna. Sem exemplo, a investigacao custa uma
    rodada inteira do pipeline.
    """
    ruins = [linha(qtd="n/d") for _ in range(10)]
    with pytest.raises(ud.Trava, match="Exemplos do que foi recusado") as e:
        ud.agregar(csv_bytes(*ruins))
    assert e.value.codigo == "layout_csv"
    assert "n/d" in str(e.value)


def test_trava_de_linhas_invalidas_e_nomeada_como_layout():
    """Ela chegava ao e-mail como "erro nao classificado", apesar de a propria
    mensagem dizer "o layout da ANP provavelmente mudou"."""
    ruins = [linha(qtd="x") for _ in range(10)]
    with pytest.raises(ud.Trava) as e:
        ud.agregar(csv_bytes(*ruins))
    assert e.value.codigo == "layout_csv"
