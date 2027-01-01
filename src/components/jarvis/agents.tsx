import { useCallback, useEffect, useState } from "react";
import {
  Network,
  ShieldCheck,
  ArrowUpRight,
  RefreshCw,
  AlertCircle,
  Sparkles,
  MessageSquare,
  History,
  Play,
  Eye,
} from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import {
  fetchAgentHistory,
  fetchAgentMessages,
  fetchSpecialistAgents,
  orchestrateGoal,
  previewAgentStrategy,
  type AgentHistoryItemDto,
  type AgentMessageDto,
  type SpecialistAgentDto,
  type StrategyDecisionDto,
} from "@/lib/jarvis/autonomy-api";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { JARVIS_APP_VERSION } from "@/lib/jarvis/version";
import { PageHeading, Panel, Badge } from "./shared";

const STRATEGY_LABELS: Record<string, string> = {
  direct: "Diretto",
  single_specialist: "Specialista singolo",
  multi_specialist: "Team multi-specialista",
  full_plan: "Piano completo",
};

const MESSAGE_TYPE_LABELS: Record<string, string> = {
  task_assignment: "Assegnazione",
  handoff: "Passaggio",
  error_report: "Errore",
  correction_request: "Correzione",
  verification_passed: "Verifica OK",
};

export function AgentsPage() {
  const { settings, backendStatus } = useJarvis();
  const [agents, setAgents] = useState<SpecialistAgentDto[]>([]);
  const [messages, setMessages] = useState<AgentMessageDto[]>([]);
  const [history, setHistory] = useState<AgentHistoryItemDto[]>([]);
  const [tab, setTab] = useState<"specialists" | "messages" | "history">("specialists");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [detail, setDetail] = useState<SpecialistAgentDto | null>(null);

  const [goal, setGoal] = useState("");
  const [strategyPreview, setStrategyPreview] = useState<StrategyDecisionDto | null>(null);
  const [orchestrating, setOrchestrating] = useState(false);

  const backendReady = settings.adapter === "http" && !settings.offline && backendStatus.connected;

  const load = useCallback(async () => {
    if (!backendReady) {
      setAgents([]);
      setMessages([]);
      setHistory([]);
      setError("");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const [agRes, msgRes, histRes] = await Promise.all([
        fetchSpecialistAgents(settings.endpoint),
        fetchAgentMessages(settings.endpoint, undefined, 60),
        fetchAgentHistory(settings.endpoint, undefined, 60),
      ]);
      setAgents(agRes.agents);
      setMessages(msgRes.messages);
      setHistory(histRes.history);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Impossibile caricare l'Agent Center.");
    } finally {
      setLoading(false);
    }
  }, [backendReady, settings.endpoint]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handlePreviewStrategy() {
    if (!goal.trim()) {
      toast.error("Inserisci un obiettivo da analizzare.");
      return;
    }
    setOrchestrating(true);
    try {
      const res = await previewAgentStrategy(settings.endpoint, goal.trim());
      setStrategyPreview(res.strategy);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Anteprima strategia non riuscita.");
    } finally {
      setOrchestrating(false);
    }
  }

  async function handleOrchestrate() {
    if (!goal.trim()) {
      toast.error("Inserisci un obiettivo per JARVIS.");
      return;
    }
    setOrchestrating(true);
    try {
      const res = await orchestrateGoal(settings.endpoint, {
        goal: goal.trim(),
        priority: "medium",
        auto_run: true,
      });
      setStrategyPreview(res.strategy);
      setGoal("");
      toast.success(
        `Orchestrazione avviata (${STRATEGY_LABELS[res.strategy.mode] ?? res.strategy.mode}) — stato: ${res.task.status}.`,
      );
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Orchestrazione non riuscita.");
    } finally {
      setOrchestrating(false);
    }
  }

  const activeCount = agents.filter((a) => a.active_tasks > 0).length;
  const totalCompleted = agents.reduce((acc, a) => acc + (a.completed_count ?? 0), 0);
  const totalFailed = agents.reduce((acc, a) => acc + (a.failed_count ?? 0), 0);

  return (
    <div className="page">
      <PageHeading
        eyebrow={`INTELLIGENZA MODULARE · v${JARVIS_APP_VERSION}`}
        title="Agent Center"
        description="Sette specialisti locali coordinati automaticamente da JARVIS con allowlist tool rigide, Model Router dinamico e collaborazione tracciata."
        action={
          <button
            className="button outlined"
            onClick={() => void load()}
            disabled={loading || !backendReady}
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna stato
          </button>
        }
      />

      {!backendReady && (
        <div className="panel content-card">
          <p className="muted">
            <AlertCircle size={14} className="mr-1 inline" /> Backend locale non connesso. Connetti
            il backend Python per visualizzare lo stato reale dei 7 specialisti e la collaborazione.
          </p>
        </div>
      )}

      {error && (
        <div className="panel content-card" role="alert">
          <p className="connection-result">{error}</p>
        </div>
      )}

      {backendReady && (
        <>
          <div className="system-stats">
            <article className="panel system-stat">
              <Network size={20} />
              <h3>Specialisti attivi</h3>
              <strong>
                {activeCount} / {agents.length}
              </strong>
              <p>Attivazione minima su richiesta</p>
            </article>
            <article className="panel system-stat">
              <ShieldCheck size={20} />
              <h3>Step completati</h3>
              <strong>{totalCompleted}</strong>
              <p>Registrati in operations.db</p>
            </article>
            <article className="panel system-stat">
              <AlertCircle size={20} />
              <h3>Step falliti</h3>
              <strong>{totalFailed}</strong>
              <p>Con feedback all&apos;orchestratore</p>
            </article>
            <article className="panel system-stat">
              <MessageSquare size={20} />
              <h3>Messaggi interni</h3>
              <strong>{messages.length}</strong>
              <p>Handoff e verifiche reali</p>
            </article>
          </div>

          <Panel title="Assegna un obiettivo a JARVIS">
            <div className="space-y-3 p-4">
              <p className="muted text-xs">
                Non serve scegliere manualmente gli agenti: JARVIS analizza la richiesta e seleziona
                il team minimo necessario, eseguendo in parallelo gli step di lettura indipendenti.
              </p>
              <div className="flex flex-col gap-2 md:flex-row">
                <input
                  className="flex-1 rounded-md border border-border bg-background px-3 py-2 text-sm"
                  value={goal}
                  onChange={(e) => setGoal(e.target.value)}
                  placeholder="Es. Controlla RAM e processi del PC, oppure verifica il progetto e riassumi"
                  disabled={orchestrating}
                />
                <button
                  className="button outlined"
                  disabled={orchestrating || !goal.trim()}
                  onClick={() => void handlePreviewStrategy()}
                >
                  <Eye size={14} /> Anteprima team
                </button>
                <button
                  className="button primary"
                  disabled={orchestrating || !goal.trim()}
                  onClick={() => void handleOrchestrate()}
                >
                  <Play size={14} /> Esegui autonomamente
                </button>
              </div>
              {strategyPreview && (
                <div className="rounded-md border border-border/70 bg-background/40 p-3 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <Sparkles size={13} />
                    <strong>
                      Strategia: {STRATEGY_LABELS[strategyPreview.mode] ?? strategyPreview.mode}
                    </strong>
                    <Badge tone="cyan">
                      Team: {strategyPreview.selected_agents.join(", ") || "direct"}
                    </Badge>
                    {strategyPreview.parallel_groups.length > 0 && (
                      <Badge>{strategyPreview.parallel_groups.length} gruppi paralleli</Badge>
                    )}
                  </div>
                  <p className="muted mt-1">{strategyPreview.reason}</p>
                </div>
              )}
            </div>
          </Panel>
        </>
      )}

      <div className="filters">
        <button
          className={`filter ${tab === "specialists" ? "selected" : ""}`}
          onClick={() => setTab("specialists")}
        >
          <Network size={13} className="mr-1 inline" /> Specialisti ({agents.length})
        </button>
        <button
          className={`filter ${tab === "messages" ? "selected" : ""}`}
          onClick={() => setTab("messages")}
        >
          <MessageSquare size={13} className="mr-1 inline" /> Collaborazione ({messages.length})
        </button>
        <button
          className={`filter ${tab === "history" ? "selected" : ""}`}
          onClick={() => setTab("history")}
        >
          <History size={13} className="mr-1 inline" /> Cronologia ({history.length})
        </button>
      </div>

      {tab === "specialists" && (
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
                {a.current_model && <Badge tone="cyan">Modello: {a.current_model}</Badge>}
                {a.handles_external_data && <Badge tone="amber">Dati esterni (taint)</Badge>}
              </div>
              {a.current_task && <p className="muted mt-2 text-xs">In corso: {a.current_task}</p>}
              {!a.current_task && a.last_result && (
                <p className="muted mt-2 text-xs">Ultimo esito: {a.last_result.slice(0, 90)}</p>
              )}
              <div className="card-bottom">
                <span>
                  {a.allowed_tools.length} tool · {a.completed_count ?? 0} OK /{" "}
                  {a.failed_count ?? 0} err
                </span>
                <button className="button outlined" onClick={() => setDetail(a)}>
                  Dettagli <ArrowUpRight size={13} />
                </button>
              </div>
            </article>
          ))}
        </div>
      )}

      {tab === "messages" && (
        <Panel title="Scambi strutturati tra specialisti">
          <div className="space-y-2 p-4">
            {messages.length === 0 && (
              <div className="empty-state">
                Nessun messaggio di collaborazione registrato finora.
              </div>
            )}
            {messages.map((m) => (
              <div
                key={m.id}
                className="rounded-md border border-border/60 bg-background/40 p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <strong>
                    {m.from_agent} → {m.to_agent}
                  </strong>
                  <span className="flex items-center gap-1">
                    {m.tainted && <Badge tone="amber">tainted</Badge>}
                    <Badge
                      tone={
                        m.message_type === "error_report" || m.message_type === "correction_request"
                          ? "amber"
                          : "cyan"
                      }
                    >
                      {MESSAGE_TYPE_LABELS[m.message_type] ?? m.message_type}
                    </Badge>
                  </span>
                </div>
                <p className="muted mt-1">{m.summary}</p>
              </div>
            ))}
          </div>
        </Panel>
      )}

      {tab === "history" && (
        <Panel title="Cronologia step eseguiti">
          <div className="space-y-2 p-4">
            {history.length === 0 && (
              <div className="empty-state">Nessuno step registrato in operations.db.</div>
            )}
            {history.map((h) => (
              <div
                key={h.id}
                className="rounded-md border border-border/60 bg-background/40 p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <strong>
                    [{h.agent_id}] {h.description}
                  </strong>
                  <span className="flex items-center gap-1">
                    {h.model_used && <Badge>{h.model_used}</Badge>}
                    <Badge
                      tone={
                        h.status === "completed"
                          ? "success"
                          : h.status === "failed"
                            ? "danger"
                            : "default"
                      }
                    >
                      {h.status}
                    </Badge>
                  </span>
                </div>
                {(h.output_summary || h.error) && (
                  <p className="muted mt-1">{h.output_summary || h.error}</p>
                )}
              </div>
            ))}
          </div>
        </Panel>
      )}

      <Dialog open={!!detail} onOpenChange={() => setDetail(null)}>
        <DialogContent className="max-h-[85vh] overflow-y-auto">
          <DialogTitle>{detail?.name}</DialogTitle>
          <DialogDescription>
            {detail?.role} · Limite massimo backend: {detail?.max_risk_ceiling.toUpperCase()} ·
            Timeout: {detail?.timeout_seconds ?? 30}s
          </DialogDescription>
          <p className="muted text-xs">{detail?.description}</p>
          {detail?.system_prompt && (
            <>
              <h3>Prompt operativo di sistema</h3>
              <p className="rounded-md border border-border/60 bg-background/40 p-2 text-xs">
                {detail.system_prompt}
              </p>
            </>
          )}
          {detail?.objectives && detail.objectives.length > 0 && (
            <>
              <h3>Obiettivi</h3>
              <ul className="list-disc space-y-1 pl-4 text-xs">
                {detail.objectives.map((obj) => (
                  <li key={obj}>{obj}</li>
                ))}
              </ul>
            </>
          )}
          {detail?.collaboration_rules && detail.collaboration_rules.length > 0 && (
            <>
              <h3>Regole di collaborazione</h3>
              <ul className="list-disc space-y-1 pl-4 text-xs">
                {detail.collaboration_rules.map((rule) => (
                  <li key={rule}>{rule}</li>
                ))}
              </ul>
            </>
          )}
          <h3>Tool autorizzati (allowlist rigida)</h3>
          <div className="agent-permissions">
            {detail?.allowed_tools.map((tool) => (
              <Badge key={tool}>
                <ShieldCheck size={11} className="mr-1" />
                {tool}
              </Badge>
            ))}
          </div>
          {detail?.recent_history && detail.recent_history.length > 0 && (
            <>
              <h3>Attività recenti</h3>
              <div className="space-y-1">
                {detail.recent_history.map((item, idx) => (
                  <div
                    key={`${item.task_id}-${idx}`}
                    className="rounded-md border border-border/50 bg-background/40 p-2 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span>{item.description}</span>
                      <Badge tone={item.status === "completed" ? "success" : "default"}>
                        {item.status}
                      </Badge>
                    </div>
                  </div>
                ))}
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
