import { afterEach, describe, expect, it, vi } from "vitest";
import {
  buildBackendAuthHeaders,
  clearBackendSession,
  getBackendSessionInfo,
  hasBackendSession,
  setBackendSession,
} from "@/lib/jarvis/session";
import { connectJarvisEvents, parseSseBlock } from "@/lib/jarvis/events-api";

afterEach(() => {
  clearBackendSession();
  vi.restoreAllMocks();
});

describe("JARVIS v0.4.0 F1 — session token manager", () => {
  it("stores session credentials strictly in memory and scopes Bearer header by origin", () => {
    setBackendSession({
      url: "http://127.0.0.1:8123",
      token: "a".repeat(64),
      instanceId: "inst-abc",
    });

    expect(hasBackendSession()).toBe(true);
    expect(getBackendSessionInfo()).toEqual({
      url: "http://127.0.0.1:8123",
      instanceId: "inst-abc",
    });

    // Same origin gets Bearer header.
    expect(buildBackendAuthHeaders("http://127.0.0.1:8123/api/v1/health")).toEqual({
      Authorization: `Bearer ${"a".repeat(64)}`,
    });

    // Different origin or port MUST NEVER receive the session token.
    expect(buildBackendAuthHeaders("http://127.0.0.1:8000/api/v1/health")).toEqual({});
    expect(buildBackendAuthHeaders("https://example.com/api")).toEqual({});

    clearBackendSession();
    expect(hasBackendSession()).toBe(false);
    expect(buildBackendAuthHeaders("http://127.0.0.1:8123/api/v1/health")).toEqual({});
  });
});

describe("JARVIS v0.4.0 F1 — authenticated SSE client", () => {
  it("parses SSE blocks with id, event, and data", () => {
    const block = parseSseBlock(
      'id: 7\nevent: lifecycle.started\ndata: {"id":7,"data":{"ok":true}}',
    );
    expect(block).toEqual({
      id: 7,
      event: "lifecycle.started",
      data: '{"id":7,"data":{"ok":true}}',
    });
    expect(parseSseBlock(": heartbeat")).toBeNull();
  });

  it("sends Authorization Bearer and Last-Event-ID headers and handles 401 without looping", async () => {
    const seenHeaders: HeadersInit[] = [];
    const onUnauthorized = vi.fn();
    const onConnectionChange = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        seenHeaders.push(init?.headers ?? {});
        return new Response(JSON.stringify({ error: "unauthorized" }), { status: 401 });
      }),
    );

    const controller = new AbortController();
    await connectJarvisEvents({
      endpoint: "http://127.0.0.1:8123",
      explicitToken: "b".repeat(64),
      initialLastEventId: 42,
      signal: controller.signal,
      onEvent: () => undefined,
      onConnectionChange,
      onUnauthorized,
    });

    expect(seenHeaders).toHaveLength(1);
    expect(seenHeaders[0]).toEqual({
      Accept: "text/event-stream",
      Authorization: `Bearer ${"b".repeat(64)}`,
      "Last-Event-ID": "42",
    });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect(onConnectionChange).toHaveBeenCalledWith(false);
  });

  it("streams SSE events and updates last event state cleanly", async () => {
    const events: Array<{ id: number | null; event: string; data: Record<string, unknown> }> = [];
    const controller = new AbortController();

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        const encoder = new TextEncoder();
        const stream = new ReadableStream({
          start(ctrl) {
            ctrl.enqueue(
              encoder.encode(
                'id: 3\nevent: system.telemetry\ndata: {"id":3,"event":"system.telemetry","timestamp":"2026-12-26T00:00:00Z","data":{"cpu":18.5}}\n\n',
              ),
            );
            ctrl.close();
          },
        });
        return new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }),
    );

    await connectJarvisEvents({
      endpoint: "http://127.0.0.1:8123",
      explicitToken: "c".repeat(64),
      signal: controller.signal,
      onEvent: (ev) => {
        events.push({ id: ev.id, event: ev.event, data: ev.data });
        controller.abort();
      },
    });

    expect(events).toEqual([{ id: 3, event: "system.telemetry", data: { cpu: 18.5 } }]);
  });
});
