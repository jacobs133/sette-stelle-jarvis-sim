import type { PersistentTaskDto, SpecialistAgentDto } from "./autonomy-api";

export interface GlobalActivityNote {
  id: string;
  kind: "chat" | "task" | "voice" | "approval" | "system";
  status: "running" | "succeeded" | "error" | "interrupted" | "awaiting_approval";
  title: string;
  detail: string;
  route?: string;
  conversationId?: string;
  timestamp: string;
}

const ACTIVE_TASK_STATUSES = new Set(["queued", "running", "pending", "in_progress"]);

export function isTaskActive(task: PersistentTaskDto): boolean {
  return ACTIVE_TASK_STATUSES.has(task.status.toLowerCase());
}

export function computeTaskProgress(task: PersistentTaskDto): number {
  const status = task.status.toLowerCase();
  if (status === "succeeded" || status === "completed") return 100;
  const steps = task.steps ?? [];
  if (steps.length === 0) {
    if (status === "running" || status === "in_progress") return 35;
    if (status === "awaiting_approval") return 50;
    return 0;
  }
  let done = 0;
  let partial = 0;
  for (const step of steps) {
    const s = step.status.toLowerCase();
    if (s === "succeeded" || s === "completed" || s === "skipped") {
      done += 1;
    } else if (s === "running" || s === "in_progress" || s === "awaiting_approval") {
      partial += 0.5;
    }
  }
  return Math.max(0, Math.min(100, Math.round(((done + partial) / steps.length) * 100)));
}

export function countActiveAgents(agents: SpecialistAgentDto[]): number {
  return agents.filter((a) => a.active_tasks > 0 || a.status.toLowerCase() === "running").length;
}
