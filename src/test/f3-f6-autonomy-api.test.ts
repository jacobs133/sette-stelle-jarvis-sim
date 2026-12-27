import { describe, expect, it, vi, afterEach } from "vitest";
import { clearBackendSession, setBackendSession } from "@/lib/jarvis/session";
import {
  configureSearxngUrl,
  fetchSpecialistAgents,
  fetchToolsCatalog,
  invokeTool,
  runWebSearch,
  setInternetEnabled,
  triggerGlobalKillSwitch,
  updateAllowedRoots,
} from "@/lib/jarvis/autonomy-api";
import {
  advanceVoiceSessionTurn,
  detectWakeWordChunk,
  fetchWakeWordStatus,
  installVoiceModel,
  updateVoiceMode,
} from "@/lib/jarvis/voice-api";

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

  it("attaches Bearer token to wake word status, detect, turn, and model install requests", async () => {
    setBackendSession({
      url: ENDPOINT,
      token: "test-token-ww",
      instanceId: "inst-ww",
    });

    const seen: Array<{ url: string; auth: string | null; body: unknown }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const headers = new Headers(init?.headers);
        seen.push({
          url: String(input),
          auth: headers.get("Authorization"),
          body: init?.body,
        });
        return new Response(
          JSON.stringify({
            available: true,
            detected: true,
            keyword: "Jarvis",
            score: 0.91,
            kind: "wakeword",
            name: "hey_jarvis",
            installed: true,
            message: "ok",
            state: "active_listening",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    await fetchWakeWordStatus(ENDPOINT);
    await detectWakeWordChunk(ENDPOINT, new ArrayBuffer(1280), 16000);
    await advanceVoiceSessionTurn(ENDPOINT, "finish_speaking");
    await installVoiceModel(ENDPOINT, "wakeword", "hey_jarvis");

    expect(seen).toHaveLength(4);
    for (const req of seen) {
      expect(req.auth).toBe("Bearer test-token-ww");
    }
    expect(seen[0]?.url).toContain("/api/v1/voice/wakeword/status");
    expect(seen[1]?.url).toContain("/api/v1/voice/wakeword/detect?sample_rate=16000");
    expect(seen[2]?.url).toContain("/api/v1/voice/session/turn");
    expect(String(seen[3]?.body)).toContain("hey_jarvis");
  });

  it("attaches Bearer token to internet toggle, SearXNG config, web search, tool invoke, and allowed roots", async () => {
    setBackendSession({
      url: ENDPOINT,
      token: "test-token-pc-web",
      instanceId: "inst-pc-web",
    });

    const seen: Array<{
      url: string;
      method: string;
      auth: string | null;
      body: string | undefined;
    }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const headers = new Headers(init?.headers);
        seen.push({
          url: String(input),
          method: init?.method ?? "GET",
          auth: headers.get("Authorization"),
          body: typeof init?.body === "string" ? init.body : undefined,
        });
        return new Response(
          JSON.stringify({
            ok: true,
            internet_enabled: true,
            kill_switch_active: false,
            search: { provider: "duckduckgo_https", configured: true, base_url: null, reason: "" },
            browser: {
              available: false,
              reason: "",
              playwright_installed: false,
              browser_kind: null,
              browser_path: null,
              profile_dir: null,
              profile_isolated: true,
              session_open: false,
              current_url: null,
            },
            results: [],
            allowed_roots: ["C:\\Users\\Test\\Documents"],
            tool_name: "system.read",
            status: "succeeded",
            summary: "ok",
            data: {},
            error: null,
            tainted: false,
            approval_id: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    await setInternetEnabled(ENDPOINT, true);
    await configureSearxngUrl(ENDPOINT, "http://127.0.0.1:8080");
    await runWebSearch(ENDPOINT, { query: "Python 3.13", limit: 5 });
    await invokeTool(ENDPOINT, { tool_name: "system.read" });
    await updateAllowedRoots(ENDPOINT, ["C:\\Users\\Test\\Documents"]);

    expect(seen).toHaveLength(5);
    for (const req of seen) {
      expect(req.auth).toBe("Bearer test-token-pc-web");
    }
    expect(seen[0]).toMatchObject({
      method: "PUT",
      url: `${ENDPOINT}/api/v1/web/internet`,
    });
    expect(seen[0]?.body).toContain('"enabled":true');
    expect(seen[1]).toMatchObject({
      method: "PUT",
      url: `${ENDPOINT}/api/v1/web/search/config`,
    });
    expect(seen[2]).toMatchObject({
      method: "POST",
      url: `${ENDPOINT}/api/v1/web/search`,
    });
    expect(seen[3]).toMatchObject({
      method: "POST",
      url: `${ENDPOINT}/api/v1/tools/invoke`,
    });
    expect(seen[4]).toMatchObject({
      method: "PUT",
      url: `${ENDPOINT}/api/v1/permissions/allowed-roots`,
    });
  });
});
