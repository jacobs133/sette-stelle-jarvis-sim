import { useCallback, useEffect, useState } from "react";
import { Network, ShieldCheck, ArrowUpRight, RefreshCw, AlertCircle } from "lucide-react";
import { useJarvis } from "@/lib/jarvis/store";
import { fetchSpecialistAgents, type SpecialistAgentDto } from "@/lib/jarvis/autonomy-api";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { PageHeading, Badge } from "./shared";

export function AgentsPage() {
  const { settings, backendStatus } = useJarvis();
  const [agents, setAgents] = useState<SpecialistAgentDto[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [detail, setDetail] = useState<SpecialistAgentDto | null>(null);

  const backendReady = settings.adapter === "http" && !settings.offline && backendStatus.connected;

  const load = useCallback(async () => {
    if (!backendReady) {
      setAgents([]);
      setError("");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const res = await fetchSpecialistAgents(settings.endpoint);
      setAgents(res.agents);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Impossibile caricare gli agenti.");
    } finally {
      setLoading(false);
    }
  }, [backendReady, settings.endpoint]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="page">
      <PageHeading
        eyebrow="INTELLIGENZA MODULARE"
        title="Agenti"
        description="Sette specialisti locali con allowlist tool e limiti di rischio applicati dal backend."
      />
      <div className="filters">
        <button
          className="button outlined"
          onClick={() => void load()}
          disabled={loading || !backendReady}
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna stato
        </button>
      </div>
      {!backendReady && (
        <div className="panel content-card">
          <p className="muted">
            <AlertCircle size={14} className="mr-1 inline" /> Backend locale non connesso. Connetti
            il backend Python per visualizzare lo stato reale dei 7 agenti specializzati.
          </p>
        </div>
      )}
      {error && (
        <div className="panel content-card" role="alert">
          <p className="connection-result">{error}</p>
        </div>
      )}
      <div className="content-grid">
        {agents.map((a) => (
          <article className="panel content-card" key={a.id}>
            <div className="card-top">
              <span className="agent-avatar">
                <Network size={20} />
              </span>
              <Badge tone={a.active_tasks > 0 ? "cyan" : "success"}>
                {a.active_tasks > 0 ? `ATTIVO (${a.active_tasks})` : "PRONTO"}
              </Badge>
            </div>
            <h3>{a.name}</h3>
            <p className="agent-description">{a.description}</p>
            <div className="agent-permissions">
              <Badge tone={a.max_risk_ceiling === "high" ? "amber" : "default"}>
                Limite: {a.max_risk_ceiling.toUpperCase()}
              </Badge>
              <Badge>Router: {a.routing_hint}</Badge>
              {a.handles_external_data && <Badge tone="amber">Dati esterni (taint)</Badge>}
            </div>
            <div className="card-bottom">
              <span>{a.allowed_tools.length} tool autorizzati</span>
              <button className="button outlined" onClick={() => setDetail(a)}>
                Dettagli <ArrowUpRight size={13} />
              </button>
            </div>
          </article>
        ))}
      </div>
      <Dialog open={!!detail} onOpenChange={() => setDetail(null)}>
        <DialogContent>
          <DialogTitle>{detail?.name}</DialogTitle>
          <DialogDescription>
            {detail?.role} · Limite massimo backend: {detail?.max_risk_ceiling.toUpperCase()}
          </DialogDescription>
          <p className="muted">{detail?.description}</p>
          <h3>Tool autorizzati (allowlist rigida)</h3>
          <div className="agent-permissions">
            {detail?.allowed_tools.map((tool) => (
              <Badge key={tool}>
                <ShieldCheck size={11} className="mr-1" />
                {tool}
              </Badge>
            ))}
          </div>
          <h3>Capacità</h3>
          <div className="agent-permissions">
            {detail?.capabilities.map((cap) => (
              <Badge key={cap}>{cap}</Badge>
            ))}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
