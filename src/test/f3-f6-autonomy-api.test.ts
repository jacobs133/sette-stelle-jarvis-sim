import { describe, expect, it, vi, afterEach } from "vitest";
import { clearBackendSession, setBackendSession } from "@/lib/jarvis/session";
import {
  fetchSpecialistAgents,
  fetchToolsCatalog,
  triggerGlobalKillSwitch,
} from "@/lib/jarvis/autonomy-api";
import { updateVoiceMode } from "@/lib/jarvis/voice-api";

const ENDPOINT = "http://127.0.0.1:8000";

describe("F3-F6 autonomy-api & 3-mode voice-api", () => {
  afterEach(() => {
    clearBackendSession();
    vi.restoreAllMocks();
  });

  it("attaches Bearer token to tools, agents, kill-switch and voice mode requests", async () => {
    setBackendSession({
      url: ENDPOINT,
      token: "test-token-f3-f6",
      instanceId: "inst-f3-f6",
    });

    const seen: Array<{ url: string; auth: string | null; body: string | undefined }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const headers = new Headers(init?.headers);
        seen.push({
          url: String(input),
          auth: headers.get("Authorization"),
          body: typeof init?.body === "string" ? init.body : undefined,
        });
        return new Response(
          JSON.stringify({
            tools: [],
            agents: [],
            count: 0,
            active: true,
            mode: "wake_word",
            state: "wake_listening",
            kill_switch: { active: false, reason: null, triggered_at: null, triggered_by: null },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    await fetchToolsCatalog(ENDPOINT);
    await fetchSpecialistAgents(ENDPOINT);
    await triggerGlobalKillSwitch(ENDPOINT, "test stop");
    await updateVoiceMode(ENDPOINT, { mode: "wake_word", wake_word_enabled: true });

    expect(seen).toHaveLength(4);
    for (const req of seen) {
      expect(req.auth).toBe("Bearer test-token-f3-f6");
    }
    expect(seen[3]?.body).toContain("wake_word");
  });
});
