import { createFileRoute } from "@tanstack/react-router";
import { MemoryPage } from "@/components/jarvis/memory";
import { pageHead } from "@/lib/jarvis/store";
export const Route = createFileRoute("/memoria")({
  validateSearch: (search: Record<string, unknown>): { q?: string; category?: string } => ({
    ...(typeof search["q"] === "string" ? { q: search["q"] } : {}),
    ...(typeof search["category"] === "string" ? { category: search["category"] } : {}),
  }),
  head: () => pageHead("Memoria"),
  component: MemoryPage,
});
