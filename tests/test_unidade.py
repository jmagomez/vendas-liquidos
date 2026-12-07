"""Unidade da quantidade: o fator foi MEDIDO, nao deduzido.

Em 05/11/2026 a ANP publicou 2017 no membro historico com a quantidade em
litros e ponto como separador de milhar, enquanto o resto da serie vem em
mil m3. Em 07/12/2026 a rotina parou nisso: 17.951 linhas recusadas, e --
pior -- as outras 74.480 de 2017 teriam entrado silenciosamente erradas por
um fator de mil se alguem tivesse afrouxado a trava.

A conferencia que fixou o fator esta em scripts/inspecionar_zip.py e roda
contra o zip real; estes testes travam a aritmetica dela, offline.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import update_dashboard as ud  # noqa: E402


# --- as quatro formas que o arquivo de fato usa -----------------------------

def test_virgula_decimal_e_mil_m3():
    """A forma de 2007-2016 e 2018-2026. Exemplo real da primeira linha do
    membro historico: Etanol Hidratado, SP, 2007-01."""
    assert ud.quantidade_em_mil_m3("1,981765") == pytest.approx(1.981765)


def test_inteiro_puro_e_mil_m3():
    """Aparece ~200 vezes por ano entre 2007 e 2016 (105 em 2007, 338 em 2014).

    Tratar inteiro puro como litros dividiria esses ~2.600 registros por um
    milhao. Eles nao tem ponto, e e o ponto que marca a notacao nova.
    """
    assert ud.quantidade_em_mil_m3("5") == pytest.approx(5.0)
    assert ud.quantidade_em_mil_m3("625") == pytest.approx(625.0)


def test_um_ponto_sem_virgula_e_litros():
    """74.480 das 92.431 linhas de 2017."""
    assert ud.quantidade_em_mil_m3("15.625") == pytest.approx(0.015625)


def test_dois_pontos_sem_virgula_e_litros():
    """17.951 linhas de 2017 — as que derrubavam a rotina com ValueError.

    Linha real do run #29: 76 OIL, Gasolina C, RJ, posto, 2017-01.
    15.625.000 L = 15,625 mil m3.
    """
    assert ud.quantidade_em_mil_m3("15.625.000") == pytest.approx(15.625)
    assert ud.quantidade_em_mil_m3("4.585.000") == pytest.approx(4.585)


# --- a conferencia que decidiu a unidade ------------------------------------

def test_o_fator_e_um_milhao_e_nao_mil():
    """Litro, nao m3 — e a diferenca entre os dois e de mil vezes.

    Medido contra o artefato publicado: a soma de 2017 lida como inteiro
    pt-BR da 115.953.619.100, e o data.js ja trazia 115.953,6 mil m3 para
    2017. A razao e 1.000.000. Em m3 seria 1.000, e o painel passaria a
    mostrar 2017 mil vezes maior que a serie inteira.
    """
    soma_da_fonte = 115_953_619_100
    publicado_mil_m3 = 115_953.6
    assert ud.LITROS_POR_MIL_M3 == 1_000_000
    assert soma_da_fonte / ud.LITROS_POR_MIL_M3 == pytest.approx(
        publicado_mil_m3, rel=1e-5)


def test_2017_reconstruido_bate_com_o_publicado():
    """O mesmo, pela funcao de producao em vez da constante."""
    total = ud.quantidade_em_mil_m3("115.953.619.100")
    assert total == pytest.approx(115_953.6191)


# --- o que nao pode acontecer -----------------------------------------------

def test_ponto_de_milhar_com_virgula_decimal_e_pt_br_padrao():
    """Nao ocorre em nenhum ano hoje, mas a versao anterior desta conta
    (`campo.replace(",", ".")`) levantaria ValueError em 1.234,5."""
    assert ud.quantidade_em_mil_m3("1.234,5") == pytest.approx(1234.5)


def test_negativo_atravessa_as_duas_notacoes():
    """Estornos existem em todos os anos e sao dado legitimo."""
    assert ud.quantidade_em_mil_m3("-2,5") == pytest.approx(-2.5)
    assert ud.quantidade_em_mil_m3("-1.500.000") == pytest.approx(-1.5)


def test_campo_nao_numerico_levanta():
    """Quem chama conta como linha invalida; a trava de layout decide."""
    for ruim in ("n/d", "", "   ", "abc", "1,2,3"):
        with pytest.raises(ValueError):
            ud.quantidade_em_mil_m3(ruim)


def test_agregacao_de_2017_entra_na_unidade_do_painel():
    """Ponta a ponta pela `agregar`, no layout de 11 colunas de 2017."""
    cab = ";".join([
        "Ano", "Mês", "Agente Regulado", "Código do Produto", "Nome do Produto",
        "Região Origem", "UF Origem", "Região Destinatário", "UF Destino",
        "Mercado Destinatário", "Quantidade de Produto (mil m³)",
    ])
    c = [""] * 11
    c[0], c[1], c[2], c[4], c[8], c[9], c[10] = (
        "2017", "1", "76 OIL", "Gasolina C", "RJ", "POSTO", "15.625.000")
    agg = ud.agregar((cab + "\n" + ";".join(c) + "\n").encode("cp1252"))
    assert agg[("2017-01", "76 OIL", "RJ", "POSTO", "Gasolina C")] == pytest.approx(15.625)
