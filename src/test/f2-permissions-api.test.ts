import { afterEach, describe, expect, it, vi } from "vitest";
import { clearBackendSession, setBackendSession } from "@/lib/jarvis/session";
import {
  decideApproval,
  fetchAuditSummary,
  fetchPermissionsStatus,
  fetchResourcesStatus,
} from "@/lib/jarvis/permissions-api";

describe("F2 permissions & resources API client", () => {
  afterEach(() => {
    clearBackendSession();
    vi.restoreAllMocks();
  });

  it("invia sempre Authorization Bearer verso gli endpoint F2", async () => {
    setBackendSession({
      url: "http://127.0.0.1:8123",
      token: "secret-f2-session-token-1234567890",
      instanceId: "inst-f2",
    });

    const seen: Array<{
      url: string;
      auth: string | null;
      method: string;
      body: string | undefined;
    }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const headers = new Headers(init?.headers);
        seen.push({
          url: String(input),
          auth: headers.get("Authorization"),
          method: init?.method ?? "GET",
          body: typeof init?.body === "string" ? init.body : undefined,
        });
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );

    await fetchPermissionsStatus("http://127.0.0.1:8123");
    await fetchResourcesStatus("http://127.0.0.1:8123");
    await fetchAuditSummary("http://127.0.0.1:8123");
    await decideApproval("http://127.0.0.1:8123", "app-1", { approve: true });

    expect(seen).toHaveLength(4);
    for (const call of seen) {
      expect(call.auth).toBe("Bearer secret-f2-session-token-1234567890");
    }
    expect(seen[3]?.method).toBe("POST");
    expect(JSON.parse(seen[3]?.body ?? "{}")).toMatchObject({
      approve: true,
      channel: "ui",
    });
  });
});
