import { createFileRoute } from "@tanstack/react-router";
import { Dashboard } from "@/components/jarvis/dashboard";
import { pageHead } from "@/lib/jarvis/store";
export const Route = createFileRoute("/")({
  head: () => pageHead("Dashboard"),
  component: Dashboard,
});
