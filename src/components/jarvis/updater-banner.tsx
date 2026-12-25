import { CheckCircle2, Download, Loader2, RefreshCw, Sparkles, X, AlertCircle } from "lucide-react";
import { useState } from "react";
import { isTauriDesktop } from "@/lib/jarvis/tauri-platform";
import type { AppUpdaterState } from "@/hooks/use-app-updater";

function formatBytes(bytes: number): string {
  if (bytes <= 0) return "0 MB";
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function UpdaterBanner({
  updater,
  onCheck,
  onDownload,
  onInstall,
  onDismiss,
}: {
  updater: AppUpdaterState;
  onCheck: () => Promise<void>;
  onDownload: (installAfter?: boolean) => Promise<void>;
  onInstall: () => Promise<void>;
  onDismiss: () => void;
}) {
  const [showNotes, setShowNotes] = useState(false);

  if (!isTauriDesktop()) return null;
  if (updater.status === "idle" || updater.status === "not_configured") return null;
  if (updater.status === "up_to_date" && !updater.message) return null;

  if (updater.status === "checking") {
    return (
      <div
        role="status"
        className="mx-6 mt-3 flex items-center gap-2.5 rounded-lg border border-cyan-500/30 bg-cyan-950/25 px-4 py-2 text-xs text-cyan-100"
      >
        <Loader2 size={14} className="animate-spin text-cyan-400" />
        <span>Controllo aggiornamenti automatici in corso…</span>
      </div>
    );
  }

  if (updater.status === "up_to_date") {
    return (
      <div
        role="status"
        className="mx-6 mt-3 flex items-center justify-between gap-2 rounded-lg border border-emerald-500/25 bg-emerald-950/20 px-4 py-2 text-xs text-emerald-100"
      >
        <div className="flex items-center gap-2">
          <CheckCircle2 size={14} className="text-emerald-400" />
          <span>{updater.message}</span>
        </div>
        <button
          type="button"
          className="text-emerald-200/70 hover:text-emerald-50"
          aria-label="Chiudi avviso aggiornamento"
          onClick={onDismiss}
        >
          <X size={14} />
        </button>
      </div>
    );
  }

  if (updater.status === "error" && updater.error) {
    return (
      <div
        role="alert"
        className="mx-6 mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-500/35 bg-amber-950/25 px-4 py-2 text-xs text-amber-100"
      >
        <div className="flex items-center gap-2">
          <AlertCircle size={14} className="shrink-0 text-amber-400" />
          <span>Errore aggiornamento: {updater.error}</span>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" className="button outlined" onClick={() => void onCheck()}>
            <RefreshCw size={12} /> Riprova
          </button>
          <button
            type="button"
            className="text-amber-200/70 hover:text-amber-50"
            aria-label="Chiudi errore"
            onClick={onDismiss}
          >
            <X size={14} />
          </button>
        </div>
      </div>
    );
  }

  return (
    <div
      role="status"
      className="mx-6 mt-3 rounded-lg border border-cyan-500/40 bg-cyan-950/35 px-4 py-2.5 text-xs text-cyan-50"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          {updater.status === "downloading" || updater.status === "installing" ? (
            <Loader2 size={15} className="shrink-0 animate-spin text-cyan-400" />
          ) : (
            <Sparkles size={15} className="shrink-0 text-cyan-400" />
          )}
          <div>
            <strong>
              {updater.status === "available" &&
                `Nuova versione disponibile: v${updater.availableVersion}`}
              {updater.status === "downloading" &&
                `Download v${updater.availableVersion} in corso…`}
              {updater.status === "ready_to_install" &&
                `v${updater.availableVersion} pronta per l’installazione`}
              {updater.status === "installing" &&
                `Installazione v${updater.availableVersion} e riavvio…`}
            </strong>
            <div className="muted">
              {updater.status === "downloading" && (
                <>
                  {formatBytes(updater.downloadedBytes)}
                  {updater.totalBytes ? ` / ${formatBytes(updater.totalBytes)}` : ""}
                  {updater.progressPercent !== null ? ` · ${updater.progressPercent}%` : ""}
                </>
              )}
              {updater.status === "available" &&
                "Memoria personale, conversazioni e modelli locali non verranno cancellati."}
              {updater.status === "ready_to_install" &&
                "Il backend locale verrà arrestato in modo sicuro prima del riavvio."}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {updater.releaseNotes && (
            <button type="button" className="button" onClick={() => setShowNotes((v) => !v)}>
              {showNotes ? "Nascondi note" : "Note versione"}
            </button>
          )}
          {updater.status === "available" && (
            <button type="button" className="button primary" onClick={() => void onDownload(false)}>
              <Download size={13} /> Scarica aggiornamento
            </button>
          )}
          {updater.status === "ready_to_install" && (
            <button type="button" className="button primary" onClick={() => void onInstall()}>
              <RefreshCw size={13} /> Installa e riavvia
            </button>
          )}
        </div>
      </div>
      {updater.status === "downloading" && updater.progressPercent !== null && (
        <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-white/10">
          <div
            className="h-full bg-cyan-400 transition-all duration-150"
            style={{ width: `${updater.progressPercent}%` }}
          />
        </div>
      )}
      {showNotes && updater.releaseNotes && (
        <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap rounded border border-cyan-500/20 bg-black/30 p-2 text-xs text-cyan-100/90">
          {updater.releaseNotes}
        </pre>
      )}
    </div>
  );
}
