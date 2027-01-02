"""Transforma data/coleta.json no corpo do e-mail de falha.

O e-mail antigo era uma string fixa dentro do workflow:

    "A rotina do dashboard de vendas ANP falhou. O data.js NAO foi alterado
     SE a falha veio de uma das travas de integridade (layout do CSV,
     regressao de meses, mes fechado encolhendo)."

Tres defeitos num paragrafo. Ele listava hipoteses em vez de dizer o que
houve; condicionava o destino do data.js a um "se" que quem recebe nao tem
como resolver; e era identico para rede fora do ar e para layout mudado, que
exigem reacoes opostas -- esperar contra ir olhar o site da ANP. Entre
05/11/2026 e 05/12/2026 a rotina falhou quatro vezes por DUAS causas
diferentes e os quatro e-mails foram iguais.

Escreve pares chave=valor em stdout, no formato do $GITHUB_OUTPUT, como o
resumo_email.py faz para a rodada bem-sucedida.
"""
import sys
from pathlib import Path

import coleta as mod_coleta

BASE = Path(__file__).resolve().parents[1]
DIR_DADOS = BASE / "data"

# O que fazer, por codigo. Alarme sem acao possivel ensina a ignorar o alarme;
# alarme com acao escrita economiza a meia hora de abrir o log e reconstruir o
# raciocinio.
ACOES = {
    "fonte_indisponivel": (
        "Confira se a origem está no ar: "
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/arquivos/mdpg/liquidos.zip "
        "Se ela responde no navegador e não no runner, é bloqueio de borda contra o "
        "IP do GitHub, e nenhuma quantidade de paciência resolve — nesse caso a saída "
        "é rodar o workflow de outro lugar, não mexer no código."
    ),
    "layout_csv": (
        "Rode o workflow \"Diagnostico do zip da ANP (read-only)\": ele mede os membros "
        "do zip e imprime o cabeçalho de cada um sem escrever nada. Compare com "
        "scripts/membros.py (LAYOUT_11, CABECALHO_11_ESPERADO) e com as constantes "
        "COL_* de scripts/update_dashboard.py antes de mudar qualquer índice."
    ),
    "regressao_de_meses": (
        "A ANP provavelmente republicou o arquivo truncado. NÃO afrouxe o limiar para a "
        "rotina passar: confira no próprio zip quantos meses cada membro traz. Se o "
        "encolhimento for real e definitivo, a mudança precisa de um teste que falhe "
        "antes e passe depois."
    ),
    "mes_fechado_encolheu": (
        "Um mês já consolidado mudou de volume. Pode ser revisão legítima da ANP ou "
        "arquivo pela metade. Compare o mês citado no zip novo com o valor do data.js "
        "publicado antes de decidir."
    ),
    "mojibake": (
        "O encoding do arquivo mudou de novo (já aconteceu no run #17, quando a ANP "
        "passou de latin-1 para UTF-8). Veja scripts/leitura.py: a detecção é "
        "automática, então mojibake aqui significa um encoding que ela ainda não cobre."
    ),
    "arquivo_incompleto": (
        "O zip trouxe membro vazio, com buraco ou com meses demais pela metade. Costuma "
        "ser publicação em andamento: rode de novo no dia seguinte. Se repetir, rode o "
        "\"Diagnostico do zip da ANP (read-only)\" e compare os meses de cada membro."
    ),
    "zip_reorganizado": (
        "A divisão dos meses entre os arquivos do zip mudou (mês em dois membros, lacuna "
        "nova ou nenhum membro de vendas). Rode o \"Diagnostico do zip da ANP "
        "(read-only)\" e ajuste scripts/membros.py às faixas novas; somar dois membros "
        "com o mesmo mês dobraria o volume."
    ),
    "endereco_recusado": (
        "Abra https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos "
        "no navegador e procure o arquivo de vendas de combustíveis líquidos. Se o endereço do zip "
        "mudou (404 ou 410), atualize URL_ZIP e URL_CSV em scripts/update_dashboard.py. Se for 403, "
        "a ANP recusou o robô: peça a liberação a ela, sem disfarçar quem baixa."
    ),
    "cobertura_encolheu": (
        "Um produto deixou de aparecer em anos que já estavam cobertos. Confira no zip se "
        "ele sumiu, mudou de nome ou de arquivo, antes de tocar em scripts/cobertura.py."
    ),
    "mapa_de_agentes": (
        "O problema está no mapa de nomes do repositório, não na ANP: corrija o nome "
        "citado acima no arquivo de aliases e rode de novo."
    ),
    "erro_nao_classificado": (
        "Sem categoria conhecida — leia a mensagem acima e o log da rodada. Se for uma "
        "falha que vale nomear, acrescente o código em scripts/coleta.py (TITULOS) e "
        "levante uma Trava no ponto onde ela nasce."
    ),
}


