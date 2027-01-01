"""Atualiza data.js do dashboard: baixa o CSV de vendas de combustíveis
líquidos da ANP (Liquidos_Vendas_Atual.csv), agrega por mês, companhia,
UF de destino, mercado destinatário e produto, e grava data.js compacto."""
import csv
import hashlib
import io
import os
import random
import statistics
import time
import zipfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import agentes as mod_agentes
import cobertura as mod_cobertura
import coleta as mod_coleta
import data_js
import leitura
import membros as mod_membros
import requests


class Trava(RuntimeError):
    """Trava de integridade que disparou, com o nome do que disparou.

    Ate 12/2026 toda trava era um RuntimeError de mensagem livre, e o e-mail
    de falha dizia apenas "se a falha veio de uma das travas de integridade
    (layout do CSV, regressao de meses, mes fechado encolhendo)" -- sem saber
    qual das tres, nem se o data.js havia sido tocado. O `codigo` existe para
    que o e-mail e o painel NOMEIEM a trava em vez de listar as hipoteses.

    Os codigos estao em scripts/coleta.py (TITULOS), que e quem transforma
    isto em texto para humano.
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


URL_ZIP = ("https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/"
           "arquivos/mdpg/liquidos.zip")
URL_CSV = ("https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/"
           "arquivos/mdpg/liquidos.zip/Liquidos_Vendas_Atual.csv")
ALVO_CSV = "Liquidos_Vendas_Atual.csv"
BASE = Path(__file__).resolve().parents[1]
OUT = BASE / "data.js"
# Onde moram os artefatos que o painel novo le (cubos, meta) e, agora, o
# estado da coleta.
DIR_DADOS = BASE / "data"
# Mapa de aliases de agente regulado. Vazio por padrao: cada entrada muda
# numero publicado e exige decisao humana registrada (ver scripts/agentes.py).
ALIASES = Path(__file__).resolve().parent / "aliases_agentes.json"

# --- Politica de retry do download -----------------------------------------
# Os runs #24 e #25 (2026-11-22) morreram em 2m44s cada, as OITO tentativas com
# `ConnectionResetError(104)` no zip E na URL direta: o servidor da ANP estava
# derrubando a conexao, nao devolvendo erro. A politica antiga — 4 tentativas,
# backoff 10/20/40 — gastava 70 segundos de espera e desistia. Para uma origem
# que cai por minutos ou horas, 70 segundos nao e paciencia, e so um numero.
#
# A politica agora e por ORCAMENTO DE TEMPO, nao por contagem: tenta ate gastar
# `ORCAMENTO` de relogio ou esgotar `TENTATIVAS`, o que vier primeiro. O teto
# existe porque o job tem `timeout-minutes: 45` — estourar o relogio do runner
# mataria a rotina sem e-mail de falha e sem log legivel, que e pior do que
# falhar rapido.
TENTATIVAS = 8
ESPERA_BASE = 15.0        # segundos; dobra a cada tentativa
ESPERA_MAX = 180.0        # teto por espera: dobrar sem teto vira ociosidade
JITTER = 0.25             # +/- 25% para os dois crons nao baterem em sincronia
ORCAMENTO = 25 * 60       # relogio total de tentativas, contra os 45 min do job

# (conexao, leitura). O timeout unico de 300s era o de LEITURA tambem na
# conexao: com a origem fora do ar, cada tentativa segurava 5 minutos antes de
# desistir, e 8 tentativas assim estourariam o job. 30s para conectar e
# generoso para um servidor vivo e rapido para um morto.
TIMEOUT = (30, 300)
HEADERS = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/126.0 Safari/537.36")}


def _get(url):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.content


def espera_da_tentativa(tentativa: int, aleatorio=random.random) -> float:
    """Backoff exponencial com teto e jitter, em segundos.

    `tentativa` e 1-based e conta a ESPERA ANTES dela: a primeira nao espera.
    O jitter existe porque dois crons (dias 5 e 28) mais um dispatch manual
    podem cair na mesma janela; sem ele, as tentativas de todos batem no mesmo
    segundo e a origem ja fragilizada leva tres rajadas sincronizadas.
    """
    if tentativa <= 1:
        return 0.0
    bruta = min(ESPERA_BASE * 2 ** (tentativa - 2), ESPERA_MAX)
    return bruta * (1 + JITTER * (2 * aleatorio() - 1))


def classificar_falha(exc: BaseException) -> str:
    """Nome curto do MODO de falha, para o log dizer o que houve.

    "indisponivel apos N tentativas" nao distingue origem fora do ar de URL
    que mudou — e a reacao e oposta: esperar, contra ir olhar o site. Estes
    rotulos aparecem no log de cada tentativa e no erro final.
    """
    if isinstance(exc, requests.HTTPError):
        codigo = getattr(getattr(exc, "response", None), "status_code", "?")
        return f"http {codigo}"
    if isinstance(exc, requests.ConnectTimeout):
        return "timeout de conexao"
    if isinstance(exc, requests.ReadTimeout):
        return "timeout de leitura"
    if isinstance(exc, requests.ConnectionError):
        # Inclui o ConnectionResetError(104) dos runs #24 e #25.
        return ("conexao derrubada pela origem"
                if "reset by peer" in str(exc).lower() else "falha de conexao")
    return type(exc).__name__


def _extrair_do_zip(blob):
    """Todos os membros da familia de vendas, em ordem de nome.

    Ate out/2026 bastava o _Atual: ele trazia a serie inteira. A ANP
    encurtou essa janela para 33 meses e moveu o resto para membros
    historicos do MESMO zip (ver scripts/membros.py e o run #19).
    Ignora-los significaria publicar 33 meses no lugar de 225.
    """
    zf = zipfile.ZipFile(io.BytesIO(blob))
    achados = [n for n in sorted(zf.namelist())
               if mod_membros.e_membro_de_vendas(n)]
    if not achados:
        raise RuntimeError(
            f"nenhum membro Liquidos_Vendas_* no zip ({zf.namelist()[:10]})")
    print(f"[update] membros de vendas no zip: {achados}")
    return [(n, zf.read(n)) for n in achados]


def _interpretar(blob):
    """Zip ou CSV, decidido pelos BYTES e nao pela URL que os devolveu.

    As duas URLs ja devolveram as duas coisas: a do zip pode responder o CSV
    direto, e a "do CSV" e um caminho dentro do proprio .zip, que o servidor
    pode servir como o pacote inteiro. Decidir pela URL e confiar no rotulo;
    o magico `PK` e o dado. Sem isto, bytes de zip chegariam ao parser de CSV
    e a rotina morreria dizendo "campo nao numerico" — erro verdadeiro,
    diagnostico inutil.
    """
    if blob[:2] == b"PK":
        return _extrair_do_zip(blob)
    # CSV solto: so o _Atual, que hoje cobre 33 meses. Nao da para sustentar a
    # serie com ele sozinho; quem barra e o teto de meses herdados, com
    # mensagem explicita.
    return [(ALVO_CSV, blob)]


def baixar(dormir=time.sleep, agora=time.monotonic, aleatorio=random.random):
    """Baixa o CSV: preferindo o pacote liquidos.zip; fallback na URL direta.

    Tenta ate gastar ORCAMENTO de relogio ou TENTATIVAS, o que vier primeiro.
    Nao espera uma vez que a proxima espera nao caberia no orcamento: dormir
    para depois desistir e so atrasar o e-mail de falha.

    `dormir`, `agora` e `aleatorio` sao injetaveis para o teste poder provar a
    politica sem gastar 25 minutos de relogio de verdade.
    """
    limite = agora() + ORCAMENTO
    modos, ultima_falha = [], None
    for tentativa in range(1, TENTATIVAS + 1):
        espera = espera_da_tentativa(tentativa, aleatorio)
        if espera:
            if agora() + espera >= limite:
                ultima_falha = (f"{ultima_falha} | orcamento de "
                                f"{ORCAMENTO // 60} min esgotado")
                break
            print(f"[update] tentativa {tentativa}/{TENTATIVAS} em "
                  f"{espera:.0f}s ({ultima_falha})", flush=True)
            dormir(espera)
        try:
            return _interpretar(_get(URL_ZIP))
        except Exception as exc:
            modos.append(classificar_falha(exc))
            ultima_falha = f"zip: {classificar_falha(exc)}: {str(exc)[:100]}"
        try:
            return _interpretar(_get(URL_CSV))
        except Exception as exc:
            modos.append(classificar_falha(exc))
            ultima_falha = (f"{ultima_falha} | csv: {classificar_falha(exc)}: "
                            f"{str(exc)[:100]}")
        if agora() >= limite:
            ultima_falha = f"{ultima_falha} | orcamento esgotado"
            break
    resumo = ", ".join(f"{m} x{modos.count(m)}" for m in dict.fromkeys(modos))
    raise FonteIndisponivel(
        f"ANP indisponível: {len(modos)} requisição(ões) falharam em "
        f"{agora() - (limite - ORCAMENTO):.0f}s [{resumo}]. Última: {ultima_falha}")


# Posicoes das colunas no CSV da ANP. A ANP nao documenta um layout estavel,
# entao lemos por indice, conferimos o cabecalho e validamos cada linha (ver
# `agregar`): se uma coluna for inserida ou reordenada, a rotina cai em vez de
# gravar numeros errados em silencio. Cabecalho lido do proprio arquivo em
# 2026-08:
# "Ano";"Mes";"Agente Regulado";"Codigo do Produto";"Nome do Produto";
# "Descricao do Produto";"Regiao Origem";"UF Origem";"Regiao Destinatario";
# "UF Destino";"Mercado Destinatario";"Quantidade de Produto (mil m3)"
#
# Usamos a coluna 4 ("Nome do Produto": Diesel B, Gasolina C, Etanol Hidratado,
# Oleo Comb.) e nao a 5 ("Descricao do Produto"), que separa comum/aditivada e
# multiplicaria as combinacoes sem responder nenhuma pergunta que o dashboard faca.
COL_ANO, COL_MES, COL_COMP, COL_PROD, COL_UF, COL_MKT, COL_QTD = 0, 1, 2, 4, 9, 10, 11
N_COLUNAS_MIN = 12

# Conferencia do cabecalho por conteudo, e nao so por contagem. Contar colunas
# pega insercao no fim; nao pega REORDENACAO entre duas colunas numericas -- ano
# e mes trocados, por exemplo, passariam por toda a validacao por linha (os dois
# sao inteiros pequenos) e produziriam uma serie inteira deslocada. Comparamos
# uma raiz de cada nome esperado, sem acento e sem pontuacao, para nao quebrar a
# rotina por causa de um "(mil m3)" que virou "(mil m³)".
CABECALHO_ESPERADO = {
    COL_ANO: "ano",
    COL_MES: "mes",
    COL_COMP: "agente",
    COL_PROD: "nome do produto",
    COL_UF: "uf destino",
    COL_MKT: "mercado",
    COL_QTD: "quantidade",
}

# Numero de campos por linha em data.js["rows"]; contrato compartilhado.
CAMPOS = data_js.CAMPOS

# Litros por mil m3. A ANP publicou 2017 em 05/11/2026 com a quantidade em
# LITROS e ponto como separador de milhar, enquanto todo o resto da serie vem
# em mil m3. O fator foi MEDIDO, nao deduzido: a soma de 2017 lida como
# inteiro pt-BR da 115.953.619.100, e o total ja publicado para 2017 era
# 115.953,6 mil m3 -- razao de exatamente 1.000.000, com os dois batendo ate a
# quarta casa. Se a unidade fosse m3, a razao seria 1.000.
# (scripts/inspecionar_zip.py imprime essa conferencia ano a ano.)
LITROS_POR_MIL_M3 = 1_000_000

ANO_MIN, ANO_MAX = 2000, 2100
# Fração máxima de linhas descartadas antes de considerar que o layout mudou.
TOLERANCIA_DESCARTE = 0.01

# --- Deteccao de mes ainda nao consolidado pela ANP -------------------------
# O Liquidos_Vendas_Atual.csv passa a listar o mes corrente assim que o primeiro
# agente entrega sua declaracao, muito antes do prazo regulatorio de envio. Em
# 2026-09-05 o arquivo trazia 2026-08 com 71 mil m3 de tres distribuidoras
# pequenas -- 0,6% de um mes normal, sem Vibra, Ipiranga ou Raizen. As travas
# antigas nao pegavam: elas defendem contra o histórico ENCOLHER, e um mes novo
# incompleto faz o contrário, ADICIONA linhas e um mes. Passavam com folga.
#
# Um mes da ponta e considerado nao consolidado quando o volume OU o numero de
# agentes declarantes fica abaixo de uma fracao da mediana dos meses anteriores.
# Mediana, e nao media, para que um mes parcial ja detectado nao contamine a
# referencia do seguinte.
JANELA_BASE = 12
FATOR_PARCIAL = 0.60
# Quantos meses da ponta podem ser marcados antes de assumirmos que o problema
# nao e a ponta em formacao, e sim o arquivo inteiro.
MAX_MESES_PARCIAIS = 3
# Queda maxima tolerada num mes que JA estava no arquivo anterior. A ANP revisa
# meses fechados, mas na casa de 0,1% (2026-06 foi de 11.507 para 11.515 entre
# duas rodadas). 10% esta muito acima do ruido de revisao e muito abaixo de um
# truncamento real.
QUEDA_MAX_MES_FECHADO = 0.10


def _normalizar(texto: str) -> str:
    """Minusculas, sem acento e sem pontuacao — para comparar nomes de coluna."""
    import unicodedata
    t = unicodedata.normalize("NFKD", texto or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(t.lower().replace('"', " ").replace("-", " ").split())


def conferir_cabecalho(cabecalho, esperado=None):
    """Levanta se alguma coluna esperada nao estiver onde deveria.

    `esperado` e o mapa posicao -> raiz do nome. O padrao e o layout novo
    (>= 12 colunas); o membro historico de 11 passa o mapa dele.
    """
    erros = []
    for pos, raiz in (esperado or CABECALHO_ESPERADO).items():
        achado = _normalizar(cabecalho[pos]) if pos < len(cabecalho) else ""
        if raiz not in achado:
            erros.append(f"col {pos}: esperado ~'{raiz}', achado '{cabecalho[pos] if pos < len(cabecalho) else ''}'")
    if erros:
        raise Trava(
            "layout_csv",
            "cabeçalho da ANP não confere — layout mudou; data.js NÃO foi alterado. "
            + " | ".join(erros)
        )


def agregar(conteudo: bytes, stats: dict | None = None):
    """Agrega por (ano-mês, companhia, UF de destino, mercado destinatário, produto).

    Cada linha é validada antes de entrar na soma. Sem isso, uma mudança de
    layout da ANP (coluna nova, reordenação) produziria um data.js com números
    errados e nenhum sinal de erro — o pior desfecho possível para um dashboard
    que roda sozinho todo mês.
    """
    # Encoding DETECTADO, nao assumido. O run #17 (2026-10-28) caiu com
    # "MÃªs" porque a ANP passou a gravar o CSV em UTF-8 e aqui havia
    # encoding="latin-1" fixo. Ver scripts/leitura.py.
    conteudo_txt, enc = leitura.decodificar(conteudo)
    print(f"[update] encoding detectado: {enc}")
    r = csv.reader(io.StringIO(conteudo_txt), delimiter=";")

    primeira = next(r, None)
    if primeira is None:
        raise RuntimeError("CSV da ANP veio vazio")

    # QUAL LAYOUT: decidido pelo NUMERO DE COLUNAS, e nao pela presenca de
    # cabecalho. Ate 05/12/2026 o criterio era "tem cabecalho?", porque o
    # membro historico 2007-2016 vinha sem. Nesse dia a ANP acrescentou
    # cabecalho a ele mantendo as 11 colunas, o criterio antigo o jogou no
    # ramo do layout novo e a trava acusou "11 colunas, esperado >= 12"
    # (run #27). A trava acertou em segurar a rodada; o criterio e que estava
    # errado. E a contagem de colunas que diz onde UF, mercado e quantidade
    # estao -- no layout de 11 eles ficam em 8, 9 e 10, e no de 12 em 9, 10 e
    # 11, porque o novo tem "Descricao do Produto" na posicao 5.
    tem_cabecalho = mod_membros.parece_cabecalho(primeira)
    n_colunas = len(primeira)

    if n_colunas == mod_membros.N_COLUNAS_11:
        if tem_cabecalho:
            leitura.conferir_sem_mojibake(primeira, enc, "cabecalho")
            conferir_cabecalho(primeira, mod_membros.CABECALHO_11_ESPERADO)
            linhas = r                       # a primeira linha era rotulo
        else:
            linhas = _com_primeira(primeira, r)   # nao ha rotulo a descartar
        L = mod_membros.LAYOUT_11
        return _somar(linhas, L["ano"], L["mes"], L["comp"], L["uf"], L["mkt"],
                      L["prod"], L["qtd"], mod_membros.N_COLUNAS_11, enc, stats)

    if not tem_cabecalho:
        raise Trava(
            "layout_csv",
            f"membro sem cabecalho com {n_colunas} colunas, esperado "
            f"{mod_membros.N_COLUNAS_11}. Layout desconhecido; data.js NAO "
            "foi alterado.")

    cabecalho = primeira
    if n_colunas < N_COLUNAS_MIN:
        raise Trava(
            "layout_csv",
            f"CSV da ANP tem {n_colunas} colunas — não são nem as "
            f"{mod_membros.N_COLUNAS_11} do layout histórico nem as "
            f">= {N_COLUNAS_MIN} do layout atual. Cabeçalho: {cabecalho}"
        )
    leitura.conferir_sem_mojibake(cabecalho, enc, "cabecalho")
    conferir_cabecalho(cabecalho)
    return _somar(r, COL_ANO, COL_MES, COL_COMP, COL_UF, COL_MKT, COL_PROD,
                  COL_QTD, N_COLUNAS_MIN, enc, stats)


def quantidade_em_mil_m3(campo: str) -> float:
    """Converte o campo de quantidade para mil m3, pela NOTACAO do proprio campo.

    O arquivo da ANP mistura duas convencoes, e a escolha nao pode ser por ano
    nem por membro -- tem de ser pelo que esta escrito, porque a ANP nao avisa
    quando muda. Medido no zip de 07/12/2026 (ver inspecionar_zip.py):

      | forma do campo        | onde aparece              | significado   |
      |-----------------------|---------------------------|---------------|
      | `1,981765`            | 2007-2016, 2018-2026      | mil m3        |
      | `5` (inteiro puro)    | 2007-2016, ~200 por ano   | mil m3        |
      | `15.625` (um ponto)   | 2017, 74.480 linhas       | LITROS        |
      | `15.625.000` (2+)     | 2017, 17.951 linhas       | LITROS        |

    A separacao e limpa: em 2017 TODO campo tem ponto e nenhum tem virgula; em
    todos os outros anos nenhum campo tem ponto. Por isso a regra e "ponto sem
    virgula = litros", e nao "ano 2017 = litros" -- se a ANP republicar 2018
    do mesmo jeito, isto continua certo sem ninguem tocar no codigo.

    O caso `1.234,5` (ponto de milhar MAIS virgula decimal) nao ocorre hoje em
    nenhum ano, mas e lido como pt-BR padrao: 1234,5 mil m3. A versao anterior
    desta conta fazia `campo.replace(",", ".")` e teria levantado ValueError
    nele.

    Levanta ValueError para campo que nao seja numero -- quem chama conta isso
    como linha invalida e a trava de layout dispara se passar da tolerancia.
    """
    bruto = (campo or "").strip()
    if "," in bruto:
        return float(bruto.replace(".", "").replace(",", "."))
    if "." in bruto:
        return float(bruto.replace(".", "")) / LITROS_POR_MIL_M3
    return float(bruto)


def _com_primeira(primeira, resto):
    yield primeira
    yield from resto


def _somar(linhas, c_ano, c_mes, c_comp, c_uf, c_mkt, c_prod, c_qtd,
           n_min, enc, stats):
    """Soma as linhas ja decodificadas, com os indices do layout do membro."""
    agg = defaultdict(float)
    COL_ANO, COL_MES, COL_COMP = c_ano, c_mes, c_comp
    COL_UF, COL_MKT, COL_PROD, COL_QTD = c_uf, c_mkt, c_prod, c_qtd
    N_COLUNAS_MIN = n_min
    r = linhas
    total = descartadas = negativas = 0
    soma_negativa = 0.0
    motivos = defaultdict(int)
    # Amostra do que foi recusado. "17.951 linhas invalidas (campo nao
    # numerico)" diz QUANTAS, e nao O QUE -- e sem um exemplo nao da para
    # saber se a ANP mudou o separador decimal, passou a usar vazio, ou
    # deslocou uma coluna. Guardar cinco valores crus custa nada e economiza
    # uma rodada inteira de investigacao.
    amostras: dict[str, list] = defaultdict(list)

    def recusar(motivo, row):
        nonlocal descartadas
        descartadas += 1
        motivos[motivo] += 1
        if len(amostras[motivo]) < 5:
            amostras[motivo].append(row[:14])
    for row in r:
        total += 1
        if len(row) < N_COLUNAS_MIN:
            recusar("colunas de menos", row)
            continue
        try:
            ano = int(row[COL_ANO])
            mes = int(row[COL_MES])
            qtd = quantidade_em_mil_m3(row[COL_QTD])
        except ValueError:
            recusar("campo não numérico", row)
            continue
        if not (ANO_MIN <= ano <= ANO_MAX):
            recusar("ano fora da faixa", row)
            continue
        if not (1 <= mes <= 12):
            recusar("mês fora de 1-12", row)
            continue
        # Quantidades negativas sao estornos/devolucoes que a propria ANP
        # publica: ~185 linhas em 116 meses, somando -11 mil m3 contra 1,3
        # milhao de volume total, distribuidas por todos os anos. Sao dado
        # legitimo e entram na soma; so ficam contadas para o log, porque um
        # SALTO nessa contagem seria sinal de outra coisa.
        if qtd < 0:
            negativas += 1
            soma_negativa += qtd
        agg[(f"{ano}-{mes:02d}", row[COL_COMP], row[COL_UF],
             row[COL_MKT], row[COL_PROD])] += qtd

    if not total:
        raise Trava("layout_csv", "CSV da ANP não tem linhas de dados")
    if descartadas > total * TOLERANCIA_DESCARTE:
        exemplos = " | ".join(
            f"{motivo}: " + "; ".join(repr(a) for a in amostras[motivo][:2])
            for motivo in motivos)
        raise Trava(
            "layout_csv",
            f"{descartadas}/{total} linhas ({descartadas / total:.1%}) invalidas — "
            f"o layout da ANP provavelmente mudou. Motivos: {dict(motivos)}. "
            f"Exemplos do que foi recusado — {exemplos}"
        )
    if descartadas:
        print(f"[update] {descartadas}/{total} linhas descartadas: {dict(motivos)}")
    if negativas:
        print(f"[update] {negativas} linhas com quantidade negativa "
              f"(estornos, {soma_negativa:,.1f} mil m³) — mantidas na soma")
    print(f"[update] {total} linhas lidas, {len(agg)} combinacoes")
    # Rotulos das dimensoes. O cabecalho pode estar limpo e os nomes de
    # agente corrompidos: nenhuma trava de VOLUME pega isso, porque o
    # volume nao muda quando so o rotulo corrompe -- e "RaÃ­zen" ao lado
    # de "Raízen" conta o mesmo agente duas vezes e derruba o HHI.
    leitura.conferir_sem_mojibake(
        {c for _, c, _, _, _ in agg} | {u for _, _, u, _, _ in agg}
        | {k for _, _, _, k, _ in agg} | {p for _, _, _, _, p in agg},
        enc, "dimensoes (agente/UF/mercado/produto)")
    if stats is not None:
        stats.update(linhas=total, descartadas=descartadas,
                     negativas=negativas, combinacoes=len(agg),
                     encoding=enc)
    return agg


def agregar_membros(membros, stats: dict | None = None):
    """Agrega todos os membros de vendas do zip num unico cubo.

    Cada membro e validado isoladamente (encoding, cabecalho ou layout de
    11 colunas, mojibake, linhas invalidas) e depois conferido contra os
    outros: nenhum pode ter buraco interno, e dois nao podem trazer o
    mesmo mes -- somar o mesmo mes duas vezes o DOBRA, e nenhuma trava de
    volume pegaria isso, porque o total so cresce.
    """
    agg = defaultdict(float)
    cobertura, encodings = {}, {}
    acum = {"linhas": 0, "descartadas": 0, "negativas": 0}
    for nome, conteudo in membros:
        print(f"[update] --- {nome} ({len(conteudo) / 1e6:.0f} MB)")
        s: dict = {}
        parcial = agregar(conteudo, s)
        meses = sorted({k[0] for k in parcial})
        mod_membros.conferir_contiguidade(nome, meses)
        print(f"[update]     {meses[0]} a {meses[-1]} ({len(meses)} meses)")
        cobertura[nome] = meses
        encodings[nome] = s.get("encoding")
        for c in acum:
            acum[c] += s.get(c, 0)
        for k, v in parcial.items():
            agg[k] += v
    mod_membros.conferir_sem_sobreposicao(cobertura)
    if stats is not None:
        stats.update(
            **acum,
            combinacoes=len(agg),
            encoding=(next(iter(encodings.values()), None)
                      if len(encodings) == 1 else encodings),
            cobertura={n: [m[0], m[-1]] for n, m in cobertura.items()},
            # Nome do arquivo que promete mais do que entrega. O caso real:
            # `Historico_2007_a_2017.csv` para em 2016-12, e e por isso que 2017
            # deixou de ser reproduzivel a partir do zip de hoje.
            divergencias_de_rotulo=mod_membros.divergencias_de_rotulo(cobertura),
        )
    return agg


def classificar_meses(agg):
    """Devolve os meses da ponta que a ANP ainda nao consolidou.

    So a PONTA da serie e avaliada: a varredura vai do ultimo mes para tras e
    para no primeiro mes fechado. Um colapso real no meio da serie -- greve de
    caminhoneiros, mudanca regulatoria -- e dado de verdade e nao pode ser
    reclassificado como "mes incompleto" por uma heuristica de volume.
    """
    vol = defaultdict(float)
    agentes = defaultdict(set)
    for (ym, comp, _, _, _), q in agg.items():
        vol[ym] += q
        agentes[ym].add(comp)

    meses = sorted(vol)
    parciais = []
    for i in range(len(meses) - 1, 0, -1):
        janela = meses[max(0, i - JANELA_BASE):i]
        if len(janela) < 3:            # historico curto demais para julgar
            break
        vol_base = statistics.median(vol[m] for m in janela)
        ag_base = statistics.median(len(agentes[m]) for m in janela)
        m = meses[i]
        pouco_volume = vol_base > 0 and vol[m] < FATOR_PARCIAL * vol_base
        poucos_agentes = ag_base > 0 and len(agentes[m]) < FATOR_PARCIAL * ag_base
        if not (pouco_volume or poucos_agentes):
            break
        print(f"[update] {m} não consolidado: {vol[m]:,.0f} mil m³ "
              f"({vol[m] / vol_base:.1%} da mediana dos {len(janela)} meses anteriores), "
              f"{len(agentes[m])} agentes contra mediana de {ag_base:.0f}")
        parciais.append(m)

    if len(parciais) > MAX_MESES_PARCIAIS:
        raise RuntimeError(
            f"{len(parciais)} meses seguidos abaixo do limiar ({', '.join(reversed(parciais))}). "
            "Isso não é a ponta em formação — é o arquivo da ANP inteiro suspeito. "
            "data.js NÃO foi alterado."
        )
    return sorted(parciais)


def carregar_anterior():
    """Lê o data.js atual, para comparar antes de sobrescrever."""
    return data_js.carregar(OUT)


def conferir_contra_anterior(novo, anterior):
    """Barra regressões silenciosas.

    A ANP já publicou arquivo truncado. Sem esta checagem, um download parcial
    sobrescreveria anos de histórico e a rotina terminaria com sucesso.
    """
    if not anterior:
        return
    meses_antes, meses_agora = len(anterior["months"]), len(novo["months"])
    if meses_agora < meses_antes:
        raise Trava(
            "regressao_de_meses",
            f"regressao: {meses_agora} meses no arquivo novo contra {meses_antes} no atual "
            f"(ultimo antes: {anterior['months'][-1]}, agora: {novo['months'][-1]}). "
            "Arquivo da ANP provavelmente veio truncado; data.js NAO foi alterado."
        )
    # O arquivo anterior pode ter sido gerado antes de o produto entrar na chave.
    # Comparar 5 campos com 6 daria uma "queda" inventada, entao o passo vem do
    # proprio arquivo lido; sem a marca, assume o formato antigo.
    passo_antes = len(data_js.campos_de(anterior))
    passo_agora = len(data_js.campos_de(novo))
    linhas_antes = len(anterior["rows"]) // passo_antes
    linhas_agora = len(novo["rows"]) // passo_agora
    if passo_antes != passo_agora:
        print(f"[update] esquema mudou ({passo_antes} -> {passo_agora} campos por linha); "
              f"comparacao de combinacoes fica so informativa "
              f"({linhas_antes} -> {linhas_agora})")
    elif linhas_agora < linhas_antes * 0.95:
        raise Trava(
            "regressao_de_meses",
            f"regressao: {linhas_agora} combinacoes contra {linhas_antes} no atual "
            f"(queda de {1 - linhas_agora / linhas_antes:.1%}). data.js NAO foi alterado."
        )
    conferir_meses_fechados(novo, anterior)


def conferir_meses_fechados(novo, anterior):
    """Nenhum mes ja consolidado pode encolher nem voltar a ser parcial.

    As checagens de contagem (meses, combinacoes) so enxergam o agregado: a ANP
    pode republicar o arquivo com um mes antigo pela metade e o total continuar
    dentro da tolerancia. Aqui a comparacao e mes a mes, que e onde o estrago
    apareceria primeiro.
    """
    vol_antes = data_js.volume_por_mes(anterior)
    vol_agora = data_js.volume_por_mes(novo)
    idx_agora = {m: i for i, m in enumerate(novo["months"])}
    parciais_agora = set(novo.get("parciais") or [])
    parciais_antes = set(anterior.get("parciais") or [])
    # Num arquivo antigo (sem a marca) nao da para saber se a ultima ponta ja
    # estava incompleta; entao ela fica fora desta comparacao.
    ultimo_antes = anterior["months"][-1] if anterior["months"] else None

    quedas, reabertos = [], []
    for i, mes in enumerate(anterior["months"]):
        if mes in parciais_antes or (not parciais_antes and mes == ultimo_antes):
            continue
        j = idx_agora.get(mes)
        if j is None:
            raise Trava(
                "regressao_de_meses",
                f"regressao: mês {mes} sumiu do arquivo novo. data.js NÃO foi alterado."
            )
        if mes in parciais_agora:
            reabertos.append(mes)
            continue
        antes, agora = vol_antes[i], vol_agora[j]
        if antes > 0 and agora < antes * (1 - QUEDA_MAX_MES_FECHADO):
            quedas.append(f"{mes}: {antes:,.0f} -> {agora:,.0f} ({agora / antes - 1:+.1%})")

    if reabertos:
        raise Trava(
            "mes_fechado_encolheu",
            f"regressao: mês(es) já consolidado(s) voltaram a ficar incompletos "
            f"({', '.join(reabertos)}). Arquivo da ANP suspeito; data.js NÃO foi alterado."
        )
    if quedas:
        raise Trava(
            "mes_fechado_encolheu",
            f"regressao: mês(es) fechado(s) encolheram acima de {QUEDA_MAX_MES_FECHADO:.0%} "
            f"({' | '.join(quedas)}). data.js NÃO foi alterado."
        )


# "NI" (nao informado) e um valor da coluna de UF de destino, mas nao e um
# estado: e o destino que o declarante nao informou. Sao 0,5% do volume da
# serie -- pouco para somar a um estado qualquer, muito para calar. Em 2009
# chega a ficar NEGATIVO no ano (estorno sem venda correspondente no mesmo
# rotulo), o que num ranking de UFs apareceria como um estado de volume
# negativo. Fica nos dados, fora do mapa: o painel o separa do ranking
# geografico e mostra o volume dele a parte.
UFS_NAO_GEOGRAFICAS = ("NI",)


def gerar_data_js(agg, fonte: dict | None = None):
    parciais = classificar_meses(agg)
    months = sorted({k[0] for k in agg})
    comps = sorted({k[1] for k in agg})
    ufs = sorted({k[2] for k in agg})
    mkts = sorted({k[3] for k in agg})
    prods = sorted({k[4] for k in agg})
    mi = {v: i for i, v in enumerate(months)}
    ci = {v: i for i, v in enumerate(comps)}
    ui = {v: i for i, v in enumerate(ufs)}
    ki = {v: i for i, v in enumerate(mkts)}
    pi = {v: i for i, v in enumerate(prods)}
    rows = []
    for (ym, c, u, k, p), q in agg.items():
        qi = round(q * data_js.ESCALA)  # mil m³ com 4 casas, como inteiro
        if qi:
            rows.extend([mi[ym], ci[c], ui[u], ki[k], pi[p], qi])
    completos = [m for m in months if m not in set(parciais)]
    return {"months": months, "comps": comps, "ufs": ufs, "mkts": mkts,
            "prods": prods, "campos": CAMPOS, "rows": rows,
            # Meses que a ANP ainda nao fechou. O dashboard os desenha marcados e
            # os tira de toda media, acumulado e comparacao; o e-mail nao usa
            # nenhum deles como manchete.
            "parciais": parciais,
            "ultimo_completo": completos[-1] if completos else None,
            # Janela em que somar os quatro produtos e legitimo. Ver
            # scripts/cobertura.py: o diesel so entra na fonte em 2010.
            "cobertura": mod_cobertura.analisar(agg, months, parciais),
            # Valores da coluna de UF que nao sao estados (hoje: "NI").
            "ufs_nao_geograficas": [u for u in UFS_NAO_GEOGRAFICAS if u in ufs],
            # Proveniencia: qual arquivo da ANP produziu estes numeros. Sem isso
            # nao da para reproduzir nem auditar uma rodada passada -- e quando
            # um numero do painel for contestado, a pergunta vai ser exatamente
            # essa. Com o hash gravado, o historico do git vira trilha de
            # auditoria: cada commit do data.js diz de que arquivo ele veio.
            "fonte": fonte,
            "updated": datetime.now(UTC).strftime("%Y-%m-%d")}


def escrever_data_js(data):
    data_js.escrever(OUT, data)


def resumir_fonte(membros, stats: dict, herdados=None) -> dict:
    """Identidade dos arquivos da ANP que produziram esta rodada.

    Com varios membros, `sha256` passa a ser o hash dos hashes: continua
    sendo uma chave unica da rodada, e `membros` guarda o detalhe de cada
    arquivo. Quando ha um membro so, `sha256` e `bytes` seguem sendo os
    dele -- a proveniencia das rodadas antigas continua comparavel.
    """
    if isinstance(membros, (bytes, bytearray)):      # compat: um arquivo so
        membros = [(ALVO_CSV, bytes(membros))]
    # 16 hex bastam para identificar a versao do arquivo; o hash inteiro so
    # engordaria o data.js, que ja tem 7 MB.
    detalhe = [{"nome": n, "sha256": hashlib.sha256(b).hexdigest()[:16],
                "bytes": len(b)} for n, b in membros]
    junto = "|".join(d["sha256"] for d in detalhe).encode()
    return {
        "sha256": (detalhe[0]["sha256"] if len(detalhe) == 1
                   else hashlib.sha256(junto).hexdigest()[:16]),
        "bytes": sum(d["bytes"] for d in detalhe),
        "membros": detalhe,
        # Meses que vieram do artefato anterior porque a fonte nao os traz
        # mais. Sem isto, um numero herdado seria indistinguivel de um
        # numero revalidado nesta rodada.
        "herdados": list(herdados or []),
        "baixado_em": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **stats,
    }


def _meta_publicado() -> bytes | None:
    """Conteudo de data/meta.json, o primeiro artefato que a rotina grava."""
    try:
        return (DIR_DADOS / "meta.json").read_bytes()
    except OSError:
        return None


def _executar() -> dict:
    """A rotina em si. Devolve o resumo que vai para data/coleta.json."""
    anterior = carregar_anterior()
    membros = baixar()
    if isinstance(membros, (bytes, bytearray)):   # compat com rodada de 1 arquivo
        membros = [(ALVO_CSV, bytes(membros))]
    total_bytes = sum(len(b) for _, b in membros)
    print(f"[update] download ok ({total_bytes / 1e6:.0f} MB em "
          f"{len(membros)} membro(s))")
    stats: dict = {}
    agg = agregar_membros(membros, stats)
    # Lacuna interior da fonte (hoje: 2017, ausente de todos os membros de
    # vendas do zip). Estreita de proposito — ver scripts/membros.py.
    herdados = mod_membros.herdar_lacunas(agg, anterior)
    if herdados:
        print(f"[update] {len(herdados)} mes(es) HERDADOS do artefato anterior "
              f"(a fonte nao os traz): {', '.join(herdados)}")
    # Canonicalizacao de agente. A normalizacao tipografica e automatica; a
    # FUSAO so acontece pelo mapa de aliases versionado. Rotulo duplicado de
    # um agente grande derruba o HHI quase pela metade sem mudar um metro
    # cubico de volume -- e nenhuma trava de volume pegaria.
    aliases = mod_agentes.carregar_aliases(ALIASES)
    mes_ref = sorted({k[0] for k in agg})[-1]
    hhi_antes = mod_agentes.hhi_do_mes(agg, mes_ref)
    agg, fusoes = mod_agentes.aplicar(agg, aliases)
    if fusoes:
        hhi_depois = mod_agentes.hhi_do_mes(agg, mes_ref)
        print(f"[update] {len(fusoes)} agente(s) canonicalizados; HHI de "
              f"{mes_ref}: {hhi_antes:,.0f} -> {hhi_depois:,.0f} pontos")
        for canonico, variantes in sorted(fusoes.items()):
            print(f"[update]   {canonico} <- {variantes}")
    # Candidatos a alias: reportados, NUNCA aplicados sozinhos.
    candidatos = mod_agentes.detectar_variantes({k[1] for k in agg})
    if candidatos:
        print(f"[update] {len(candidatos)} grupo(s) de nomes parecidos — "
              "candidatos a alias, nao aplicados:")
        for raiz, nomes in sorted(candidatos.items())[:10]:
            print(f"[update]   {raiz}: {nomes}")
    stats["fusoes_agente"] = {k: v for k, v in fusoes.items()}
    stats["variantes_detectadas"] = candidatos
    fonte = resumir_fonte(membros, stats, herdados)
    print(f"[update] fonte sha256:{fonte['sha256']} ({fonte['bytes']:,} bytes)")
    data = gerar_data_js(agg, fonte)
    data["herdados"] = herdados
    cob = data["cobertura"]
    print(f"[update] janela comparavel: {cob['inicio_comparavel']} em diante "
          "(todos os produtos cobertos)")
    for prod, d in sorted(cob["por_produto"].items()):
        if "razao" in d:
            print(f"[update]   {prod}: a fonte so cobre a partir de {d['inicio']} "
                  f"({d['antes_12m']:,.0f} -> {d['depois_12m']:,.0f} mil m3 em 12 meses)")
    for d in (fonte.get("divergencias_de_rotulo") or []):
        print(f"[update] rotulo divergente: {d['membro']} promete "
              f"{d['declarado'][0]}..{d['declarado'][1]} e entrega "
              f"{d['real'][0]}..{d['real'][1]} ({len(d['faltando'])} mes(es) ausentes)")
    conferir_contra_anterior(data, anterior)   # levanta antes de escrever
    mod_cobertura.conferir_contra_anterior(cob, anterior)
    escrever_data_js(data)

    parciais = set(data["parciais"])
    fechados = {k: v for k, v in agg.items() if k[0] not in parciais}
    total = sum(fechados.values())
    por_produto = defaultdict(float)
    for (_, _, _, _, p), q in fechados.items():
        por_produto[p] += q
    print(f"[update] {len(data['rows']) // len(CAMPOS)} combinações | "
          f"{data['months'][0]} a {data['months'][-1]} | "
          f"último mês fechado: {data['ultimo_completo']} | "
          f"total {total:,.0f} mil m³ (só meses fechados)")
    if parciais:
        print(f"[update] meses marcados como não consolidados: {', '.join(sorted(parciais))} "
              "— excluídos de médias, acumulados e do e-mail")
    for p, q in sorted(por_produto.items(), key=lambda x: -x[1]):
        print(f"[update]   {p}: {q:,.0f} mil m³ ({q / total:.1%})")
    return {"ultimo_mes": data["ultimo_completo"]}


def main() -> int:
    """Executa a rotina e REGISTRA o que aconteceu, dando certo ou não.

    Toda rodada deixa `data/coleta.json` atualizado. Esse arquivo é o que o
    e-mail de falha e o painel leem para dizer o que houve — antes dele, uma
    rodada que caía não deixava rastro algum no repositório e o painel seguia
    exibindo o último mês coletado sem dizer que ele estava velho.

    Código de saída:
      0  rodada bem-sucedida, ou fonte indisponível há pouco tempo (aviso)
      1  trava de integridade, ou fonte indisponível de forma persistente
    """
    run = None
    servidor = os.environ.get("GITHUB_SERVER_URL")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if servidor and repo and run_id:
        run = f"{servidor}/{repo}/actions/runs/{run_id}"

    meta_antes = _meta_publicado()
    try:
        resumo = _executar()
    except BaseException as exc:                    # noqa: BLE001
        # Os artefatos só são escritos no fim de `_executar`, depois de todas as
        # travas, mas são seis arquivos: uma queda no meio deixa uns novos e
        # outros velhos. Por isso o "não foi alterado" do e-mail é medido aqui.
        codigo = getattr(exc, "codigo", None) or mod_coleta.classificar_mensagem(str(exc))
        estado = mod_coleta.registrar_falha(
            DIR_DADOS, codigo=codigo, detalhe=str(exc),
            data_js_tocado=_meta_publicado() != meta_antes, run=run)
        print(mod_coleta.linha_de_log(estado), flush=True)
        if estado["nivel"] == "aviso":
            # Fonte fora do ar há pouco: degrada e avisa. O painel passa a
            # exibir o aviso de dado velho; o job termina verde de propósito,
            # porque alarme que toca a cada tropeço de rede ensina a ignorar
            # o alarme — e o próximo, que exigir ação, vai parecer igual.
            print(f"::warning::{estado['titulo']} — {estado['falhas_seguidas']}ª "
                  f"rodada seguida. Degradado, não falho.")
            return 0
        print(f"::error::{estado['titulo']}: {str(exc)[:300]}")
        return 1

    estado = mod_coleta.registrar_sucesso(
        DIR_DADOS, ultimo_mes=resumo.get("ultimo_mes"), run=run)
    print(mod_coleta.linha_de_log(estado), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
