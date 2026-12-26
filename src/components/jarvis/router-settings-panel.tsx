import { useCallback, useEffect, useState } from "react";
import { AlertCircle, Cpu, RefreshCw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import type { RouterMode } from "@/lib/jarvis/contracts";
import {
  clearRouterLogs,
  fetchRouterLogs,
  fetchRouterStatus,
  refreshRouterModels,
  updateRouterConfig,
  type RouterConfigUpdateDto,
  type RouterStatusDto,
  type RoutingLogEntryDto,
} from "@/lib/jarvis/router-api";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Panel } from "./shared";

const MODE_LABELS: Record<RouterMode, string> = {
  auto: "AUTO — Bilanciamento intelligente",
  speed: "SPEED — Priorità velocità e reattività",
  quality: "QUALITY — Priorità qualità e ragionamento",
  manual: "MANUAL — Modello scelto da te",
};

function formatGb(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value)
    ? `${value.toFixed(1)} GB`
    : "Non disponibile";
}

function formatPct(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value)
    ? `${Math.round(value)}%`
    : "Non disponibile";
}

function formatShortTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleTimeString("it-IT", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function RouterSettingsPanel() {
  const { settings } = useJarvis();
  const [status, setStatus] = useState<RouterStatusDto | null>(null);
  const [logs, setLogs] = useState<RoutingLogEntryDto[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [clearingLogs, setClearingLogs] = useState(false);
  const [loadError, setLoadError] = useState("");

  const backendReady = settings.adapter === "http" && !settings.offline;

  const loadAll = useCallback(
    async (forceRefresh = false) => {
      if (!backendReady) {
        setStatus(null);
        setLogs([]);
        setLoadError("");
        return;
      }
      setLoading(true);
      setLoadError("");
      try {
        const [st, lg] = await Promise.all([
          forceRefresh
            ? refreshRouterModels(settings.endpoint)
            : fetchRouterStatus(settings.endpoint),
          fetchRouterLogs(settings.endpoint, 15),
        ]);
        setStatus(st);
        setLogs(lg.entries);
      } catch (error) {
        setLoadError(
          error instanceof Error
            ? error.message
            : "Impossibile leggere lo stato dell’Intelligent Model Router.",
        );
      } finally {
        setLoading(false);
      }
    },
    [backendReady, settings.endpoint],
  );

  useEffect(() => {
    void loadAll(false);
  }, [loadAll]);

  async function applyUpdate(patch: RouterConfigUpdateDto) {
    if (!backendReady) return;
    setSaving(true);
    try {
      const updated = await updateRouterConfig(settings.endpoint, patch);
      setStatus((prev) => (prev ? { ...prev, config: updated } : prev));
      toast.success("Preferenze Model Router salvate localmente.");
    } catch (error) {
      toast.error(
        error instanceof Error
          ? error.message
          : "Errore durante il salvataggio delle preferenze router.",
      );
    } finally {
      setSaving(false);
    }
  }

  async function handleClearLogs() {
    if (!backendReady) return;
    setClearingLogs(true);
    try {
      await clearRouterLogs(settings.endpoint);
      setLogs([]);
      toast.success("Cronologia decisionale svuotata.");
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "Impossibile svuotare i log del router.",
      );
    } finally {
      setClearingLogs(false);
    }
  }

  const config = status?.config;
  const hardware = status?.hardware;
  const models = status?.models ?? [];
  const manualValue = config?.manual_model ?? "__none__";
  const manualMissingFromList = Boolean(
    config?.manual_model && !models.some((m) => m.name === config.manual_model),
  );

  return (
    <Panel
      title="Intelligent Model Router (v0.3.0)"
      extra={
        backendReady ? (
          <button
            type="button"
            className="button outlined"
            onClick={() => void loadAll(true)}
            disabled={loading}
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna modelli
          </button>
        ) : undefined
      }
    >
      <div className="settings-section">
        {!backendReady ? (
          <p className="muted">
            Collega il backend locale (adapter HTTP e modalità offline disattivata) per gestire la
            selezione dinamica dei modelli Ollama, le risorse hardware e i log decisionali.
          </p>
        ) : loadError ? (
          <p className="connection-result" role="alert">
            {loadError}
          </p>
        ) : config ? (
          <>
            <div className="setting-row">
              <div>
                <strong>Selezione dinamica del modello</strong>
                <p>
                  Sceglie il modello locale più adatto a ogni richiesta usando discovery reale di
                  Ollama e risorse disponibili. Nessun download automatico.
                </p>
              </div>
              <Switch
                aria-label="Selezione dinamica del modello"
                checked={config.enabled}
                disabled={saving || loading}
                onCheckedChange={(enabled) => void applyUpdate({ enabled })}
              />
            </div>

            <label className="setting-field">
              Modalità di routing
              <Select
                value={config.mode}
                onValueChange={(value) => void applyUpdate({ mode: value as RouterMode })}
                disabled={saving}
              >
                <SelectTrigger aria-label="Modalità di routing">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(["auto", "speed", "quality", "manual"] as RouterMode[]).map((mode) => (
                    <SelectItem key={mode} value={mode}>
                      {MODE_LABELS[mode]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            {config.mode === "manual" && (
              <div className="space-y-3 rounded-md border border-border/60 bg-background/40 p-3">
                <label className="setting-field">
                  Modello manuale selezionato
                  <Select
                    value={manualValue}
                    onValueChange={(value) =>
                      void applyUpdate({
                        manual_model: value === "__none__" ? "" : value,
                      })
                    }
                    disabled={saving}
                  >
                    <SelectTrigger aria-label="Modello manuale">
                      <SelectValue placeholder="Seleziona un modello installato" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="__none__">Usa modello predefinito del backend</SelectItem>
                      {manualMissingFromList && config.manual_model && (
                        <SelectItem value={config.manual_model}>
                          {config.manual_model} (non rilevato)
                        </SelectItem>
                      )}
                      {models.map((m) => (
                        <SelectItem key={m.name} value={m.name}>
                          {m.name}
                          {m.loaded_in_vram ? " · in VRAM" : ""}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </label>

                {manualMissingFromList && (
                  <p className="flex items-start gap-1.5 text-xs text-amber-400" role="status">
                    <AlertCircle size={13} className="mt-0.5 shrink-0" />
                    <span>
                      Il modello selezionato manualmente non è attualmente rilevato su Ollama.
                    </span>
                  </p>
                )}

                <div className="setting-row">
                  <div>
                    <strong>Fallback se il modello manuale manca</strong>
                    <p>
                      Se disattivato, JARVIS mostra un errore esplicito invece di cambiare modello
                      senza preavviso.
                    </p>
                  </div>
                  <Switch
                    aria-label="Fallback modello manuale"
                    checked={config.allow_manual_fallback}
                    disabled={saving}
                    onCheckedChange={(allow_manual_fallback) =>
                      void applyUpdate({ allow_manual_fallback })
                    }
                  />
                </div>
              </div>
            )}

            <label className="setting-field">
              Bilanciamento Velocità / Qualità (AUTO) ·{" "}
              {Math.round(config.speed_quality_bias * 100)}% qualità
              <input
                type="range"
                min="0"
                max="1"
                step="0.05"
                value={config.speed_quality_bias}
                disabled={saving}
                onChange={(e) => {
                  const bias = Number(e.target.value);
                  setStatus((prev) =>
                    prev ? { ...prev, config: { ...prev.config, speed_quality_bias: bias } } : prev,
                  );
                }}
                onMouseUp={(e) =>
                  void applyUpdate({
                    speed_quality_bias: Number((e.target as HTMLInputElement).value),
                  })
                }
                onTouchEnd={(e) =>
                  void applyUpdate({
                    speed_quality_bias: Number((e.target as HTMLInputElement).value),
                  })
                }
                onKeyUp={(e) =>
                  void applyUpdate({
                    speed_quality_bias: Number((e.target as HTMLInputElement).value),
                  })
                }
              />
            </label>

            <div className="setting-row">
              <div>
                <strong>Mantieni modello attivo in VRAM</strong>
                <p>
                  Riduce caricamenti e swap frequenti quando la differenza di punteggio tra due
                  modelli è minima.
                </p>
              </div>
              <Switch
                aria-label="Mantieni modello attivo in VRAM"
                checked={config.keep_loaded_preference}
                disabled={saving}
                onCheckedChange={(keep_loaded_preference) =>
                  void applyUpdate({ keep_loaded_preference })
                }
              />
            </div>

            <div className="setting-row">
              <div>
                <strong>Priorità reattività per la voce</strong>
                <p>
                  Nelle richieste vocali semplici o medie privilegia modelli rapidi per abbassare la
                  latenza del parlato.
                </p>
              </div>
              <Switch
                aria-label="Priorità reattività per la voce"
                checked={config.voice_prefer_speed}
                disabled={saving}
                onCheckedChange={(voice_prefer_speed) => void applyUpdate({ voice_prefer_speed })}
              />
            </div>

            {hardware && (
              <div className="space-y-1.5 rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex items-center gap-1.5 font-medium">
                  <Cpu size={14} />
                  <span>Risorse locali rilevate</span>
                  <span className="text-muted-foreground">· {hardware.detection_source}</span>
                </div>
                <div className="grid grid-cols-2 gap-x-4 gap-y-1 pt-1">
                  <div>
                    <span className="text-muted-foreground">GPU: </span>
                    <strong>{hardware.gpu_name ?? "Non disponibile"}</strong>
                  </div>
                  <div>
                    <span className="text-muted-foreground">Carico GPU: </span>
                    <strong>{formatPct(hardware.gpu_percent)}</strong>
                  </div>
                  <div>
                    <span className="text-muted-foreground">VRAM libera: </span>
                    <strong>
                      {hardware.vram_total_gb !== null
                        ? `${formatGb(hardware.vram_available_gb)} / ${formatGb(hardware.vram_total_gb)}`
                        : "Non disponibile"}
                    </strong>
                  </div>
                  <div>
                    <span className="text-muted-foreground">RAM libera: </span>
                    <strong>
                      {hardware.ram_total_gb !== null
                        ? `${formatGb(hardware.ram_available_gb)} / ${formatGb(hardware.ram_total_gb)}`
                        : "Non disponibile"}
                    </strong>
                  </div>
                  <div>
                    <span className="text-muted-foreground">CPU: </span>
                    <strong>{formatPct(hardware.cpu_percent)}</strong>
                  </div>
                </div>
                {hardware.notes.length > 0 && (
                  <p className="muted pt-1">{hardware.notes.join(" · ")}</p>
                )}
              </div>
            )}

            <div className="space-y-2 pt-1">
              <div className="flex items-center justify-between gap-2">
                <strong className="text-xs uppercase tracking-wide text-muted-foreground">
                  Modelli rilevati su Ollama ({models.length})
                </strong>
                <span
                  className={
                    status?.ollama_available ? "text-xs text-emerald-400" : "text-xs text-amber-400"
                  }
                >
                  {status?.ollama_available ? "Ollama raggiungibile" : "Ollama non raggiungibile"}
                </span>
              </div>
              {status?.discovery_error && (
                <p className="text-xs text-amber-400" role="status">
                  {status.discovery_error}
                </p>
              )}
              {models.length === 0 ? (
                <p className="muted text-xs">
                  Nessun modello conversazionale rilevato. Verifica che Ollama sia avviato e che ci
                  siano modelli installati localmente.
                </p>
              ) : (
                <div className="space-y-2">
                  {models.map((model) => (
                    <div
                      key={model.name}
                      className="rounded-md border border-border/60 px-3 py-2 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-medium">
                          {model.name}
                          {model.loaded_in_vram && (
                            <span className="ml-2 text-emerald-400">· in VRAM</span>
                          )}
                        </span>
                        <span className="text-muted-foreground">
                          {model.parameter_billions ? `${model.parameter_billions}B · ` : ""}
                          {model.quantization ? `${model.quantization} · ` : ""}~
                          {model.estimated_vram_gb.toFixed(1)} GB VRAM
                        </span>
                      </div>
                      <p className="muted mt-0.5">
                        Capability: {model.capabilities.join(", ")} · contesto{" "}
                        {model.context_length.toLocaleString("it-IT")} token
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {status?.last_decision && (
              <div className="space-y-1 rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <strong className="uppercase tracking-wide text-muted-foreground">
                  Ultima decisione del router
                </strong>
                <p>
                  <strong>{status.last_decision.selected_model}</strong> ·{" "}
                  {status.last_decision.mode.toUpperCase()} ·{" "}
                  {status.last_decision.classification.category_label} (
                  {status.last_decision.selection_time_ms.toFixed(2)} ms)
                </p>
                <p className="muted">{status.last_decision.reason}</p>
              </div>
            )}

            <div className="space-y-2 pt-1">
              <div className="flex items-center justify-between gap-2">
                <strong className="text-xs uppercase tracking-wide text-muted-foreground">
                  Log tecnici recenti ({logs.length})
                </strong>
                {logs.length > 0 && (
                  <button
                    type="button"
                    className="button outlined"
                    disabled={clearingLogs}
                    onClick={() => void handleClearLogs()}
                  >
                    <Trash2 size={13} /> Svuota log
                  </button>
                )}
              </div>
              <p className="muted text-xs">
                Solo metadati decisionali: nessun testo di prompt, memoria o credenziale viene mai
                registrato.
              </p>
              {logs.length === 0 ? (
                <p className="muted text-xs">Nessuna decisione registrata in questa sessione.</p>
              ) : (
                <div className="max-h-52 space-y-1.5 overflow-y-auto pr-1">
                  {logs.map((entry) => (
                    <div
                      key={entry.id}
                      className="rounded-md border border-border/50 px-2.5 py-2 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-1">
                        <span>
                          <strong>{entry.selected_model}</strong> · {entry.mode.toUpperCase()}
                          {entry.input_mode === "voice" ? " · voce" : ""}
                          {entry.fallback_used ? (
                            <span className="ml-1.5 text-amber-400">· fallback</span>
                          ) : null}
                        </span>
                        <span className="text-muted-foreground">
                          {formatShortTime(entry.timestamp)} · {entry.selection_time_ms.toFixed(1)}{" "}
                          ms
                        </span>
                      </div>
                      <p className="muted mt-0.5">
                        {entry.task_category_label} ({Math.round(entry.complexity * 100)}%) —{" "}
                        {entry.reason}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        ) : (
          <p className="muted">Caricamento stato Model Router in corso…</p>
        )}
      </div>
    </Panel>
  );
}
