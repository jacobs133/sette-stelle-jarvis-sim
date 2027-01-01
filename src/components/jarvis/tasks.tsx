import { useCallback, useEffect, useState } from "react";
import { ListTodo, Eye, Play, Pause, X, Plus, RefreshCw, AlertCircle } from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import {
  cancelPersistentTask,
  computeTaskProgress,
  createPersistentTask,
  fetchPersistentTasks,
  fetchTaskDetail,
  instructPersistentTask,
  pausePersistentTask,
  resumePersistentTask,
  runPersistentTask,
  type AgentMessageDto,
  type PersistentTaskDto,
} from "@/lib/jarvis/autonomy-api";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { JARVIS_APP_VERSION } from "@/lib/jarvis/version";
import { PageHeading, Badge } from "./shared";

const STATUS_LABELS: Record<string, string> = {
  all: "Tutte",
  pending: "In attesa",
  running: "In corso",
  waiting_approval: "Conferma richiesta",
  needs_review: "Da verificare",
  paused: "In pausa",
  completed: "Completate",
  failed: "Fallite",
  cancelled: "Annullate",
};

function toneForStatus(status: string): "success" | "danger" | "cyan" | "amber" | "default" {
  if (status === "completed") return "success";
  if (status === "failed" || status === "cancelled") return "danger";
  if (status === "running") return "cyan";
  if (status === "waiting_approval" || status === "paused" || status === "needs_review")
    return "amber";
  return "default";
}

