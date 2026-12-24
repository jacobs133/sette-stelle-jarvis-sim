import { createFileRoute } from "@tanstack/react-router";
import { SettingsPage } from "@/components/jarvis/settings";
import { pageHead } from "@/lib/jarvis/store";
export const Route = createFileRoute("/impostazioni")({
  head: () => pageHead("Impostazioni"),
  component: SettingsPage,
});
