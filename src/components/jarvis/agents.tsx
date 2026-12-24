import { useState } from "react";
import { Network, ShieldCheck, ArrowUpRight } from "lucide-react";
import { agents } from "@/lib/jarvis/demo";
import type { Agent } from "@/lib/jarvis/contracts";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { PageHeading, DemoNotice, Badge } from "./shared";
export function AgentsPage() {
  const [detail, setDetail] = useState<Agent | null>(null);
  return (
    <div className="page">
      <PageHeading
        eyebrow="INTELLIGENZA MODULARE"
        title="Agenti"
        description="Otto specializzazioni. Un’unica visione, sotto il tuo controllo."
      />
      <DemoNotice />
      <div className="content-grid">
        {agents.map((a) => (
          <article className="panel content-card" key={a.name}>
            <div className="card-top">
              <span className="agent-avatar">
                <Network size={20} />
              </span>
              <Badge>CONFIGURATO · NON OPERATIVO</Badge>
            </div>
            <h3>{a.name}</h3>
            <p className="agent-description">{a.description}</p>
            <div className="agent-permissions">
              {a.permissions.map((p) => (
                <Badge key={p}>
                  <ShieldCheck size={11} className="mr-1" />
                  {p}
                </Badge>
              ))}
            </div>
            <div className="card-bottom">
              <span>Nessuna attività reale in corso</span>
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
            Configurazione progettuale, non un agente AI implementato.
          </DialogDescription>
          <p className="muted">{detail?.description}</p>
          <h3>Permessi previsti</h3>
          <div className="agent-permissions">
            {detail?.permissions.map((p) => (
              <Badge key={p}>{p}</Badge>
            ))}
          </div>
          <h3>Cronologia delle esecuzioni</h3>
          <p className="muted">
            Nessuna esecuzione. L’orchestrazione e l’autorizzazione dei permessi saranno
            implementate nel backend Python.
          </p>
        </DialogContent>
      </Dialog>
    </div>
  );
}
