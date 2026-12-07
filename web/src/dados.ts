/**
 * Carga dos artefatos publicados pelo ETL.
 *
 * O painel antigo baixava um unico data.js de 13,9 MB num <script> SINCRONO.
 * Aqui so os CUBOS MARGINAIS sao buscados no boot -- 232 KB no total, contra
 * 2,1 MB do cubo completo -- porque tudo que esta na tela inicial (serie
 * mensal, mix, ranking, HHI) sai de agregados por mes x uma dimensao.
 *
 * O cubo completo so e necessario para CRUZAR duas dimensoes (agente x UF, por
 * exemplo) -- a margem de uma dimensao ja somou todas as outras. Ele existe e
 * e usado, mas entra SOB DEMANDA, quando o usuario pede o cruzamento ou a
 * concentracao por UF, nunca no caminho critico do primeiro desenho. Ver
 * cruzamento.ts.
 */

// Quantidades vem como inteiro: mil m3 com 4 casas decimais (ver data_js.ESCALA).
export const ESCALA = 10000;

/** Os dados moram um nivel acima: /vendas-liquidos/data/, nao /painel/data/.
 *
 * Funcao, e nao constante: constante leria `window` no momento do import, o que
 * amarra o modulo a um navegador presente. Os testes importam estes tipos sem
 * DOM nenhum. */
export function baseDados(): string {
  return new URL("../data/", window.location.href).href;
}

export type Meta = {
  months: string[];
  comps: string[];
  ufs: string[];
  mkts: string[];
  prods: string[];
  campos: string[];
  parciais: string[];
  ultimo_completo: string | null;
  herdados?: string[];
  /** Onde a fonte passa a cobrir cada produto -- ver scripts/cobertura.py. */
  cobertura?: {
    inicio_comparavel: string | null;
    por_produto: Record<string, {
      inicio: string | null;
      antes_12m?: number;
      depois_12m?: number;
      razao?: number;
    }>;
  };
  /** Valores da coluna de UF que nao sao estados (hoje: "NI"). */
  ufs_nao_geograficas?: string[];
  n_linhas: number;
  updated: string;
  fonte: {
    sha256: string;
    bytes: number;
    baixado_em: string;
    membros?: { nome: string; sha256: string; bytes: number }[];
    herdados?: string[];
    linhas?: number;
    fusoes_agente?: Record<string, string[]>;
    variantes_detectadas?: Record<string, string[]>;
    divergencias_de_rotulo?: {
      membro: string;
      declarado: [string, string];
      real: [string, string];
      faltando: string[];
    }[];
  };
};

/** Cubo marginal: soma por (indice do mes, indice da categoria). */
export type Marginal = { dim: string; k: [number, number][]; v: number[] };

export type Dimensao = "prod" | "uf" | "mkt" | "comp";

const ARQUIVO: Record<Dimensao, string> = {
  prod: "cubo-mes-produto.json",
  uf: "cubo-mes-uf.json",
  mkt: "cubo-mes-mercado.json",
  comp: "cubo-mes-agente.json",
};

/** Rotulos de cada dimensao, na mesma ordem dos indices do cubo. */
export function rotulos(meta: Meta, dim: Dimensao): string[] {
  return dim === "prod" ? meta.prods
       : dim === "uf" ? meta.ufs
       : dim === "mkt" ? meta.mkts
       : meta.comps;
}

export const NOME_DIM: Record<Dimensao, string> = {
  prod: "Combustível",
  uf: "UF de destino",
  mkt: "Tipo de consumidor",
  comp: "Agente regulado",
};

async function pedir<T>(arquivo: string): Promise<T> {
  const r = await fetch(baseDados() + arquivo);
  if (!r.ok) throw new Error(`${arquivo}: HTTP ${r.status}`);
  return (await r.json()) as T;
}

/** Estado da ultima rodada da coleta -- ver scripts/coleta.py.
 *
 * O painel so sabia o que o ETL conseguiu publicar. Quando a rotina caia, o
 * data.js e os cubos ficavam intactos (certo) e a pagina seguia exibindo o
 * ultimo mes coletado sem dizer que ele estava velho (errado). Entre 05/11 e
 * 05/12 de 2026 foram 30 dias assim.
 */
export type Coleta = {
  estado: "ok" | "degradado" | "falha";
  nivel: "ok" | "aviso" | "erro";
  ultima_tentativa: string;
  ultimo_sucesso: string | null;
  falhas_seguidas: number;
  ultimo_mes_publicado?: string | null;
  codigo?: string;
  titulo?: string;
  detalhe?: string;
  run?: string | null;
};

/** Pede um artefato OPCIONAL: ausencia nao e erro.
 *
 * coleta.json so passa a existir depois da primeira rodada com o codigo novo.
 * Um painel que quebrasse inteiro por causa do arquivo de METADADO sobre a
 * coleta inverteria a prioridade: o dado e que importa.
 */
async function pedirOpcional<T>(arquivo: string): Promise<T | null> {
  try {
    const r = await fetch(baseDados() + arquivo);
    if (!r.ok) return null;
    return (await r.json()) as T;
  } catch {
    return null;
  }
}

/** Dias corridos desde a ultima coleta bem-sucedida. */
export function diasDesde(iso: string | null | undefined, hoje = new Date()): number | null {
  if (!iso) return null;
  const quando = Date.parse(iso);
  if (Number.isNaN(quando)) return null;
  return Math.floor((hoje.getTime() - quando) / 86_400_000);
}

export type Dados = {
  meta: Meta;
  cubos: Record<Dimensao, Marginal>;
  coleta: Coleta | null;
};

export async function carregar(): Promise<Dados> {
  const [meta, prod, uf, mkt, comp, coleta] = await Promise.all([
    pedir<Meta>("meta.json"),
    pedir<Marginal>(ARQUIVO.prod),
    pedir<Marginal>(ARQUIVO.uf),
    pedir<Marginal>(ARQUIVO.mkt),
    pedir<Marginal>(ARQUIVO.comp),
    pedirOpcional<Coleta>("coleta.json"),
  ]);
  return { meta, cubos: { prod, uf, mkt, comp }, coleta };
}
