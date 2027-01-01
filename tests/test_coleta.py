"""Estado da coleta: o que o e-mail e o painel leem quando a rotina cai.

Cada teste aqui nasceu do silencio entre 05/11 e 05/12 de 2026, quando a
rotina falhou quatro vezes por duas causas diferentes e o unico sinal foi
sempre a mesma frase: "se a falha veio de uma das travas de integridade".
"""
import os
import sys
from datetime import UTC, datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import agentes as mod_agentes  # noqa: E402
import cobertura as mod_cobertura  # noqa: E402
import coleta as mod_coleta  # noqa: E402
import membros as mod_membros  # noqa: E402
import resumo_falha  # noqa: E402
import update_dashboard as ud  # noqa: E402


def test_rede_fora_do_ar_uma_vez_e_aviso_nao_erro():
    """Alarme que toca a cada tropeco de rede ensina a ignorar o alarme."""
    assert mod_coleta.nivel("fonte_indisponivel", 1) == "aviso"
    assert mod_coleta.nivel("fonte_indisponivel", 2) == "aviso"


def test_rede_fora_do_ar_insistindo_vira_erro():
    """A rotina roda duas vezes por mes: tres falhas ja sao mais de um mes."""
    assert mod_coleta.nivel("fonte_indisponivel", 3) == "erro"
    assert mod_coleta.nivel("fonte_indisponivel", 9) == "erro"


@pytest.mark.parametrize("codigo", sorted(mod_coleta.CODIGOS_DE_INTEGRIDADE))
def test_trava_de_integridade_e_erro_na_primeira(codigo):
    """Esperar nao conserta layout que mudou. Escalar por insistencia aqui
    seria dar ao dado errado o mesmo tratamento que se da a rede instavel."""
    assert mod_coleta.nivel(codigo, 1) == "erro"


def test_falhas_seguidas_acumulam(tmp_path):
    for esperado in (1, 2, 3):
        e = mod_coleta.registrar_falha(tmp_path, codigo="fonte_indisponivel",
                                       detalhe="reset by peer")
        assert e["falhas_seguidas"] == esperado
    assert e["nivel"] == "erro"


def test_sucesso_zera_a_contagem(tmp_path):
    mod_coleta.registrar_falha(tmp_path, codigo="fonte_indisponivel", detalhe="x")
    mod_coleta.registrar_falha(tmp_path, codigo="fonte_indisponivel", detalhe="x")
    e = mod_coleta.registrar_sucesso(tmp_path, ultimo_mes="2026-10")
    assert e["falhas_seguidas"] == 0
    assert e["estado"] == "ok"
    assert e["ultimo_mes_publicado"] == "2026-10"


def test_falha_preserva_a_data_do_ultimo_sucesso(tmp_path):
    """E a data que o painel exibe para dizer de quando e o numero na tela.

    Perde-la na primeira falha deixaria o aviso de dado velho sem a unica
    informacao que o torna util.
    """
    ok = mod_coleta.registrar_sucesso(tmp_path, ultimo_mes="2026-10")
    e = mod_coleta.registrar_falha(tmp_path, codigo="layout_csv", detalhe="x")
    assert e["ultimo_sucesso"] == ok["ultimo_sucesso"]
    assert e["ultimo_mes_publicado"] == "2026-10"


