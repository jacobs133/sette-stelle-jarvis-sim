import { AlertTriangle, Loader2, RefreshCw } from "lucide-react";
import { useState } from "react";
import { useJarvis } from "@/lib/jarvis/store";
import { isTauriDesktop } from "@/lib/jarvis/tauri-platform";

export function DesktopStatusBanner() {
  const { desktopStatus, restartBackend, refreshOllama, versionMismatch } = useJarvis();
  const [busy, setBusy] = useState(false);

  const handleRestart = async () => {
    setBusy(true);
    try {
      await restartBackend();
    } finally {
      setBusy(false);
    }
  };

  if (versionMismatch) {
    return (
      <div
        role="alert"
        className="mx-6 mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-500/50 bg-red-950/45 px-4 py-2.5 text-sm text-red-100"
      >
        <div className="flex items-start gap-2.5">
          <AlertTriangle size={16} className="mt-0.5 shrink-0 text-red-400" />
          <div>
            <strong>Incompatibilità versione frontend/backend.</strong>{" "}
            <span>{versionMismatch.message}</span>
          </div>
        </div>
        {isTauriDesktop() && (
          <button
            type="button"
            onClick={handleRestart}
            disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-md border border-red-400/40 bg-red-900/40 px-3 py-1.5 text-xs font-medium text-red-50 transition-colors hover:bg-red-800/50 disabled:opacity-50"
          >
            <RefreshCw size={13} className={busy ? "animate-spin" : ""} />
            Riavvia backend
          </button>
        )}
      </div>
    );
  }

  if (!isTauriDesktop() || !desktopStatus) return null;

  const isStarting =
    desktopStatus.backendState === "starting" || desktopStatus.backendState === "restarting";
  const isBackendError = desktopStatus.backendState === "error";
  const isOllamaMissing = desktopStatus.backendState === "ready" && !desktopStatus.ollama.available;

  if (!isStarting && !isBackendError && !isOllamaMissing) return null;

  const handleCheckOllama = async () => {
    setBusy(true);
    try {
      await refreshOllama();
    } finally {
      setBusy(false);
    }
  };

  if (isStarting) {
    return (
      <div
        role="status"
        className="mx-6 mt-4 flex items-center gap-3 rounded-lg border border-cyan-500/30 bg-cyan-950/30 px-4 py-2.5 text-sm text-cyan-100"
      >
        <Loader2 size={16} className="shrink-0 animate-spin text-cyan-400" />
        <span>
          {desktopStatus.backendState === "restarting"
            ? "Riavvio del backend locale di JARVIS in corso..."
            : "Avvio automatico del backend locale di JARVIS in corso..."}
        </span>
      </div>
    );
  }

  if (isBackendError) {
    return (
      <div
        role="alert"
        className="mx-6 mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-500/40 bg-red-950/35 px-4 py-2.5 text-sm text-red-100"
      >
        <div className="flex items-start gap-2.5">
          <AlertTriangle size={16} className="mt-0.5 shrink-0 text-red-400" />
          <div>
            <strong>Backend locale non disponibile.</strong>{" "}
            <span>
              {desktopStatus.backendError ??
                "Impossibile avviare il servizio locale FastAPI. Controlla i log nella cartella dati JARVIS."}
            </span>
          </div>
        </div>
        <button
          type="button"
          onClick={handleRestart}
          disabled={busy}
          className="inline-flex items-center gap-1.5 rounded-md border border-red-400/40 bg-red-900/40 px-3 py-1.5 text-xs font-medium text-red-50 transition-colors hover:bg-red-800/50 disabled:opacity-50"
        >
          <RefreshCw size={13} className={busy ? "animate-spin" : ""} />
          Riavvia backend
        </button>
      </div>
    );
  }

  return (
    <div
      role="status"
      className="mx-6 mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-500/35 bg-amber-950/30 px-4 py-2.5 text-sm text-amber-100"
    >
      <div className="flex items-start gap-2.5">
        <AlertTriangle size={16} className="mt-0.5 shrink-0 text-amber-400" />
        <div>
          <strong>Ollama non rilevato.</strong>{" "}
          <span>
            {desktopStatus.ollama.error ??
              `Impossibile contattare Ollama su ${desktopStatus.ollama.endpoint}.`}{" "}
            JARVIS resta aperto e non scarica modelli automaticamente: avvia o installa Ollama in
            locale quando vuoi usare l’AI.
          </span>
        </div>
      </div>
      <button
        type="button"
        onClick={handleCheckOllama}
        disabled={busy}
        className="inline-flex items-center gap-1.5 rounded-md border border-amber-400/40 bg-amber-900/40 px-3 py-1.5 text-xs font-medium text-amber-50 transition-colors hover:bg-amber-800/50 disabled:opacity-50"
      >
        <RefreshCw size={13} className={busy ? "animate-spin" : ""} />
        Verifica Ollama
      </button>
    </div>
  );
}