export function TasksPage() {
  const { settings, backendStatus } = useJarvis();
  const [tasks, setTasks] = useState<PersistentTaskDto[]>([]);
  const [filter, setFilter] = useState<string>("all");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [detail, setDetail] = useState<PersistentTaskDto | null>(null);
  const [detailMessages, setDetailMessages] = useState<AgentMessageDto[]>([]);
  const [createOpen, setCreateOpen] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newGoal, setNewGoal] = useState("");
  const [newPriority, setNewPriority] = useState<"low" | "medium" | "high">("medium");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [liveInstruction, setLiveInstruction] = useState("");

  const backendReady = settings.adapter === "http" && !settings.offline && backendStatus.connected;

  const load = useCallback(async () => {
    if (!backendReady) {
      setTasks([]);
      setError("");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const res = await fetchPersistentTasks(settings.endpoint, filter);
      setTasks(res.tasks);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Errore nel caricamento dei task.");
    } finally {
      setLoading(false);
    }
  }, [backendReady, filter, settings.endpoint]);

  useEffect(() => {
    void load();
  }, [load]);

  async function openDetail(task: PersistentTaskDto) {
    setDetail(task);
    setDetailMessages([]);
    try {
      const res = await fetchTaskDetail(settings.endpoint, task.id);
      setDetail({ ...res.task, steps: res.steps });
      setDetailMessages(res.messages ?? []);
    } catch {
      /* mantiene riepilogo già caricato */
    }
  }

  async function handleCreate() {
    if (!newTitle.trim() || !newGoal.trim()) {
      toast.error("Inserisci titolo e obiettivo del task.");
      return;
    }
    setBusyId("create");
    try {
      await createPersistentTask(settings.endpoint, {
        title: newTitle.trim(),
        goal: newGoal.trim(),
        priority: newPriority,
        auto_run: false,
      });
      setNewTitle("");
      setNewGoal("");
      setCreateOpen(false);
      toast.success("Task persistente creato.");
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Creazione task non riuscita.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleAction(taskId: string, action: "run" | "resume" | "pause" | "cancel") {
    setBusyId(taskId);
    try {
      if (action === "run") {
        await runPersistentTask(settings.endpoint, taskId);
        toast.success("Task eseguito.");
      } else if (action === "resume") {
        await resumePersistentTask(settings.endpoint, taskId);
        toast.success("Task ripreso.");
      } else if (action === "pause") {
        await pausePersistentTask(settings.endpoint, taskId);
        toast.success("Task messo in pausa.");
      } else {
        await cancelPersistentTask(settings.endpoint, taskId);
        toast.success("Task annullato.");
      }
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Operazione sul task non riuscita.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleInstruct(taskId: string) {
    const clean = liveInstruction.trim();
    if (!clean) return;
    setBusyId(`instruct:${taskId}`);
    try {
      await instructPersistentTask(settings.endpoint, taskId, { instruction: clean });
      setLiveInstruction("");
      toast.success("Istruzione inviata al task.");
      const res = await fetchTaskDetail(settings.endpoint, taskId);
      setDetail({ ...res.task, steps: res.steps });
      setDetailMessages(res.messages ?? []);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Invio istruzione non riuscito.");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="page">
      <PageHeading
        eyebrow={`ORCHESTRAZIONE PERSISTENTE · v${JARVIS_APP_VERSION}`}
        title="Attività"
        description="Task reali salvati in operations.db con avanzamento percentuale, modelli utilizzati, verifiche e collaborazione tra specialisti."
      />
      <div className="filters">
        {Object.entries(STATUS_LABELS).map(([key, label]) => (
          <button
            key={key}
            className={`filter ${filter === key ? "selected" : ""}`}
            onClick={() => setFilter(key)}
          >
            {label}
          </button>
        ))}
        <button
          className="button primary"
          disabled={!backendReady}
          onClick={() => setCreateOpen(true)}
        >
          <Plus size={14} /> Nuovo task
        </button>
        <button
          className="button outlined"
          disabled={!backendReady || loading}
          onClick={() => void load()}
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna
        </button>
      </div>
      {!backendReady && (
        <div className="panel content-card">
          <p className="muted">
            <AlertCircle size={14} className="mr-1 inline" /> Backend locale non connesso. Collega
            il backend per creare ed eseguire task persistenti reali.
          </p>
        </div>
      )}
      {error && (
        <div className="panel content-card" role="alert">
          <p className="connection-result">{error}</p>
        </div>
      )}
      <div className="task-list">
        {tasks.map((t) => {
          const pct = computeTaskProgress(t);
          return (
            <article key={t.id} className="panel task-card">
              <span className="agent-avatar">
                <ListTodo size={17} />
              </span>
              <div>
                <h3>{t.title}</h3>
                <p>
                  {t.goal.slice(0, 120)} · {t.steps?.length ?? 0} step · {pct}%
                  {t.tainted ? " · dati esterni" : ""}
                </p>
              </div>
              <span>
                <Badge tone={toneForStatus(t.status)}>{STATUS_LABELS[t.status] ?? t.status}</Badge>
                <Badge>Priorità {t.priority}</Badge>
              </span>
              <button
                className="icon-button"
                aria-label={`Dettagli ${t.title}`}
                onClick={() => void openDetail(t)}
              >
                <Eye size={17} />
              </button>
              {t.status === "pending" && (
                <button
                  className="icon-button"
                  aria-label={`Avvia ${t.title}`}
                  disabled={busyId === t.id}
                  onClick={() => void handleAction(t.id, "run")}
                >
                  <Play size={16} />
                </button>
              )}
              {["paused", "waiting_approval"].includes(t.status) && (
                <button
                  className="button outlined"
                  disabled={busyId === t.id}
                  onClick={() => void handleAction(t.id, "resume")}
                >
                  <Play size={13} /> Riprendi
                </button>
              )}
              {t.status === "running" && (
                <button
                  className="icon-button"
                  aria-label={`Metti in pausa ${t.title}`}
                  disabled={busyId === t.id}
                  onClick={() => void handleAction(t.id, "pause")}
                >
                  <Pause size={16} />
                </button>
              )}
              {["pending", "running", "waiting_approval", "paused", "needs_review"].includes(
                t.status,
              ) && (
                <button
                  className="icon-button"
                  aria-label={`Annulla ${t.title}`}
                  disabled={busyId === t.id}
                  onClick={() => void handleAction(t.id, "cancel")}
                >
                  <X size={17} />
                </button>
              )}
            </article>
          );
        })}
      </div>
      {backendReady && !tasks.length && !loading && (
        <div className="empty-state">Nessun task reale registrato in questa categoria.</div>
      )}

      <Dialog open={!!detail} onOpenChange={() => setDetail(null)}>
        <DialogContent className="max-h-[85vh] overflow-y-auto">
          <DialogTitle>{detail?.title}</DialogTitle>
          <DialogDescription>
            Stato: {detail ? (STATUS_LABELS[detail.status] ?? detail.status) : ""} · Priorità{" "}
            {detail?.priority} · Avanzamento: {detail ? computeTaskProgress(detail) : 0}%
          </DialogDescription>
          <p className="muted">{detail?.goal}</p>
          {detail?.status === "needs_review" && (
            <p className="rounded-md border border-amber-500/40 bg-amber-500/10 p-2 text-xs text-amber-300">
              Task interrotto durante un&apos;operazione non idempotente: non viene ripetuto
              automaticamente. Verifica lo stato reale prima di procedere.
            </p>
          )}
          {detail?.error && <p className="connection-result">{detail.error}</p>}
          <h3>Step</h3>
          <div className="space-y-2">
            {(detail?.steps ?? []).map((s) => (
              <div
                key={s.id}
                className="rounded-md border border-border/60 bg-background/40 p-2 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <strong>
                    {s.seq}. [{s.agent_id}] {s.description}
                  </strong>
                  <span className="flex flex-wrap items-center gap-1">
                    {s.model_used && <Badge>{s.model_used}</Badge>}
                    {s.verification_status && (
                      <Badge tone={s.verification_status === "verified" ? "success" : "default"}>
                        {s.verification_status}
                      </Badge>
                    )}
                    {s.tainted && <Badge tone="amber">tainted</Badge>}
                    <Badge tone={toneForStatus(s.status)}>
                      {STATUS_LABELS[s.status] ?? s.status}
                    </Badge>
                  </span>
                </div>
                {s.depends_on && s.depends_on.length > 0 && (
                  <p className="muted mt-1">Dipendenze: {s.depends_on.length} step</p>
                )}
                {s.stage && <p className="muted mt-1">Fase: {s.stage}</p>}
                {s.output_summary && <p className="muted mt-1">{s.output_summary}</p>}
                {s.evidence && s.evidence !== s.output_summary && (
                  <p className="muted mt-1">Evidenza: {s.evidence}</p>
                )}
                {s.error && <p className="connection-result mt-1">{s.error}</p>}
                {s.approval_id && (
                  <p className="mt-1 text-amber-400">
                    In attesa di conferma UI in Sistema → Governance (ID:{" "}
                    {s.approval_id.slice(0, 8)}…).
                  </p>
                )}
              </div>
            ))}
          </div>
          {detail &&
            ["pending", "running", "paused", "waiting_approval", "needs_review"].includes(
              detail.status,
            ) && (
              <div className="mt-3 space-y-2 rounded-md border border-border/60 bg-background/30 p-3 text-xs">
                <label className="block font-medium">
                  Invia istruzione al task in corso
                  <div className="mt-1.5 flex gap-2">
                    <input
                      className="flex-1 rounded-md border border-border bg-background px-2.5 py-1.5 text-xs"
                      value={liveInstruction}
                      onChange={(e) => setLiveInstruction(e.target.value)}
                      placeholder="Es. Dai priorità ai file più recenti..."
                    />
                    <button
                      type="button"
                      className="button outlined"
                      disabled={!liveInstruction.trim() || busyId === `instruct:${detail.id}`}
                      onClick={() => void handleInstruct(detail.id)}
                    >
                      Invia
                    </button>
                  </div>
                </label>
              </div>
            )}
          {detailMessages.length > 0 && (
            <>
              <h3>Scambi tra agenti</h3>
              <div className="space-y-2">
                {detailMessages.map((m) => (
                  <div
                    key={m.id}
                    className="rounded-md border border-border/50 bg-background/40 p-2 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <strong>
                        {m.from_agent} → {m.to_agent}
                      </strong>
                      <Badge tone="cyan">{m.message_type}</Badge>
                    </div>
                    <p className="muted mt-1">{m.summary}</p>
                  </div>
                ))}
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogTitle>Nuovo task persistente</DialogTitle>
          <DialogDescription>
            Verrà creato in operations.db e pianificato automaticamente con i 7 agenti locali.
          </DialogDescription>
          <div className="space-y-3">
            <label className="block text-xs">
              Titolo
              <input
                className="mt-1 w-full rounded-md border border-border bg-background px-3 py-2 text-sm"
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder="Es. Controllo stato sistema"
              />
            </label>
            <label className="block text-xs">
              Obiettivo
              <textarea
                className="mt-1 w-full rounded-md border border-border bg-background px-3 py-2 text-sm"
                rows={3}
                value={newGoal}
                onChange={(e) => setNewGoal(e.target.value)}
                placeholder="Descrivi cosa verificare o organizzare..."
              />
            </label>
            <label className="block text-xs">
              Priorità
              <select
                className="mt-1 w-full rounded-md border border-border bg-background px-3 py-2 text-sm"
                value={newPriority}
                onChange={(e) => setNewPriority(e.target.value as "low" | "medium" | "high")}
              >
                <option value="low">Bassa</option>
                <option value="medium">Media</option>
                <option value="high">Alta</option>
              </select>
            </label>
            <div className="dialog-actions">
              <button className="button" onClick={() => setCreateOpen(false)}>
                Annulla
              </button>
              <button
                className="button primary"
                disabled={busyId === "create"}
                onClick={() => void handleCreate()}
              >
                Crea task
              </button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