def test_estado_ilegivel_nao_derruba_a_rotina(tmp_path):
    """coleta.json e metadado sobre a coleta, nao dado. Corromper o arquivo
    perde a contagem, nao o pipeline."""
    mod_coleta.caminho(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    mod_coleta.caminho(tmp_path).write_text("{lixo", encoding="utf-8")
    e = mod_coleta.registrar_falha(tmp_path, codigo="layout_csv", detalhe="x")
    assert e["falhas_seguidas"] == 1


def test_escrita_e_idempotente(tmp_path):
    """Rodada que nao muda nada nao pode gerar commit."""
    mod_coleta.registrar_sucesso(tmp_path, ultimo_mes="2026-10")
    antes = mod_coleta.caminho(tmp_path).stat().st_mtime_ns
    texto = mod_coleta.caminho(tmp_path).read_text(encoding="utf-8")
    mod_coleta._escrever(tmp_path, mod_coleta.carregar(tmp_path))
    assert mod_coleta.caminho(tmp_path).stat().st_mtime_ns == antes
    assert mod_coleta.caminho(tmp_path).read_text(encoding="utf-8") == texto


def test_nao_sobra_arquivo_temporario(tmp_path):
    mod_coleta.registrar_sucesso(tmp_path)
    assert not list(tmp_path.glob("*.tmp"))


def test_dias_desde_o_ultimo_sucesso():
    """O numero que o painel mostra. 05/11 a 05/12 foram 30 dias de silencio."""
    e = {"ultimo_sucesso": "2026-11-05T12:00:44Z"}
    assert mod_coleta.dias_desde(e, datetime(2026, 12, 5, 13, 0, tzinfo=UTC)) == 30


def test_dias_desde_sem_sucesso_nenhum_e_none():
    assert mod_coleta.dias_desde({}) is None


def test_erro_desconhecido_nao_escala_como_se_fosse_rede():
    """Achado ao escrever este arquivo: na primeira versao a regra era "tudo
    que nao e integridade escala", e um bug novo terminava o job VERDE, como
    se fosse oscilacao de rede. Erro desconhecido e justamente o caso em que
    menos se pode presumir que esperar resolve."""
    assert mod_coleta.nivel("erro_nao_classificado", 1) == "erro"


def test_mensagem_desconhecida_nao_ganha_rotulo_inventado():
    """Rotulo errado e pior do que rotulo ausente: manda olhar o lugar errado."""
    assert mod_coleta.classificar_mensagem("coisa nunca vista") == "erro_nao_classificado"


def test_mojibake_e_reconhecido_pela_mensagem():
    """leitura.py nao importa update_dashboard (seria circular), entao a trava
    de mojibake chega como RuntimeError comum e e classificada pelo texto."""
    assert mod_coleta.classificar_mensagem(
        "mojibake em 3 valor(es) de cabecalho apos decodificar") == "mojibake"


# --- integracao com o main() ------------------------------------------------

def test_fonte_indisponivel_degrada_e_o_job_termina_verde(tmp_path, monkeypatch):
    """O caso do run #26: oito ConnectionResetError seguidos.

    Terminar vermelho ali e dar a uma oscilacao de rede o mesmo peso de um
    layout mudado. O data.js fica intacto e o painel passa a avisar.
    """
    monkeypatch.setattr(ud, "DIR_DADOS", tmp_path)
    monkeypatch.setattr(ud, "_executar", _cai(ud.FonteIndisponivel("ANP indisponível: 8 falharam")))
    assert ud.main() == 0
    e = mod_coleta.carregar(tmp_path)
    assert e["codigo"] == "fonte_indisponivel"
    assert e["estado"] == "degradado"
    assert e["data_js_tocado"] is False


def test_fonte_indisponivel_pela_terceira_vez_reprova(tmp_path, monkeypatch):
    monkeypatch.setattr(ud, "DIR_DADOS", tmp_path)
    monkeypatch.setattr(ud, "_executar", _cai(ud.FonteIndisponivel("ANP indisponível")))
    assert ud.main() == 0
    assert ud.main() == 0
    assert ud.main() == 1
    assert mod_coleta.carregar(tmp_path)["estado"] == "falha"


def test_trava_de_layout_reprova_na_primeira(tmp_path, monkeypatch):
    monkeypatch.setattr(ud, "DIR_DADOS", tmp_path)
    monkeypatch.setattr(ud, "_executar", _cai(ud.Trava("layout_csv", "11 colunas")))
    assert ud.main() == 1
    e = mod_coleta.carregar(tmp_path)
    assert e["titulo"] == "O layout do CSV da ANP mudou"
    assert e["detalhe"] == "11 colunas"


def test_erro_sem_codigo_ainda_registra_a_mensagem(tmp_path, monkeypatch):
    """Nem toda trava do repositorio carrega codigo. A mensagem crua ja e
    muito mais do que a string fixa do e-mail antigo."""
    monkeypatch.setattr(ud, "DIR_DADOS", tmp_path)
    monkeypatch.setattr(ud, "_executar", _cai(ValueError("algo inesperado")))
    assert ud.main() == 1
    e = mod_coleta.carregar(tmp_path)
    assert e["codigo"] == "erro_nao_classificado"
    assert "algo inesperado" in e["detalhe"]


def _membros_em_dobro():
    mod_membros.conferir_sem_sobreposicao({"a": ["2024-01"], "b": ["2024-01"]})


def _buraco_no_membro():
    mod_membros.conferir_contiguidade("a", ["2024-01", "2024-03"])


def _produto_perdeu_anos():
    mod_cobertura.conferir_contra_anterior(
        {"inicio_comparavel": "2015-01"}, {"cobertura": {"inicio_comparavel": "2010-02"}})


def _alias_com_erro_de_digitacao():
    mod_agentes.aplicar({("2024-01", "VIBRA", "SP", "TRR", "Diesel B"): 1.0}, {"VIBRA": "VIBAR"})


@pytest.mark.parametrize("trava, codigo", [
    (_membros_em_dobro, "zip_reorganizado"),
    (_buraco_no_membro, "arquivo_incompleto"),
    (_produto_perdeu_anos, "cobertura_encolheu"),
    (_alias_com_erro_de_digitacao, "mapa_de_agentes"),
])
def test_trava_dos_modulos_chega_ao_email_com_nome(trava, codigo, tmp_path, monkeypatch):
    """Ate 01/2027 estas quatro chegavam como "erro não classificado"."""
    monkeypatch.setattr(ud, "DIR_DADOS", tmp_path)
    monkeypatch.setattr(ud, "_executar", trava)
    assert ud.main() == 1
    estado = mod_coleta.carregar(tmp_path)
    assert estado["codigo"] == codigo
    assert estado["titulo"] == mod_coleta.TITULOS[codigo]
    assert resumo_falha.ACOES[codigo] in resumo_falha.corpo_html(estado, 3)


def test_todo_codigo_tem_titulo_e_acao():
    assert set(mod_coleta.TITULOS) == set(resumo_falha.ACOES)
    assert mod_coleta.CODIGOS_DE_INTEGRIDADE <= set(mod_coleta.TITULOS)


def _cai(exc):
    def _falhar():
        raise exc
    return _falhar


# --- o e-mail de falha ------------------------------------------------------

def test_email_nomeia_a_trava_em_vez_de_listar_hipoteses(tmp_path, monkeypatch):
    """O defeito que originou este trabalho: o e-mail dizia "se a falha veio de
    uma das travas" e listava as tres. Agora ele diz qual foi."""
    import resumo_falha
    monkeypatch.setattr(resumo_falha, "DIR_DADOS", tmp_path)
    mod_coleta.registrar_falha(
        tmp_path, codigo="layout_csv",
        detalhe="CSV da ANP tem 11 colunas — não são nem as 11 nem as >= 12")
    s = resumo_falha.saidas(mod_coleta.carregar(tmp_path), 30)
    assert "layout do CSV da ANP mudou" in s["assunto"]
    assert "se a falha veio" not in s["corpo"].lower()
    assert "11 colunas" in s["corpo"]


def test_email_afirma_o_destino_do_data_js_sem_condicional(tmp_path):
    import resumo_falha
    mod_coleta.registrar_falha(tmp_path, codigo="layout_csv", detalhe="x")
    corpo = resumo_falha.corpo_html(mod_coleta.carregar(tmp_path), 3)
    assert "NÃO foi alterado" in corpo
    assert " SE " not in corpo.upper().replace("SE A ROTINA", "")


def test_email_diz_o_que_fazer_e_a_acao_muda_com_a_trava(tmp_path):
    import resumo_falha
    mod_coleta.registrar_falha(tmp_path, codigo="fonte_indisponivel", detalhe="reset")
    rede = resumo_falha.corpo_html(mod_coleta.carregar(tmp_path), 1)
    mod_coleta.registrar_sucesso(tmp_path)
    mod_coleta.registrar_falha(tmp_path, codigo="layout_csv", detalhe="colunas")
    layout = resumo_falha.corpo_html(mod_coleta.carregar(tmp_path), 1)
    assert "bloqueio de borda" in rede
    assert "Diagnostico do zip" in layout
    assert rede != layout


def test_email_mostra_a_idade_do_dado_publicado(tmp_path):
    """"O painel está mostrando outubro" só vira informação com a idade junto."""
    import resumo_falha
    mod_coleta.registrar_sucesso(tmp_path, ultimo_mes="2026-10")
    mod_coleta.registrar_falha(tmp_path, codigo="layout_csv", detalhe="x")
    corpo = resumo_falha.corpo_html(mod_coleta.carregar(tmp_path), 30)
    assert "2026-10" in corpo and "30 dia(s)" in corpo


def test_email_escapa_html_do_detalhe(tmp_path):
    """O detalhe vem de mensagem de erro, que pode trazer < e >."""
    import resumo_falha
    mod_coleta.registrar_falha(tmp_path, codigo="layout_csv",
                               detalhe="esperado >= 12 <script>")
    corpo = resumo_falha.corpo_html(mod_coleta.carregar(tmp_path), None)
    assert "<script>" not in corpo
    assert "&lt;script&gt;" in corpo


def test_saidas_cabem_numa_linha_do_github_output(tmp_path):
    """$GITHUB_OUTPUT e chave=valor por linha: valor com quebra derrubaria o passo."""
    import resumo_falha
    mod_coleta.registrar_falha(tmp_path, codigo="layout_csv",
                               detalhe="linha um\nlinha dois")
    for valor in resumo_falha.saidas(mod_coleta.carregar(tmp_path), 1).values():
        assert "\n" not in str(valor).replace(chr(10), " ")


def test_sem_estado_gravado_o_email_nao_inventa_a_causa(tmp_path, monkeypatch, capsys):
    import resumo_falha
    monkeypatch.setattr(resumo_falha, "DIR_DADOS", tmp_path / "vazio")
    resumo_falha.main()
    saida = capsys.readouterr().out
    assert "erro_nao_classificado" in saida
    assert "antes de registrar o estado" in saida


def test_rodada_boa_so_emite_nivel_ok(tmp_path, monkeypatch, capsys):
    """O workflow decide o e-mail pelo nivel; montar corpo de falha para uma
    rodada que deu certo seria so ruido."""
    import resumo_falha
    monkeypatch.setattr(resumo_falha, "DIR_DADOS", tmp_path)
    mod_coleta.registrar_sucesso(tmp_path, ultimo_mes="2026-10")
    resumo_falha.main()
    assert capsys.readouterr().out.strip() == "nivel=ok"
