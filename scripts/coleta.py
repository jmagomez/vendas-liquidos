"""Estado da coleta, gravado a CADA rodada -- inclusive quando ela falha.

Antes deste modulo, uma rodada que caia nao deixava rastro nenhum no
repositorio. O data.js ficava intacto, o que esta certo, e o painel seguia
mostrando o ultimo mes coletado como se fosse o corrente, o que nao esta. O
e-mail de falha era uma string fixa:

    "O data.js NAO foi alterado SE a falha veio de uma das travas de
     integridade (layout do CSV, regressao de meses, mes fechado encolhendo)."

Esse "se" e o defeito. Quem recebia o e-mail nao sabia qual trava disparou,
nem se o artefato publicado ainda valia, e tinha de abrir o log para
descobrir. Entre 05/11/2026 e 05/12/2026 a rotina falhou quatro vezes por
DUAS causas diferentes e ninguem percebeu que eram duas.

data/coleta.json responde as tres perguntas que importam quando a rotina
falha: o que falhou, desde quando, e se o dado publicado ainda vale.

A escada de severidade vem da convencao do conjunto: "nao consegui coletar"
nao e "coletei e o dado esta errado".

  - fonte indisponivel (rede, 5xx): e espera. Uma ou duas rodadas sao AVISO e
    o job termina verde; da terceira em diante vira ERRO. Alarme que toca a
    cada tropeco de rede ensina a ignorar o alarme.
  - trava de integridade (layout, regressao, encolhimento): exige gente desde
    a primeira vez. Esperar nao conserta layout que mudou.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

NOME = "coleta.json"

# A partir de quantas falhas seguidas de REDE o aviso vira erro. Tres porque a
# rotina roda duas vezes por mes: tres falhas seguidas ja sao mais de um mes
# sem dado novo, e nessa altura o silencio e que seria o problema.
FALHAS_PARA_ERRO = 3

# Travas de integridade: a reacao nunca e esperar.
CODIGOS_DE_INTEGRIDADE = frozenset({
    "layout_csv",
    "regressao_de_meses",
    "mes_fechado_encolheu",
    "mojibake",
    "arquivo_incompleto",
    "zip_reorganizado",
    "endereco_recusado",
    "cobertura_encolheu",
    "mapa_de_agentes",
})

# Unico codigo que tem direito a escada. A lista e de inclusao, e nao de
# exclusao, de proposito: na primeira versao deste modulo a regra era "tudo
# que nao e integridade escala", e um erro NAO CLASSIFICADO -- um bug novo,
# uma excecao que ninguem previu -- terminava o job verde, tratado como se
# fosse oscilacao de rede. Erro desconhecido e o caso em que menos se pode
# presumir que esperar resolve.
CODIGOS_QUE_ESCALAM = frozenset({"fonte_indisponivel"})

TITULOS = {
    "fonte_indisponivel": "A ANP não respondeu",
    "layout_csv": "O layout do CSV da ANP mudou",
    "regressao_de_meses": "A série encolheu em relação ao artefato publicado",
    "mes_fechado_encolheu": "Um mês já consolidado mudou de volume",
    "mojibake": "O texto do CSV veio corrompido na decodificação",
    "arquivo_incompleto": "O arquivo da ANP veio incompleto",
    "zip_reorganizado": "A ANP reorganizou os arquivos do zip",
    "endereco_recusado": "A ANP respondeu, mas não entregou o arquivo",
    "cobertura_encolheu": "Um produto perdeu cobertura na série",
    "mapa_de_agentes": "O mapa de nomes de agentes precisa de revisão",
    "erro_nao_classificado": "A rotina caiu por um erro não classificado",
}


class Trava(RuntimeError):
    """Trava de integridade que disparou, com o nome do que disparou.

    Ate 12/2026 toda trava era um RuntimeError de mensagem livre, e o e-mail
    de falha dizia apenas "se a falha veio de uma das travas de integridade
    (layout do CSV, regressao de meses, mes fechado encolhendo)" -- sem saber
    qual das tres, nem se o data.js havia sido tocado. O `codigo` existe para
    que o e-mail e o painel NOMEIEM a trava em vez de listar as hipoteses.

    Os codigos sao as chaves de TITULOS, que e quem transforma isto em texto
    para humano. Vale para todos os modulos da rotina: ate 01/2027 as travas de
    membros.py, cobertura.py e agentes.py eram RuntimeError sem codigo, e o
    e-mail as chamava de "erro não classificado".
    """

    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo


class FonteIndisponivel(Trava):
    """A ANP nao respondeu. Severidade diferente de "o dado esta errado".

    Rede caida e espera; layout mudado e trabalho. Misturar as duas foi o que
    fez a rodada #26 (28/11/2026, oito ConnectionResetError seguidos) terminar
    vermelha do mesmo jeito que a #27, que era um problema de verdade.
    """

    def __init__(self, mensagem: str):
        super().__init__("fonte_indisponivel", mensagem)


def classificar_mensagem(mensagem: str) -> str:
    """Codigo de uma excecao que nao carrega `codigo` proprio.

    So reconhece o que da para reconhecer sem chutar. O resto fica
    "erro_nao_classificado" e o e-mail mostra a mensagem crua, que ja e muito
    mais do que a string fixa que havia antes. Nao invente categoria: rotulo
    errado e pior do que rotulo ausente, porque manda a pessoa olhar o lugar
    errado.
    """
    m = (mensagem or "").lower()
    if "mojibake" in m or "nao consegui decodificar" in m:
        return "mojibake"
    return "erro_nao_classificado"


def agora_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def caminho(dir_dados: Path) -> Path:
    return Path(dir_dados) / NOME


def carregar(dir_dados: Path) -> dict:
    p = caminho(dir_dados)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # Estado ilegivel nao pode derrubar a rotina: ele e metadado sobre a
        # coleta, nao dado. Perde-se a contagem de falhas, nao o pipeline.
        return {}


def nivel(codigo: str, falhas_seguidas: int) -> str:
    """aviso enquanto esperar for a reacao certa; erro quando exigir gente."""
    if codigo not in CODIGOS_QUE_ESCALAM:
        return "erro"
    return "erro" if falhas_seguidas >= FALHAS_PARA_ERRO else "aviso"


def _escrever(dir_dados: Path, estado: dict) -> dict:
    p = caminho(dir_dados)
    p.parent.mkdir(parents=True, exist_ok=True)
    texto = json.dumps(estado, ensure_ascii=False, indent=2) + "\n"
    if p.is_file() and p.read_text(encoding="utf-8") == texto:
        return estado          # escrita idempotente
    temporario = p.with_suffix(p.suffix + ".tmp")
    temporario.write_text(texto, encoding="utf-8", newline="\n")
    temporario.replace(p)
    return estado


def registrar_sucesso(dir_dados: Path, *, ultimo_mes: str | None = None,
                      run: str | None = None) -> dict:
    """Zera a contagem. Guarda quando foi a ultima coleta que deu certo."""
    quando = agora_iso()
    return _escrever(dir_dados, {
        "estado": "ok",
        "nivel": "ok",
        "ultima_tentativa": quando,
        "ultimo_sucesso": quando,
        "falhas_seguidas": 0,
        "ultimo_mes_publicado": ultimo_mes,
        "run": run,
    })


def registrar_falha(dir_dados: Path, *, codigo: str, detalhe: str,
                    data_js_tocado: bool = False, run: str | None = None) -> dict:
    """Acumula a falha e devolve o estado, ja com o nivel decidido."""
    antes = carregar(dir_dados)
    seguidas = int(antes.get("falhas_seguidas") or 0) + 1
    n = nivel(codigo, seguidas)
    return _escrever(dir_dados, {
        "estado": "degradado" if n == "aviso" else "falha",
        "nivel": n,
        "ultima_tentativa": agora_iso(),
        # Preservado de proposito: e a data que o painel exibe para dizer de
        # quando e o numero que esta na tela.
        "ultimo_sucesso": antes.get("ultimo_sucesso"),
        "falhas_seguidas": seguidas,
        "ultimo_mes_publicado": antes.get("ultimo_mes_publicado"),
        "codigo": codigo,
        "titulo": TITULOS.get(codigo, TITULOS["erro_nao_classificado"]),
        "detalhe": detalhe.strip(),
        "data_js_tocado": data_js_tocado,
        "run": run,
    })


def dias_desde(estado: dict, hoje: datetime | None = None) -> int | None:
    """Dias corridos desde a ultima coleta bem-sucedida, ou None se nunca houve.

    `hoje` e injetavel para o teste nao depender do relogio.
    """
    iso = estado.get("ultimo_sucesso")
    if not iso:
        return None
    try:
        quando = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    return ((hoje or datetime.now(UTC)) - quando).days


def linha_de_log(estado: dict) -> str:
    """Uma linha para o log do runner, com o que o e-mail vai repetir."""
    if estado.get("estado") == "ok":
        return "[coleta] ok"
    return (f"[coleta] {estado.get('nivel')}: {estado.get('titulo')} "
            f"({estado.get('falhas_seguidas')}ª falha seguida; "
            f"último sucesso: {estado.get('ultimo_sucesso') or 'nunca'})")
