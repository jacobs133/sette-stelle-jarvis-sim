import { describe, it, expect, vi, afterEach } from "vitest";
import {
  fetchAppAdapters,
  fetchPerceptionHistory,
  fetchPerceptionStatus,
  instructPersistentTask,
  type TaskStepDto,
} from "@/lib/jarvis/autonomy-api";

describe("JARVIS v0.5.1 autonomy API contracts", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("supports stage and evidence fields on TaskStepDto", () => {
    const step: TaskStepDto = {
      id: "s1",
      task_id: "t1",
      seq: 1,
      agent_id: "verification",
      description: "Verifica risultato",
      status: "completed",
      output_summary: "Verificato",
      error: null,
      tool_name: null,
      approval_id: null,
      tainted: false,
      attempts: 1,
      stage: "task_verified",
      evidence: "Finestra attiva confermata",
    };
    expect(step.stage).toBe("task_verified");
    expect(step.evidence).toContain("Finestra attiva");
  });

  it("calls live task instruction, perception, and app adapters endpoints", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ items: [], adapters: [], count: 0 }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await instructPersistentTask("http://127.0.0.1:8765", "task-1", {
      instruction: "Dai priorità ai file recenti",
    });
    await fetchPerceptionStatus("http://127.0.0.1:8765");
    await fetchPerceptionHistory("http://127.0.0.1:8765", 10);
    await fetchAppAdapters("http://127.0.0.1:8765");

    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(fetchMock.mock.calls[0]?.[0]).toContain("/api/v1/tasks/task-1/instruct");
    expect(fetchMock.mock.calls[1]?.[0]).toContain("/api/v1/computer/perception/status");
    expect(fetchMock.mock.calls[2]?.[0]).toContain("/api/v1/computer/perception/history?limit=10");
    expect(fetchMock.mock.calls[3]?.[0]).toContain("/api/v1/computer/adapters");
  });
});
