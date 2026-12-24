import { useState } from "react";
import { Save, PlugZap, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import { HttpAdapter } from "@/lib/jarvis/api";
import { validateEndpoint, type Settings } from "@/lib/jarvis/contracts";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectItem,
} from "@/components/ui/select";
import { PageHeading, Panel } from "./shared";
function Choice({
  label,
  value,
  values,
  onChange,
}: {
  label: string;
  value: string;
  values: string[];
  onChange: (v: string) => void;
}) {
  return (
    <label className="setting-field">
      {label}
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger aria-label={label}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {values.map((v) => (
            <SelectItem value={v} key={v}>
              {v}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </label>
  );
}
function Toggle({
  label,
  description,
  checked,
  onChange,
}: {
  label: string;
  description: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <div className="setting-row">
      <div>
        <strong>{label}</strong>
        <p>{description}</p>
      </div>
      <Switch aria-label={label} checked={checked} onCheckedChange={onChange} />
    </div>
  );
}
export function SettingsPage() {
  const { settings, setSettings, setBackendStatus } = useJarvis();
  const [draft, setDraft] = useState<Settings>(settings);
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState("");
  function change<K extends keyof Settings>(key: K, value: Settings[K]) {
    setDraft((prev) => ({ ...prev, [key]: value }));
  }
  async function test() {
    if (!validateEndpoint(draft.endpoint)) {
      setResult("Inserisci un indirizzo HTTP/HTTPS senza credenziali.");
      return;
    }
    if (draft.offline) {
      setResult(
        "La modalità offline blocca anche le richieste al backend locale. Disattivala per autorizzare una richiesta all’indirizzo indicato.",
      );
      return;
    }
    setTesting(true);
    setResult("");
    try {
      const status = await new HttpAdapter(draft.endpoint).health();
      setBackendStatus(status);
      const installedHint =
        status.status === "model_missing" && status.installedModels?.length
          ? ` Modelli rilevati: ${status.installedModels.join(", ")}.`
          : "";
      setResult(`${status.message}${installedHint}`);
    } catch (error) {
      const message =
        error instanceof Error && error.message
          ? error.message
          : "Backend non raggiungibile. Verifica indirizzo, servizio locale e autorizzazione CORS.";
      setBackendStatus({
        connected: false,
        status: "backend_unreachable",
        message: "Backend non raggiungibile.",
      });
      setResult(
        message.includes("Failed to fetch")
          ? "Backend non raggiungibile. Verifica che il servizio locale sia avviato su 127.0.0.1:8000 e che CORS autorizzi questa origine."
          : message,
      );
    } finally {
      setTesting(false);
    }
  }
  function save() {
    if (!validateEndpoint(draft.endpoint)) {
      toast.error("Indirizzo backend non valido. Non inserire credenziali.");
      return;
    }
    setSettings({ ...draft, internet: draft.offline ? false : draft.internet });
    toast.success("Impostazioni salvate nella sessione. I servizi futuri non vengono avviati.");
  }
  return (
    <div className="page">
      <PageHeading
        eyebrow="IL CONTROLLO È TUO"
        title="Impostazioni"
        description="Configura il tuo ambiente. Connettiti soltanto quando lo decidi tu."
        action={
          <button className="button primary" onClick={save}>
            <Save size={15} /> Salva impostazioni
          </button>
        }
      />
      <div className="demo-notice">
        <ShieldCheck size={15} /> Configurazione di sessione: non persistente. I controlli per
        servizi futuri non attivano funzionalità native.
      </div>
      <div className="settings-grid">
        <Panel title="Generali">
          <div className="settings-section">
            <Choice
              label="Lingua dell’interfaccia"
              value="Italiano"
              values={["Italiano"]}
              onChange={() => {}}
            />
            <Choice
              label="Tema"
              value={draft.theme === "scuro" ? "Scuro" : "Chiaro"}
              values={["Scuro", "Chiaro"]}
              onChange={(v) => change("theme", v === "Scuro" ? "scuro" : "chiaro")}
            />
            <Toggle
              label="Preferenze di avvio"
              description="Avvio automatico previsto per il futuro client desktop."
              checked={draft.startup}
              onChange={(v) => change("startup", v)}
            />
          </div>
        </Panel>
        <Panel title="Connessioni">
          <div className="settings-section">
            <label className="setting-field">
              Indirizzo backend
              <input
                className="input"
                aria-label="Indirizzo backend"
                value={draft.endpoint}
                onChange={(e) => change("endpoint", e.target.value)}
                placeholder="http://localhost:8000"
              />
            </label>
            <Choice
              label="Adapter"
              value={draft.adapter === "demo" ? "Demo (simulazione)" : "HTTP (backend reale)"}
              values={["Demo (simulazione)", "HTTP (backend reale)"]}
              onChange={(v) => change("adapter", v.startsWith("Demo") ? "demo" : "http")}
            />
            <p className="muted">
              Nessuna connessione automatica. Il test invia soltanto una richiesta di stato
              all’indirizzo indicato.
            </p>
            <button className="button outlined" onClick={test} disabled={testing}>
              <PlugZap size={15} />
              {testing ? "Verifica in corso…" : "Verifica connessione"}
            </button>
            {result && (
              <p className="connection-result" role="status">
                {result}
              </p>
            )}
          </div>
        </Panel>
        <Panel title="Intelligenza artificiale · futura">
          <div className="settings-section">
            <Choice
              label="Provider locale"
              value={draft.provider}
              values={["Ollama", "llama.cpp"]}
              onChange={(v) => change("provider", v)}
            />
            <label className="setting-field">
              Modello preferito
              <input
                className="input"
                value={draft.model}
                onChange={(e) => change("model", e.target.value)}
              />
            </label>
            <label className="setting-field">
              Temperature · {draft.temperature}
              <input
                type="range"
                min="0"
                max="2"
                step="0.1"
                value={draft.temperature}
                onChange={(e) => change("temperature", Number(e.target.value))}
              />
            </label>
            <label className="setting-field">
              Lunghezza del contesto
              <input
                className="input"
                type="number"
                min="256"
                max="131072"
                value={draft.context}
                onChange={(e) =>
                  change("context", Math.max(256, Math.min(131072, Number(e.target.value))))
                }
              />
            </label>
            <p className="muted">
              Caricamento modelli non implementato. Nessun modello viene scaricato o avviato.
            </p>
          </div>
        </Panel>
        <Panel title="Voce · futura">
          <div className="settings-section">
            <Choice
              label="Microfono"
              value="Non collegato"
              values={["Non collegato"]}
              onChange={() => {}}
            />
            <Choice
              label="Lingua riconoscimento"
              value="Italiano"
              values={["Italiano"]}
              onChange={() => {}}
            />
            <label className="setting-field">
              Voce preferita
              <input
                className="input"
                value={draft.voice}
                onChange={(e) => change("voice", e.target.value)}
              />
            </label>
            <label className="setting-field">
              Parola di attivazione
              <input
                className="input"
                value={draft.wakeWord}
                onChange={(e) => change("wakeWord", e.target.value)}
              />
            </label>
            <p className="muted">
              Whisper.cpp e sintesi vocale locale da integrare. Nessun accesso al microfono viene
              richiesto.
            </p>
          </div>
        </Panel>
        <Panel title="Privacy">
          <div className="settings-section">
            <Toggle
              label="Modalità offline"
              description="Blocca tutte le richieste HTTP dell’app, compreso il backend locale. Disattivala per collegarti a 127.0.0.1:8000."
              checked={draft.offline}
              onChange={(v) =>
                setDraft((prev) => ({ ...prev, offline: v, internet: v ? false : prev.internet }))
              }
            />
            <Toggle
              label="Accesso a Internet"
              description="Preferenza futura. Nessuna navigazione o ricerca Internet implementata."
              checked={draft.internet}
              onChange={(v) => {
                if (draft.offline && v) {
                  toast.info("Disattiva prima la modalità offline.");
                  return;
                }
                change("internet", v);
              }}
            />
            <label className="setting-field">
              Conservazione futura dei dati (giorni)
              <input
                className="input"
                type="number"
                min="1"
                max="3650"
                value={draft.retention}
                onChange={(e) =>
                  change("retention", Math.max(1, Math.min(3650, Number(e.target.value))))
                }
              />
            </label>
            <Toggle
              label="Registrazione delle attività"
              description="Preferenza futura. Nessun contenuto personale viene inviato ai log dell’app."
              checked={draft.logging}
              onChange={(v) => change("logging", v)}
            />
          </div>
        </Panel>
        <Panel title="Sicurezza">
          <div className="settings-section">
            <Toggle
              label="Conferme obbligatorie per operazioni future"
              description="Preferenza per il backend. Le eliminazioni nella demo richiedono sempre conferma."
              checked={draft.confirmations}
              onChange={(v) => change("confirmations", v)}
            />
            <div className="setting-row">
              <div>
                <strong>Permessi di sistema</strong>
                <p>Nessun accesso nativo a file, programmi o sistema operativo.</p>
              </div>
              <ShieldCheck size={18} />
            </div>
            <div className="setting-row">
              <div>
                <strong>Dispositivi attendibili</strong>
                <p>Nessun dispositivo registrato. Pairing sicuro da sviluppare nel backend.</p>
              </div>
            </div>
          </div>
        </Panel>
      </div>
    </div>
  );
}
