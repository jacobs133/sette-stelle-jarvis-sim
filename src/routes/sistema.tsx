import { createFileRoute } from "@tanstack/react-router";
import { SystemPage } from "@/components/jarvis/system";
import { pageHead } from "@/lib/jarvis/store";
export const Route = createFileRoute("/sistema")({
  head: () => pageHead("Sistema"),
  component: SystemPage,
});
