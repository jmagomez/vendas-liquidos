import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { mesTexto } from "./financeiro";

const le = (arq: string) =>
  readFileSync(fileURLToPath(new URL(arq, import.meta.url)), "utf-8");

describe("graficos", () => {
  // A animacao de entrada do recharts roda em requestAnimationFrame, que o
  // navegador pausa em aba de fundo. O painel ficava congelado no primeiro
  // quadro: barras achatadas no eixo e a media movel so no comeco -- um grafico
  // errado com cara de certo. Tambem respeita prefers-reduced-motion.
  it.each(["./App.tsx", "./ConcentracaoUf.tsx"])("%s nao anima serie nenhuma", (arq) => {
    const series = le(arq).match(/<(Bar|Line|Area) [^>]*/g) ?? [];
    expect(series.length).toBeGreaterThan(0);
    for (const s of series) expect(s).toContain("isAnimationActive={false}");
  });

  it("mes em texto corrido sai em portugues, e a falta dele como travessao", () => {
    expect(mesTexto("2026-10")).toBe("out/2026");
    expect(mesTexto(undefined)).toBe("—");
  });
});
