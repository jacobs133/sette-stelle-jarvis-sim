import { RefreshCw, Download, ShieldCheck, CheckCircle2, AlertCircle } from "lucide-react";
import { Switch } from "@/components/ui/switch";
import { isTauriDesktop } from "@/lib/jarvis/tauri-platform";
import type { AppUpdaterState } from "@/hooks/use-app-updater";
import { Panel } from "./shared";

export function UpdaterSettingsPanel({
  updater,
  onCheck,
  onDownload,
  onInstall,
  onUpdatePrefs,
}: {
  updater: AppUpdaterState;
  onCheck: () => Promise<void>;
  onDownload: (installAfter?: boolean) => Promise<void>;
  onInstall: () => Promise<void>;
  onUpdatePrefs: (patch: Partial<AppUpdaterState["preferences"]>) => Promise<void>;
}) {
  const desktop = isTauriDesktop();

  return (
    <Panel
      title="Aggiornamenti automatici"
      extra={
        desktop ? (
          <button
            type="button"
            className="button outlined"
            disabled={updater.status === "checking" || updater.status === "downloading"}
            onClick={() => void onCheck()}
          >
            <RefreshCw size={13} className={updater.status === "checking" ? "animate-spin" : ""} />
            Controlla ora
          </button>
        ) : undefined
      }
    >
      <div className="settings-section">
        <div className="setting-row">
          <div>
            <strong>Versione corrente</strong>
            <p>
              JARVIS v{updater.currentVersion} · Aggiornamenti firmati tramite GitHub Releases
              (Tauri 2 Updater).
            </p>
          </div>
          {updater.status === "up_to_date" ? (
            <CheckCircle2 size={18} className="text-emerald-400" />
          ) : updater.status === "error" || updater.status === "not_configured" ? (
            <AlertCircle size={18} className="text-amber-400" />
          ) : (
            <ShieldCheck size={18} />
          )}
        </div>

        {!desktop ? (
          <p className="muted">
            Il sistema di aggiornamento automatico firmato è attivo nell’applicazione desktop
            Windows (Tauri 2).
          </p>
        ) : (
          <>
            {updater.status === "not_configured" && (
              <p className="connection-result" role="status">
                {updater.message}
              </p>
            )}
            {updater.status === "available" && (
              <div className="space-y-2 rounded-md border border-cyan-500/35 bg-cyan-950/25 p-3 text-xs">
                <strong>Nuova versione disponibile: v{updater.availableVersion}</strong>
                {updater.releaseNotes && <p className="muted">{updater.releaseNotes}</p>}
                <button
                  type="button"
                  className="button primary"
                  onClick={() => void onDownload(false)}
                >
                  <Download size={13} /> Scarica v{updater.availableVersion}
                </button>
              </div>
            )}
            {updater.status === "ready_to_install" && (
              <button type="button" className="button primary" onClick={() => void onInstall()}>
                <RefreshCw size={13} /> Installa v{updater.availableVersion} e riavvia
              </button>
            )}
            {updater.error && (
              <p className="connection-result" role="alert">
                {updater.error}
              </p>
            )}
            <div className="setting-row">
              <div>
                <strong>Controlla all’avvio</strong>
                <p>Verifica immediatamente nuove versioni firmate quando apri JARVIS.</p>
              </div>
              <Switch
                aria-label="Controlla aggiornamenti all’avvio"
                checked={updater.preferences.autoCheckOnStart}
                onCheckedChange={(v) => void onUpdatePrefs({ autoCheckOnStart: v })}
              />
            </div>
            <div className="setting-row">
              <div>
                <strong>Download automatico in background</strong>
                <p>
                  Scarica automaticamente l’aggiornamento verificato. L’installazione richiede
                  conferma e non tocca memoria né impostazioni.
                </p>
              </div>
              <Switch
                aria-label="Download automatico in background"
                checked={updater.preferences.autoInstall}
                onCheckedChange={(v) => void onUpdatePrefs({ autoInstall: v })}
              />
            </div>
            <label className="setting-field">
              Intervallo controllo periodico (ore)
              <input
                className="input"
                type="number"
                min="1"
                max="168"
                value={updater.preferences.checkIntervalHours}
                onChange={(e) =>
                  void onUpdatePrefs({
                    checkIntervalHours: Math.max(1, Math.min(168, Number(e.target.value) || 6)),
                  })
                }
              />
            </label>
            <p className="muted text-xs">
              Memoria personale, cronologia conversazioni, configurazioni e modelli locali risiedono
              in %LOCALAPPDATA%\JARVIS\ e non vengono mai rimossi durante un aggiornamento.
              {updater.lastCheckedAt &&
                ` Ultimo controllo: ${new Date(updater.lastCheckedAt).toLocaleString("it-IT")}.`}
            </p>
          </>
        )}
      </div>
    </Panel>
  );
}
