import { createFileRoute } from "@tanstack/react-router";
import { TasksPage } from "@/components/jarvis/tasks";
import { pageHead } from "@/lib/jarvis/store";
export const Route = createFileRoute("/attivita")({
  validateSearch: (search: Record<string, unknown>): { status?: string } =>
    typeof search["status"] === "string" ? { status: search["status"] } : {},
  head: () => pageHead("Attività"),
  component: TasksPage,
});
