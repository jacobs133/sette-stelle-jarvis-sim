import { useCallback, useEffect, useState } from "react";
import { Download, Loader2, RefreshCw, CheckCircle2, AlertCircle } from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import {
  fetchVoiceConfig,
  fetchVoiceHealth,
  fetchVoiceModels,
  installVoiceModel,
  updateVoiceConfig,
  type VoiceCatalogDto,
  type VoiceConfigDto,
  type VoiceHealthDto,
} from "@/lib/jarvis/voice-api";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectItem,
} from "@/components/ui/select";
import { Panel } from "./shared";

export function VoiceSettingsPanel() {
  const { settings } = useJarvis();
  const [config, setConfig] = useState<VoiceConfigDto | null>(null);
  const [health, setHealth] = useState<VoiceHealthDto | null>(null);
  const [catalog, setCatalog] = useState<VoiceCatalogDto | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [installingKey, setInstallingKey] = useState<string | null>(null);
  const [loadError, setLoadError] = useState("");

  const backendReady = settings.adapter === "http" && !settings.offline;

  const loadAll = useCallback(async () => {
    if (!backendReady) {
      setConfig(null);
      setHealth(null);
      setCatalog(null);
      setLoadError("");
      return;
    }
    setLoading(true);
    setLoadError("");
    try {
      const [cfg, hlth, cat] = await Promise.all([
        fetchVoiceConfig(settings.endpoint),
        fetchVoiceHealth(settings.endpoint),
        fetchVoiceModels(settings.endpoint),
      ]);
      setConfig(cfg);
      setHealth(hlth);
      setCatalog(cat);
    } catch (error) {
      setLoadError(
        error instanceof Error
          ? error.message
          : "Impossibile leggere lo stato del sistema vocale locale.",
      );
    } finally {
      setLoading(false);
    }
  }, [backendReady, settings.endpoint]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function applyUpdate(patch: Parameters<typeof updateVoiceConfig>[1]) {
    if (!backendReady) return;
    setSaving(true);
    try {
      const updated = await updateVoiceConfig(settings.endpoint, patch);
      setConfig(updated);
      const hlth = await fetchVoiceHealth(settings.endpoint);
      setHealth(hlth);
      toast.success("Configurazione vocale locale salvata.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Errore durante il salvataggio vocale.");
    } finally {
      setSaving(false);
    }
  }

  async function handleInstall(kind: "stt" | "tts" | "vad", name: string) {
    if (!backendReady) return;
    const key = `${kind}:${name}`;
    setInstallingKey(key);
    try {
      const res = await installVoiceModel(settings.endpoint, kind, name);
      toast.success(res.message);
      await loadAll();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "Download del modello locale non riuscito.",
      );
    } finally {
      setInstallingKey(null);
    }
  }

  const voiceChoices = Array.from(
    new Set([
      ...(config?.installed_voices ?? []),
      ...(catalog?.models.filter((m) => m.kind === "tts").map((m) => m.name) ?? []),
      "it_IT-paola-medium",
    ]),
  );

  const sttChoices = ["tiny", "base", "small", "medium"];

  return (
    <Panel
      title="Voce locale (V3)"
      extra={
        backendReady ? (
          <button
            type="button"
            className="button outlined"
            onClick={() => void loadAll()}
            disabled={loading}
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna stato
          </button>
        ) : undefined
      }
    >
      <div className="settings-section">
        {!backendReady ? (
          <p className="muted">
            Collega il backend locale (adapter HTTP e modalità offline disattivata) per gestire STT,
            TTS, VAD e voci italiane offline.
          </p>
        ) : loadError ? (
          <p className="connection-result" role="alert">
            {loadError}
          </p>
        ) : (
          <>
            <div className="setting-row">
              <div>
                <strong>Attiva assistente vocale locale</strong>
                <p>
                  Abilita Push-to-Talk interrompibile con faster-whisper (CPU int8), Silero VAD e
                  Piper. Nessun audio viene salvato su disco né inviato al cloud.
                </p>
              </div>
              <Switch
                aria-label="Attiva assistente vocale locale"
                checked={config?.enabled ?? false}
                disabled={saving || loading}
                onCheckedChange={(enabled) => void applyUpdate({ enabled })}
              />
            </div>

            {health && (
              <div className="space-y-2 rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span>
                    <strong>STT</strong> ({health.stt.provider})
                  </span>
                  <span className={health.stt.available ? "text-emerald-400" : "text-amber-400"}>
                    {health.stt.available ? "Pronto" : health.stt.status}
                  </span>
                </div>
                <p className="muted">{health.stt.message}</p>

                <div className="flex items-center justify-between gap-2 pt-1">
                  <span>
                    <strong>TTS</strong> ({health.tts.provider})
                  </span>
                  <span className={health.tts.available ? "text-emerald-400" : "text-amber-400"}>
                    {health.tts.available ? "Pronto" : health.tts.status}
                  </span>
                </div>
                <p className="muted">{health.tts.message}</p>

                <div className="flex items-center justify-between gap-2 pt-1">
                  <span>
                    <strong>VAD</strong> ({health.vad.provider})
                  </span>
                  <span className={health.vad.available ? "text-emerald-400" : "text-amber-400"}>
                    {health.vad.available ? "Pronto" : health.vad.status}
                  </span>
                </div>
                <p className="muted">{health.vad.message}</p>
              </div>
            )}

            <label className="setting-field">
              Modello Whisper (STT locale)
              <Select
                value={config?.stt_model ?? "small"}
                onValueChange={(value) => void applyUpdate({ stt_model: value })}
                disabled={saving}
              >
                <SelectTrigger aria-label="Modello Whisper">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {sttChoices.map((model) => (
                    <SelectItem key={model} value={model}>
                      {model}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            <label className="setting-field">
              Voce italiana Piper (TTS locale)
              <Select
                value={config?.tts_voice ?? "it_IT-paola-medium"}
                onValueChange={(value) => void applyUpdate({ tts_voice: value })}
                disabled={saving}
              >
                <SelectTrigger aria-label="Voce italiana Piper">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {voiceChoices.map((voice) => (
                    <SelectItem key={voice} value={voice}>
                      {voice}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            <label className="setting-field">
              Dispositivo di calcolo (consigliato: cpu per lasciare la VRAM a Qwen)
              <Select
                value={config?.device ?? "cpu"}
                onValueChange={(value) =>
                  void applyUpdate({ device: value as "cpu" | "cuda" | "auto" })
                }
                disabled={saving}
              >
                <SelectTrigger aria-label="Dispositivo vocale">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="cpu">cpu (consigliato)</SelectItem>
                  <SelectItem value="cuda">cuda</SelectItem>
                  <SelectItem value="auto">auto</SelectItem>
                </SelectContent>
              </Select>
            </label>

            {catalog && (
              <div className="space-y-2 pt-2">
                <strong className="text-xs uppercase tracking-wide text-muted-foreground">
                  Modelli locali (download una tantum, poi offline)
                </strong>
                {catalog.models_dir && (
                  <p className="muted break-all text-xs">Cartella: {catalog.models_dir}</p>
                )}
                <div className="space-y-2">
                  {catalog.models.map((item) => {
                    const key = `${item.kind}:${item.name}`;
                    const busy = installingKey === key;
                    return (
                      <div
                        key={key}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 px-3 py-2 text-xs"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5 font-medium">
                            {item.installed ? (
                              <CheckCircle2 size={13} className="shrink-0 text-emerald-400" />
                            ) : (
                              <AlertCircle size={13} className="shrink-0 text-amber-400" />
                            )}
                            <span>{item.label}</span>
                            <span className="text-muted-foreground">· {item.size_label}</span>
                          </div>
                          <p className="muted mt-0.5">{item.description}</p>
                        </div>
                        <button
                          type="button"
                          className="button outlined"
                          disabled={item.installed || installingKey !== null}
                          onClick={() => void handleInstall(item.kind, item.name)}
                        >
                          {busy ? (
                            <>
                              <Loader2 size={13} className="animate-spin" /> Scaricamento…
                            </>
                          ) : item.installed ? (
                            "Installato"
                          ) : (
                            <>
                              <Download size={13} /> Scarica
                            </>
                          )}
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </Panel>
  );
}
