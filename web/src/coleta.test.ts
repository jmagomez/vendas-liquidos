/**
 * O aviso de dado velho: a metade do problema que o e-mail nao resolve.
 *
 * Entre 05/11 e 05/12 de 2026 a rotina falhou quatro vezes e o painel ficou
 * trinta dias anunciando outubro como se fosse o mes corrente. Quem abre o
 * painel nem sempre e quem recebe o e-mail de falha, entao o estado da coleta
 * precisa aparecer na propria pagina.
 */
import { describe, expect, it } from "vitest";
import { diasDesde } from "./dados";

describe("diasDesde", () => {
  it("conta os dias entre a ultima coleta boa e hoje", () => {
    // O caso real: ultima rodada verde em 05/11, falha em 05/12.
    expect(diasDesde("2026-11-05T12:00:44Z", new Date("2026-12-05T13:00:00Z")))
      .toBe(30);
  });

  it("devolve null quando nunca houve coleta bem-sucedida", () => {
    // Sem isto o painel exibiria "NaN dias atras", que e pior do que nada.
    expect(diasDesde(null)).toBeNull();
    expect(diasDesde(undefined)).toBeNull();
  });

  it("devolve null para data ilegivel em vez de NaN", () => {
    expect(diasDesde("ontem de manha")).toBeNull();
  });

  it("nao arredonda para cima: 23 horas ainda e zero dia", () => {
    expect(diasDesde("2026-12-05T00:00:00Z", new Date("2026-12-05T23:00:00Z")))
      .toBe(0);
  });
});
