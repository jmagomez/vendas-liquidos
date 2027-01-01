"""Teste ponta a ponta do `main()`: download → agregação → travas → escrita.

Os outros arquivos testam cada peça isolada. Este exercita o caminho que
realmente rodou em 2026-09-05 e gravou um mês inexistente: baixar, agregar,
classificar, conferir contra o data.js anterior e escrever. Uma peça pode estar
certa sozinha e errada na composição — foi exatamente o que aconteceu, porque
`conferir_contra_anterior` estava correto para o que se propunha e mesmo assim
deixava passar a ponta incompleta.

O download é substituído por um CSV sintético; o resto é o código de produção.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import coleta as mod_coleta  # noqa: E402
import data_js  # noqa: E402
import resumo_email  # noqa: E402
import update_dashboard as ud  # noqa: E402
from test_agregar import CAB, linha  # noqa: E402


def csv_da_anp(meses_cheios=18, agentes=120, vol=100.0, ponta=None, encolher=None):
    """CSV no formato da ANP: N meses completos e, opcionalmente, uma ponta magra.

    `ponta`    = (n_agentes, volume_por_agente) do mês seguinte ao último cheio.
    `encolher` = (índice_do_mês, fator) para reduzir o volume de um mês do meio
                 sem mexer no número de linhas.
    """
    linhas = []

    def bloco(ano, mes, n, v):
        for a in range(n):
            linhas.append(linha(ano=ano, mes=mes, comp=f"DISTRIB {a:03d}",
                                uf="SP", mkt="TRR", prod="Diesel B",
                                qtd=f"{v:.2f}".replace(".", ",")))
            linhas.append(linha(ano=ano, mes=mes, comp=f"DISTRIB {a:03d}",
                                uf="SP", mkt="TRR", prod="Gasolina C",
                                qtd=f"{v / 2:.2f}".replace(".", ",")))

    for i in range(meses_cheios):
        fator = encolher[1] if encolher and encolher[0] == i else 1.0
        bloco(2025 + i // 12, i % 12 + 1, agentes, vol * fator)
    if ponta:
        i = meses_cheios
        bloco(2025 + i // 12, i % 12 + 1, ponta[0], ponta[1])
    return ("\n".join([CAB, *linhas]) + "\n").encode("latin-1")


@pytest.fixture
def rodar(tmp_path, monkeypatch):
    """Roda main() com um CSV sintético e o data.js apontando para tmp_path."""
    saida = tmp_path / "data.js"
    dados = tmp_path / "data"
    monkeypatch.setattr(ud, "OUT", saida)
    monkeypatch.setattr(ud, "DIR_DADOS", dados)
    monkeypatch.setattr(resumo_email, "OUT", saida)

    def executar(conteudo):
        monkeypatch.setattr(ud, "baixar", lambda: conteudo)
        codigo = ud.main()
        assert codigo == 0, f"main() devolveu {codigo}: {mod_coleta.carregar(dados)}"
        return data_js.carregar(saida)

    def falhar(conteudo):
        """Roda esperando que uma trava segure, e devolve o estado registrado.

        Desde 12/2026 `main()` nao propaga a excecao: ele registra a trava em
        data/coleta.json e devolve codigo de saida. O que o teste tem de
        garantir e o mesmo de antes (o data.js bom fica no disco) mais o que e
        novo: que o estado diz QUAL trava foi.
        """
        monkeypatch.setattr(ud, "baixar", lambda: conteudo)
        codigo = ud.main()
        assert codigo == 1, "trava de integridade tem de reprovar a rodada"
        return mod_coleta.carregar(dados)

    executar.saida = saida
    executar.dados = dados
    executar.falhar = falhar
    return executar


def test_rodada_normal_grava_tudo(rodar):
    d = rodar(csv_da_anp())
    assert len(d["months"]) == 18
    assert d["parciais"] == []
    assert d["ultimo_completo"] == d["months"][-1]
    assert d["campos"] == ud.CAMPOS
    assert d["prods"] == ["Diesel B", "Gasolina C"]
    # 120 agentes x 2 produtos x 18 meses
    assert len(d["rows"]) // len(ud.CAMPOS) == 120 * 2 * 18


def test_proveniencia_identifica_o_arquivo(rodar):
    conteudo = csv_da_anp()
    d = rodar(conteudo)
    import hashlib
    assert d["fonte"]["sha256"] == hashlib.sha256(conteudo).hexdigest()[:16]
    assert d["fonte"]["bytes"] == len(conteudo)
    assert d["fonte"]["linhas"] == 120 * 2 * 18
    assert d["fonte"]["descartadas"] == 0


def test_ponta_incompleta_e_marcada_e_nao_contamina(rodar):
    """O caso de 2026-09-05, ponta a ponta."""
    d = rodar(csv_da_anp(ponta=(3, 2.0)))
    magro = d["months"][-1]
    assert d["parciais"] == [magro]
    assert d["ultimo_completo"] == d["months"][-2]
    # O mês continua no arquivo — marcado, não apagado.
    assert magro in d["months"]
    vol = data_js.volume_por_mes(d)
    assert vol[-1] < vol[-2] * 0.05
    # E a manchete do e-mail não é o mês magro.
    r = resumo_email.resumo(d)
    assert r["mes"] == resumo_email._mes_br(d["months"][-2])
    assert resumo_email._mes_br(magro) in r["aviso_parcial"]


def test_segunda_rodada_com_o_mes_ja_consolidado(rodar):
    """A ANP fecha o mês na rodada seguinte: tem de destravar sozinho."""
    magro = rodar(csv_da_anp(ponta=(3, 2.0)))["months"][-1]
    d = rodar(csv_da_anp(meses_cheios=19))          # mesmo mês, agora cheio
    assert d["parciais"] == []
    assert d["ultimo_completo"] == magro
    assert resumo_email.resumo(d)["mes"] == resumo_email._mes_br(magro)


def test_arquivo_truncado_nao_sobrescreve(rodar):
    """Trava de regressão vista de fora: o data.js bom continua no disco."""
    bom = rodar(csv_da_anp(meses_cheios=18))
    estado = rodar.falhar(csv_da_anp(meses_cheios=10))
    assert data_js.carregar(rodar.saida)["months"] == bom["months"]
    assert estado["codigo"] == "regressao_de_meses"
    assert estado["data_js_tocado"] is False
    assert "regressao" in estado["detalhe"]


def test_mes_antigo_encolhendo_nao_sobrescreve(rodar):
    """Contagem de meses e de combinações não mudam; só o volume de um mês cai.

    É o buraco que as travas de contagem deixavam: a ANP republicar o arquivo com
    um mês antigo pela metade passava por elas sem sinal nenhum.
    """
    bom = rodar(csv_da_anp(meses_cheios=18))
    estado = rodar.falhar(csv_da_anp(meses_cheios=18, encolher=(4, 0.5)))
    assert data_js.volume_por_mes(data_js.carregar(rodar.saida)) == \
        data_js.volume_por_mes(bom)
    assert estado["codigo"] == "mes_fechado_encolheu"
    assert "encolheram" in estado["detalhe"]


def test_revisao_pequena_da_anp_passa_ponta_a_ponta(rodar):
    """Revisão real (~0,1%) não pode travar a rotina."""
    rodar(csv_da_anp(meses_cheios=18))
    d = rodar(csv_da_anp(meses_cheios=18, encolher=(4, 0.999)))
    assert d["parciais"] == []


def test_layout_mudado_nao_sobrescreve(rodar):
    bom = rodar(csv_da_anp())
    trocado = csv_da_anp().decode("latin-1").replace("Ano;Mes", "Mes;Ano", 1)
    estado = rodar.falhar(trocado.encode("latin-1"))
    assert data_js.carregar(rodar.saida)["months"] == bom["months"]
    assert estado["codigo"] == "layout_csv"
    assert "cabeçalho" in estado["detalhe"]


def test_escrita_e_atomica_sem_deixar_temporario(rodar):
    rodar(csv_da_anp())
    assert rodar.saida.exists()
    assert not rodar.saida.with_name(rodar.saida.name + ".tmp").exists()


def test_data_js_gerado_e_relido_identico(rodar):
    """O contrato de leitura tem de reler exatamente o que a rotina escreveu."""
    d = rodar(csv_da_anp(ponta=(3, 2.0)))
    idx, passo = data_js.indices(d)
    assert passo == len(ud.CAMPOS)
    assert idx["qtd"] == len(ud.CAMPOS) - 1
    assert data_js.ultimo_mes_completo(d) == d["months"][-2]
    assert len(data_js.meses_completos(d)) == len(d["months"]) - 1


def test_queda_no_meio_da_escrita_nao_diz_que_nada_mudou(rodar, monkeypatch, tmp_path):
    """Sao seis artefatos: se o segundo falhar, o primeiro ja foi trocado, e o
    e-mail afirmava "o data.js NAO foi alterado"."""
    original = ud.data_js.cubos.codificar

    def falha(data):
        raise OSError("disco cheio")

    monkeypatch.setattr(ud.data_js.cubos, "codificar", falha)
    monkeypatch.setattr(ud, "baixar", lambda: [(ud.ALVO_CSV, csv_da_anp())])
    assert ud.main() == 1
    assert mod_coleta.carregar(tmp_path / "data")["data_js_tocado"] is True

    # Trava de integridade dispara antes da escrita: ai sim, nada foi tocado.
    monkeypatch.setattr(ud.data_js.cubos, "codificar", original)
    monkeypatch.setattr(ud, "baixar", lambda: [(ud.ALVO_CSV, b"Ano;Mes\n2026;1\n")])
    assert ud.main() == 1
    assert mod_coleta.carregar(tmp_path / "data")["data_js_tocado"] is False