def assunto(estado: dict) -> str:
    marca = "⚠️" if estado.get("nivel") == "aviso" else "🛑"
    seguidas = estado.get("falhas_seguidas") or 1
    sufixo = f" ({seguidas}ª seguida)" if seguidas > 1 else ""
    return f"{marca} Vendas ANP: {estado.get('titulo', 'falha')}{sufixo}"


def corpo_html(estado: dict, dias: int | None) -> str:
    codigo = estado.get("codigo", "erro_nao_classificado")
    tocado = estado.get("data_js_tocado")
    # Afirmacao, nao hipotese: o data.js so e escrito no fim da rotina, depois
    # de todas as travas, e quem registra a falha sabe se chegou la.
    destino = ("<b>O data.js NÃO foi alterado</b> — o painel segue publicando o "
               "último dado bom." if not tocado else
               "<b>Atenção: o data.js chegou a ser alterado</b> antes da falha. "
               "Confira o que foi publicado.")
    idade = ""
    if dias is not None:
        idade = (f"<li>Último dado bom: <b>{estado.get('ultimo_mes_publicado') or 'n/d'}</b>, "
                 f"coletado há <b>{dias} dia(s)</b> ({estado.get('ultimo_sucesso')})</li>")
    elif not estado.get("ultimo_sucesso"):
        idade = "<li>Não há registro de coleta bem-sucedida anterior</li>"

    return (
        f"<h2>{estado.get('titulo')}</h2>"
        f"<p>{destino}</p>"
        f"<ul>"
        f"<li>Código da trava: <code>{codigo}</code></li>"
        f"<li>Falhas seguidas: <b>{estado.get('falhas_seguidas')}</b> "
        f"(nível <b>{estado.get('nivel')}</b>)</li>"
        f"{idade}"
        f"</ul>"
        f"<p><b>O que a rotina viu:</b></p>"
        f"<pre style=\"white-space:pre-wrap;background:#f6f8fa;padding:10px;"
        f"border-radius:6px\">{_escapar(estado.get('detalhe') or '')}</pre>"
        f"<p><b>O que fazer:</b> {ACOES.get(codigo, ACOES['erro_nao_classificado'])}</p>"
    )


def _escapar(t: str) -> str:
    return (t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def saidas(estado: dict, dias: int | None) -> dict:
    return {
        "nivel": estado.get("nivel", "erro"),
        "codigo": estado.get("codigo", "erro_nao_classificado"),
        "assunto": assunto(estado),
        "corpo": corpo_html(estado, dias),
    }


def main():
    estado = mod_coleta.carregar(DIR_DADOS)
    if estado.get("estado") == "ok":
        # Rodada boa: o workflow decide pelo nivel qual e-mail manda, e nao
        # faz sentido montar corpo de falha para uma rodada que deu certo.
        print("nivel=ok")
        return 0
    if not estado:
        # Sem estado gravado nao da para dizer nada de util; melhor um e-mail
        # honestamente vago do que um que invente a causa.
        estado = {"nivel": "erro", "codigo": "erro_nao_classificado",
                  "titulo": "A rotina falhou antes de registrar o estado",
                  "detalhe": "data/coleta.json não existe ou está ilegível.",
                  "falhas_seguidas": 1}
    for chave, valor in saidas(estado, mod_coleta.dias_desde(estado)).items():
        # Valor multilinha quebraria o formato chave=valor do $GITHUB_OUTPUT.
        print(f"{chave}={str(valor).replace(chr(10), ' ')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
