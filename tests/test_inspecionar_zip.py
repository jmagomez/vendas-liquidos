"""O diagnostico do zip da ANP roda ate o fim e confere a unidade.

Quando o data.js virou um carregador de 3 KB, o script continuou a le-lo como JSON e
passou a morrer depois do download (run #2 do workflow, 07/12/2026). A conferencia de
unidade que o CLAUDE.md descreve tambem nao chegava a ser impressa.
"""
import io
import os
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import inspecionar_zip as diag  # noqa: E402


def test_meses_vem_do_artefato_publicado():
    meses = diag.meses_do_data_js()
    assert meses[0] == "2007-01"
    assert len(meses) == len(set(meses)) >= 238


def test_as_duas_leituras_do_campo_quantidade():
    assert diag._numero_ptbr("1,981765")[0] == pytest.approx(1.981765)
    assert diag._numero_ptbr("15.625.000")[:2] == (None, 15625000.0)
    assert diag._numero_ptbr("")[:2] == (None, None)


def test_diagnostico_vai_ate_o_fim_e_mostra_a_razao(monkeypatch, capsys):
    ano = 2024
    publicado = diag.volume_por_ano_do_data_js()[ano]
    quantidade = f"{publicado:.6f}".replace(".", ",")
    corpo = ("Ano;Mês;Agente Regulado;Nome do Produto;UF Destino;Mercado Destinatário;"
             "Quantidade de Produto (mil m³)\n"
             f"{ano};1;EMPRESA;GASOLINA C;SP;POSTO;{quantidade}\n")
    zip_ = io.BytesIO()
    with zipfile.ZipFile(zip_, "w") as z:
        z.writestr("Liquidos_Vendas_Atual.csv", corpo.encode("utf-8"))
    monkeypatch.setattr(diag, "baixar_zip", lambda: zip_.getvalue())
    monkeypatch.setattr(sys, "argv", ["inspecionar_zip.py"])

    diag.main()

    saida = capsys.readouterr().out
    linha = next(x for x in saida.splitlines() if x.startswith(f"| {ano} |"))
    assert linha.split("|")[4].strip() == "1.0", linha
    assert "A serie do dashboard" in saida
