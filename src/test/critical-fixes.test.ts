import { afterEach, describe, expect, it, vi } from "vitest";
import { computeTaskProgress, countActiveAgents, isTaskActive } from "@/lib/jarvis/activity";
import { verifyWakeWordModel } from "@/lib/jarvis/voice-api";
import { clearBackendSession, setBackendSession } from "@/lib/jarvis/session";
import type { PersistentTaskDto, SpecialistAgentDto } from "@/lib/jarvis/autonomy-api";

const ENDPOINT = "http://127.0.0.1:8765";

describe("Critical Fixes: Wake Word verify & Global Activity Center", () => {
  afterEach(() => {
    clearBackendSession();
    vi.restoreAllMocks();
  });

  it("computes real task progress from step statuses", () => {
    const base: PersistentTaskDto = {
      id: "t1",
      title: "Analisi progetto",
      goal: "Controllare i moduli",
      status: "running",
      priority: "medium",
      origin: "user",
      tainted: false,
      result_summary: null,
      error: null,
      created_at: "2026-12-27T00:00:00Z",
      updated_at: "2026-12-27T00:00:00Z",
      finished_at: null,
      steps: [
        {
          id: "s1",
          task_id: "t1",
          seq: 1,
          agent_id: "coding",
          description: "Scan",
          status: "succeeded",
          output_summary: null,
          error: null,
          tool_name: null,
          approval_id: null,
          tainted: false,
          attempts: 1,
        },
        {
          id: "s2",
          task_id: "t1",
          seq: 2,
          agent_id: "coding",
          description: "Run",
          status: "running",
          output_summary: null,
          error: null,
          tool_name: null,
          approval_id: null,
          tainted: false,
          attempts: 1,
        },
        {
          id: "s3",
          task_id: "t1",
          seq: 3,
          agent_id: "verification",
          description: "Verify",
          status: "pending",
          output_summary: null,
          error: null,
          tool_name: null,
          approval_id: null,
          tainted: false,
          attempts: 0,
        },
      ],
    };

    expect(isTaskActive(base)).toBe(true);
    expect(computeTaskProgress(base)).toBe(50);
    expect(computeTaskProgress({ ...base, status: "succeeded" })).toBe(100);
    expect(isTaskActive({ ...base, status: "succeeded" })).toBe(false);
  });

  it("counts active specialist agents accurately", () => {
    const agents: SpecialistAgentDto[] = [
      {
        id: "system",
        name: "System",
        role: "OS",
        description: "",
        allowed_tools: [],
        routing_hint: "general",
        max_risk_ceiling: "medium",
        handles_external_data: false,
        capabilities: [],
        active_tasks: 1,
        status: "running",
      },
      {
        id: "memory",
        name: "Memory",
        role: "Memory",
        description: "",
        allowed_tools: [],
        routing_hint: "general",
        max_risk_ceiling: "low",
        handles_external_data: false,
        capabilities: [],
        active_tasks: 0,
        status: "idle",
      },
    ];
    expect(countActiveAgents(agents)).toBe(1);
  });

  it("sends authenticated POST to /api/v1/voice/wakeword/verify", async () => {
    setBackendSession({ url: ENDPOINT, token: "tok-wake-verify", instanceId: "inst-w1" });
    let capturedUrl = "";
    let capturedMethod = "";
    let capturedAuth = "";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        capturedUrl = String(input);
        capturedMethod = init?.method ?? "GET";
        capturedAuth = new Headers(init?.headers).get("Authorization") ?? "";
        return new Response(
          JSON.stringify({
            provider: "openwakeword",
            keyword: "jarvis",
            display_keyword: "Jarvis",
            device: "cpu",
            threshold: 0.35,
            package_installed: true,
            model_path: "C:\\models\\jarvis.onnx",
            model_loaded: true,
            verified: true,
            available: true,
            reason: "",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    const status = await verifyWakeWordModel(ENDPOINT);
    expect(capturedUrl).toBe(`${ENDPOINT}/api/v1/voice/wakeword/verify`);
    expect(capturedMethod).toBe("POST");
    expect(capturedAuth).toBe("Bearer tok-wake-verify");
    expect(status.model_loaded).toBe(true);
    expect(status.verified).toBe(true);
  });
});
