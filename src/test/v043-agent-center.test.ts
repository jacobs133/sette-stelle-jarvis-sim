import { describe, expect, it, vi, afterEach } from "vitest";
import {
  computeTaskProgress,
  fetchAgentHistory,
  fetchAgentMessages,
  fetchComputerStatus,
  orchestrateGoal,
  previewAgentStrategy,
  resumePersistentTask,
} from "@/lib/jarvis/autonomy-api";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("v0.4.3 Agent Center & Computer Activity API", () => {
  it("calcola correttamente la percentuale di avanzamento dei task", () => {
    expect(computeTaskProgress({ status: "pending", steps: [] })).toBe(0);
    expect(computeTaskProgress({ status: "completed", steps: [] })).toBe(100);
    expect(
      computeTaskProgress({
        status: "running",
        steps: [
          {
            id: "1",
            task_id: "t1",
            seq: 1,
            agent_id: "system",
            description: "a",
            status: "completed",
            output_summary: null,
            error: null,
            tool_name: "system.read",
            approval_id: null,
            tainted: false,
            attempts: 1,
          },
          {
            id: "2",
            task_id: "t1",
            seq: 2,
            agent_id: "verification",
            description: "b",
            status: "pending",
            output_summary: null,
            error: null,
            tool_name: null,
            approval_id: null,
            tainted: false,
            attempts: 0,
          },
        ],
      }),
    ).toBe(50);
  });

  it("chiama gli endpoint v0.4.3 di orchestrazione, cronologia, messaggi e stato computer", async () => {
    const fetchMock = vi.fn().mockImplementation(async () => ({
      ok: true,
      json: async () => ({
        strategy: {
          mode: "single_specialist",
          selected_agents: ["system"],
          reason: "ok",
          parallel_groups: [],
        },
        history: [],
        messages: [],
        task: { id: "t1", status: "completed" },
        steps: [],
        platform: "win32",
        kill_switch_active: false,
        discovered_apps_count: 10,
        discovered_apps_sample: [],
        browser: { available: false },
        tools: [],
        pending_approvals: 0,
      }),
    }));
    vi.stubGlobal("fetch", fetchMock);

    await previewAgentStrategy("http://127.0.0.1:8000", "controlla la ram");
    await orchestrateGoal("http://127.0.0.1:8000", { goal: "controlla la ram", auto_run: true });
    await fetchAgentHistory("http://127.0.0.1:8000", "system", 20);
    await fetchAgentMessages("http://127.0.0.1:8000", "t1", 40);
    await resumePersistentTask("http://127.0.0.1:8000", "t1");
    await fetchComputerStatus("http://127.0.0.1:8000");

    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls.some((u) => u.endsWith("/api/v1/agents/preview-strategy"))).toBe(true);
    expect(urls.some((u) => u.endsWith("/api/v1/agents/orchestrate"))).toBe(true);
    expect(urls.some((u) => u.includes("/api/v1/agents/history?agent_id=system"))).toBe(true);
    expect(urls.some((u) => u.includes("/api/v1/agents/messages?task_id=t1"))).toBe(true);
    expect(urls.some((u) => u.endsWith("/api/v1/tasks/t1/resume"))).toBe(true);
    expect(urls.some((u) => u.endsWith("/api/v1/computer/status"))).toBe(true);
  });
});
