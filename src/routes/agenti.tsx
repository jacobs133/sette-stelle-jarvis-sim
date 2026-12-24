import { createFileRoute } from "@tanstack/react-router";
import { AgentsPage } from "@/components/jarvis/agents";
import { pageHead } from "@/lib/jarvis/store";
export const Route = createFileRoute("/agenti")({
  head: () => pageHead("Agenti"),
  component: AgentsPage,
});
