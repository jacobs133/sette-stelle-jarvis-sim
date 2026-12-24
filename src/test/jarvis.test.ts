import { describe, it, expect } from "vitest";
import { MockAdapter } from "@/lib/jarvis/api";
import { cancelTask, validateEndpoint } from "@/lib/jarvis/contracts";
import { tasks } from "@/lib/jarvis/demo";
describe("Regole JARVIS", () => {
  it("non inventa telemetria hardware", async () => {
    const status = await new MockAdapter().system();
    expect(status).toEqual({
      backend: false,
      model: null,
      cpu: null,
      gpu: null,
      ram: null,
      vram: null,
      storage: null,
    });
  });
  it("distingue la risposta dimostrativa da una AI reale", async () => {
    let text = "";
    for await (const chunk of new MockAdapter().stream("ciao", new AbortController().signal))
      text += chunk;
    expect(text).toContain("Risposta dimostrativa");
    expect(text).toContain("Non sono un modello AI attivo");
  });
  it("interrompe la generazione quando annullata", async () => {
    const controller = new AbortController();
    controller.abort();
    const chunks = [];
    for await (const chunk of new MockAdapter().stream("ciao", controller.signal))
      chunks.push(chunk);
    expect(chunks).toHaveLength(0);
  });
  it("annulla solo attività ancora aperte", () => {
    const running = tasks.find((t) => t.status === "In corso");
    const done = tasks.find((t) => t.status === "Completata");
    if (!running || !done) throw new Error("Scenari mancanti");
    expect(cancelTask(running).status).toBe("Annullata");
    expect(cancelTask(done).status).toBe("Completata");
  });
  it("rifiuta credenziali e protocolli non HTTP negli endpoint", () => {
    expect(validateEndpoint("http://localhost:8000")).toBe(true);
    expect(validateEndpoint("https://192.168.1.10:8000")).toBe(true);
    expect(validateEndpoint("https://user:password@host")).toBe(false);
    expect(validateEndpoint("javascript:alert(1)")).toBe(false);
  });
});
