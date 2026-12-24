import { describe, it, expect, vi, afterEach } from "vitest";
import { MockAdapter, HttpAdapter, resolveDefaultEndpoint } from "@/lib/jarvis/api";
import { cancelTask, validateEndpoint } from "@/lib/jarvis/contracts";
import { tasks } from "@/lib/jarvis/demo";

afterEach(() => {
  vi.unstubAllGlobals();
});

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
  it("applica il fallback locale quando VITE_JARVIS_API_URL è vuoto", () => {
    expect(resolveDefaultEndpoint("")).toBe("http://localhost:8000");
    expect(resolveDefaultEndpoint("   ")).toBe("http://localhost:8000");
    expect(resolveDefaultEndpoint(undefined)).toBe("http://localhost:8000");
    expect(resolveDefaultEndpoint("http://127.0.0.1:8000")).toBe("http://127.0.0.1:8000");
  });
  it("valida /health e distingue gli stati reali di backend, Ollama e modello", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            connected: true,
            status: "model_missing",
            message: "Modello assente.",
            provider: "ollama",
            model: "qwen2.5:14b",
            ollama_available: true,
            model_available: false,
            installed_models: ["llama3.1:8b"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );
    const status = await new HttpAdapter("http://127.0.0.1:8000").health();
    expect(status.connected).toBe(true);
    expect(status.status).toBe("model_missing");
    expect(status.installedModels).toEqual(["llama3.1:8b"]);
  });
  it("invia conversation_id e history a /api/v1/chat/stream", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response("Risposta reale", {
        status: 200,
        headers: { "Content-Type": "text/plain; charset=utf-8" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    let reply = "";
    for await (const chunk of new HttpAdapter("http://127.0.0.1:8000").stream(
      "Ciao",
      new AbortController().signal,
      {
        conversationId: "conv-1",
        history: [{ role: "user", content: "Messaggio precedente" }],
      },
    )) {
      reply += chunk;
    }
    expect(reply).toBe("Risposta reale");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const call = fetchMock.mock.calls[0];
    const body = JSON.parse(String(call?.[1]?.body));
    expect(body).toEqual({
      message: "Ciao",
      conversation_id: "conv-1",
      history: [{ role: "user", content: "Messaggio precedente" }],
    });
  });
});
