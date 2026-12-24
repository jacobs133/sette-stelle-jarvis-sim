import { createFileRoute } from "@tanstack/react-router";
import { ChatPage } from "@/components/jarvis/chat";
import { pageHead } from "@/lib/jarvis/store";
export const Route = createFileRoute("/conversazione")({
  head: () => pageHead("Conversazione"),
  component: ChatPage,
});
