import { afterEach, describe, expect, it, vi } from "vitest";
import { HttpAdapter, parseChatStreamMetaHeaders } from "@/lib/jarvis/api";
import {
  clearRouterLogs,
  fetchRouterLogs,
  fetchRouterStatus,
  refreshRouterModels,
  updateRouterConfig,
} from "@/lib/jarvis/router-api";

describe("Intelligent Model Router frontend integration", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("decodifica correttamente gli header X-Jarvis-Router-* con caratteri accentati", () => {
    const headers = new Headers({
      "X-Jarvis-Model": "qwen3:30b",
      "X-Jarvis-Provider": "ollama",
      "X-Jarvis-Router-Mode": "auto",
      "X-Jarvis-Router-Task": "programming",
      "X-Jarvis-Router-Task-Label": encodeURIComponent("Attività multi-step"),
      "X-Jarvis-Router-Reason": encodeURIComponent("Scelto qwen3:30b: complessità 85%."),
      "X-Jarvis-Router-Fallback": "true",
      "X-Jarvis-Router-Time-Ms": "1.25",
    });

    const meta = parseChatStreamMetaHeaders(headers);
    expect(meta).toEqual({
      model: "qwen3:30b",
      provider: "ollama",
      routerMode: "auto",
      taskCategory: "programming",
      taskLabel: "Attività multi-step",
      reason: "Scelto qwen3:30b: complessità 85%.",
      fallbackUsed: true,
      selectionTimeMs: 1.25,
    });
  });

  it("ignora metadati router quando X-Jarvis-Model manca", () => {
    expect(parseChatStreamMetaHeaders(new Headers())).toBeNull();
  });

  it("estrae correttamente X-Jarvis-Memory-Count quando valido", () => {
    const valid = new Headers({
      "X-Jarvis-Model": "qwen3:14b",
      "X-Jarvis-Memory-Count": "4",
    });
    expect(parseChatStreamMetaHeaders(valid)?.memoryCount).toBe(4);

    const invalid = new Headers({
      "X-Jarvis-Model": "qwen3:14b",
      "X-Jarvis-Memory-Count": "-1",
    });
    expect(parseChatStreamMetaHeaders(invalid)?.memoryCount).toBeUndefined();
  });

  it("invia input_mode e notifica onMeta in HttpAdapter.stream", async () => {
    const encoder = new TextEncoder();
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        new ReadableStream({
          start(controller) {
            controller.enqueue(encoder.encode("Ciao "));
            controller.enqueue(encoder.encode("vocale"));
            controller.close();
          },
        }),
        {
          status: 200,
          headers: {
            "Content-Type": "text/plain; charset=utf-8",
            "X-Jarvis-Model": "llama3.2:3b",
            "X-Jarvis-Router-Mode": "speed",
            "X-Jarvis-Router-Task": "simple_conversation",
            "X-Jarvis-Router-Task-Label": encodeURIComponent("Conversazione semplice"),
            "X-Jarvis-Router-Reason": encodeURIComponent("Modalità SPEED attiva."),
            "X-Jarvis-Router-Fallback": "false",
            "X-Jarvis-Router-Time-Ms": "0.42",
          },
        },
      ),
    );

    const onMeta = vi.fn();
    const adapter = new HttpAdapter("http://127.0.0.1:8000");
    let text = "";
    for await (const chunk of adapter.stream("Ciao", new AbortController().signal, {
      conversationId: "conv-1",
      inputMode: "voice",
      onMeta,
    })) {
      text += chunk;
    }

    expect(text).toBe("Ciao vocale");
    const body = JSON.parse(String(fetchSpy.mock.calls[0]?.[1]?.body));
    expect(body.input_mode).toBe("voice");
    expect(onMeta).toHaveBeenCalledWith(
      expect.objectContaining({
        model: "llama3.2:3b",
        routerMode: "speed",
        fallbackUsed: false,
      }),
    );
  });

  it("valida l'endpoint e chiama correttamente le API /api/v1/router/*", async () => {
    await expect(fetchRouterStatus("http://user:pass@127.0.0.1:8000")).rejects.toThrow(
      "Indirizzo backend non valido.",
    );

    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ mode: "quality", enabled: true }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ entries: [], total: 0 }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ cleared: true, status: "ok" }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ollama_available: false, models: [] }), { status: 200 }),
      );

    await updateRouterConfig("http://127.0.0.1:8000", { mode: "quality" });
    expect(fetchSpy.mock.calls[0]?.[0]).toBe("http://127.0.0.1:8000/api/v1/router/config");

    await fetchRouterLogs("http://127.0.0.1:8000", 500);
    expect(fetchSpy.mock.calls[1]?.[0]).toBe("http://127.0.0.1:8000/api/v1/router/logs?limit=100");

    await clearRouterLogs("http://127.0.0.1:8000");
    expect(fetchSpy.mock.calls[2]?.[0]).toBe("http://127.0.0.1:8000/api/v1/router/logs");
    expect(fetchSpy.mock.calls[2]?.[1]?.method).toBe("DELETE");

    await refreshRouterModels("http://127.0.0.1:8000");
    expect(fetchSpy.mock.calls[3]?.[0]).toBe("http://127.0.0.1:8000/api/v1/router/refresh");
    expect(fetchSpy.mock.calls[3]?.[1]?.method).toBe("POST");
  });

  it("usa il messaggio di fallback sicuro se la risposta di errore non è JSON", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response("<html>502 Bad Gateway</html>", { status: 502 }),
    );
    await expect(fetchRouterStatus("http://127.0.0.1:8000")).rejects.toThrow(
      "Impossibile leggere lo stato del Model Router (502)",
    );
  });
});
