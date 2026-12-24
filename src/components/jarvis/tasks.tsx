import { useState } from "react";
import { useSearch, useNavigate } from "@tanstack/react-router";
import { ListTodo, Eye, X } from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import { cancelTask, type Task } from "@/lib/jarvis/contracts";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { PageHeading, DemoNotice, Badge } from "./shared";
export function TasksPage() {
  const { tasks, setTasks } = useJarvis();
  const search = useSearch({ from: "/attivita" });
  const navigate = useNavigate({ from: "/attivita" });
  const filter = search.status ?? "Tutte";
  const [detail, setDetail] = useState<Task | null>(null);
  const [cancel, setCancel] = useState<Task | null>(null);
  const filtered = tasks.filter((t) => filter === "Tutte" || t.status === filter);
  return (
    <div className="page">
      <PageHeading
        eyebrow="DALL’INTENZIONE ALL’ORGANIZZAZIONE"
        title="Attività"
        description="Priorità, avanzamento e risultati. Ogni passo, visibile."
      />
      <DemoNotice />
      <div className="filters">
        {["Tutte", "In corso", "In attesa", "Completata", "Fallita", "Annullata"].map((s) => (
          <button
            key={s}
            className={`filter ${filter === s ? "selected" : ""}`}
            onClick={() => navigate({ to: ".", search: { status: s } })}
          >
            {s === "Tutte" ? "Tutte le attività" : s}
          </button>
        ))}
      </div>
      <div className="task-list">
        {filtered.map((t) => (
          <article key={t.id} className="panel task-card">
            <span className="agent-avatar">
              <ListTodo size={17} />
            </span>
            <div>
              <h3>{t.title}</h3>
              <p>{t.agent} · Scenario dimostrativo</p>
            </div>
            <span>
              <Badge
                tone={
                  t.status === "Completata"
                    ? "success"
                    : t.status === "Fallita"
                      ? "danger"
                      : t.status === "In corso"
                        ? "cyan"
                        : "amber"
                }
              >
                {t.status}
              </Badge>
              <Badge>Priorità {t.priority.toLowerCase()}</Badge>
            </span>
            <button
              className="icon-button"
              aria-label={`Dettagli ${t.title}`}
              onClick={() => setDetail(t)}
            >
              <Eye size={17} />
            </button>
            {["In corso", "In attesa"].includes(t.status) && (
              <button
                className="icon-button"
                aria-label={`Annulla ${t.title}`}
                onClick={() => setCancel(t)}
              >
                <X size={17} />
              </button>
            )}
          </article>
        ))}
      </div>
      {!filtered.length && <div className="empty-state">Nessuna attività in questa categoria.</div>}
      <Dialog open={!!detail} onOpenChange={() => setDetail(null)}>
        <DialogContent>
          <DialogTitle>{detail?.title}</DialogTitle>
          <DialogDescription>Dettagli dell’attività dimostrativa</DialogDescription>
          <p className="muted">{detail?.detail}</p>
          <p className="muted">
            Agente: {detail?.agent}
            <br />
            Priorità: {detail?.priority}
            <br />
            Stato: {detail?.status}
          </p>
          <h3>Cronologia</h3>
          <p className="muted">
            Scenario di esempio caricato nella sessione. Nessuna esecuzione autonoma effettuata.
          </p>
        </DialogContent>
      </Dialog>
      <Dialog open={!!cancel} onOpenChange={() => setCancel(null)}>
        <DialogContent>
          <DialogTitle>Annullare l’attività demo?</DialogTitle>
          <DialogDescription>
            La modifica riguarda soltanto lo scenario dimostrativo. Nessun processo reale verrà
            interrotto.
          </DialogDescription>
          <div className="dialog-actions">
            <button className="button" onClick={() => setCancel(null)}>
              Mantieni attività
            </button>
            <button
              className="button primary"
              onClick={() => {
                setTasks((prev) => prev.map((t) => (t.id === cancel?.id ? cancelTask(t) : t)));
                setCancel(null);
                toast.success("Attività demo annullata.");
              }}
            >
              Conferma annullamento
            </button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
