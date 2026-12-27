/**
 * Client Server-Sent Events autenticato tramite ``fetch`` streaming (JARVIS v0.4.0 F1).
 *
 * Non utilizza ``EventSource`` perché ``EventSource`` non consente di inviare
 * l'header ``Authorization: Bearer <token>``. Il token non viene mai inserito
 * in query string né loggato.
 */

import { validateEndpoint } from "./contracts";
import { buildBackendAuthHeaders } from "./session";

export interface JarvisEventPayload {
  id: number | null;
  event: string;
  timestamp: string;
  data: Record<string, unknown>;
}

export interface SseClientOptions {
  endpoint: string;
  topics?: string[] | undefined;
  initialLastEventId?: number | null | undefined;
  explicitToken?: string | undefined;
  signal: AbortSignal;
  onEvent: (payload: JarvisEventPayload) => void;
  onConnectionChange?: ((connected: boolean) => void) | undefined;
  onUnauthorized?: (() => void) | undefined;
}

export interface ParsedSseBlock {
  id: number | null;
  event: string;
  data: string;
}

export function parseSseBlock(rawBlock: string): ParsedSseBlock | null {
  const lines = rawBlock.split(/\r?\n/);
  let id: number | null = null;
  let eventName = "message";
  const dataLines: string[] = [];

  for (const line of lines) {
    if (!line || line.startsWith(":")) continue;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);

    if (field === "id") {
      const parsed = Number(value.trim());
      if (Number.isInteger(parsed) && parsed >= 0) id = parsed;
    } else if (field === "event") {
      if (value.trim()) eventName = value.trim();
    } else if (field === "data") {
      dataLines.push(value);
    }
  }

  if (dataLines.length === 0) return null;
  return {
    id,
    event: eventName,
    data: dataLines.join("\n"),
  };
}

function sleepAbortable(ms: number, signal: AbortSignal): Promise<boolean> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve(false);
      return;
    }
    const onAbort = () => {
      clearTimeout(timer);
      resolve(false);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve(true);
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Avvia il loop di ascolto SSE autenticato con riconnessione automatica e ``Last-Event-ID``.
 */
export async function connectJarvisEvents(options: SseClientOptions): Promise<void> {
  if (!validateEndpoint(options.endpoint)) {
    throw new Error("Indirizzo backend non valido.");
  }

  const base = options.endpoint.replace(/\/$/, "");
  const query = options.topics?.length
    ? `?topics=${encodeURIComponent(options.topics.join(","))}`
    : "";
  const url = `${base}/api/v1/events${query}`;

  let lastEventId: number | null = options.initialLastEventId ?? null;
  let attempt = 0;

  while (!options.signal.aborted) {
    const headers: Record<string, string> = {
      Accept: "text/event-stream",
      ...buildBackendAuthHeaders(base, options.explicitToken),
    };
    if (lastEventId !== null) {
      headers["Last-Event-ID"] = String(lastEventId);
    }

    try {
      const response = await fetch(url, {
        method: "GET",
        headers,
        signal: options.signal,
        credentials: "omit",
        cache: "no-store",
      });

      if (response.status === 401) {
        options.onConnectionChange?.(false);
        options.onUnauthorized?.();
        return;
      }

      if (!response.ok || !response.body) {
        options.onConnectionChange?.(false);
        throw new Error(`Stream SSE non disponibile (${response.status}).`);
      }

      attempt = 0;
      options.onConnectionChange?.(true);

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      try {
        while (!options.signal.aborted) {
          const chunk = await reader.read();
          if (chunk.done) break;
          buffer += decoder.decode(chunk.value, { stream: true });

          let separatorIndex = buffer.search(/\r?\n\r?\n/);
          while (separatorIndex !== -1) {
            const sepMatch = buffer.slice(separatorIndex).match(/^\r?\n\r?\n/);
            const sepLength = sepMatch ? sepMatch[0].length : 2;
            const rawBlock = buffer.slice(0, separatorIndex);
            buffer = buffer.slice(separatorIndex + sepLength);

            const parsed = parseSseBlock(rawBlock);
            if (parsed) {
              if (parsed.id !== null) {
                lastEventId = parsed.id;
              }
              let jsonData: Record<string, unknown> = {};
              let timestamp = new Date().toISOString();
              try {
                const decoded = JSON.parse(parsed.data) as {
                  id?: number;
                  event?: string;
                  timestamp?: string;
                  data?: Record<string, unknown>;
                };
                if (typeof decoded.id === "number" && Number.isInteger(decoded.id)) {
                  lastEventId = decoded.id;
                }
                if (typeof decoded.timestamp === "string") {
                  timestamp = decoded.timestamp;
                }
                jsonData = decoded.data && typeof decoded.data === "object" ? decoded.data : {};
              } catch {
                jsonData = { raw: parsed.data };
              }

              options.onEvent({
                id: parsed.id ?? lastEventId,
                event: parsed.event,
                timestamp,
                data: jsonData,
              });
            }

            separatorIndex = buffer.search(/\r?\n\r?\n/);
          }
        }
      } finally {
        await reader.cancel().catch(() => undefined);
        reader.releaseLock();
      }
    } catch {
      if (options.signal.aborted) {
        options.onConnectionChange?.(false);
        return;
      }
    }

    options.onConnectionChange?.(false);
    attempt += 1;
    const delayMs = Math.min(15_000, 1000 * 2 ** Math.min(attempt - 1, 4));
    const ok = await sleepAbortable(delayMs, options.signal);
    if (!ok) return;
  }
}
