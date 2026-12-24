import { Cpu, CircuitBoard, MemoryStick, HardDrive, Network, PlugZap } from "lucide-react";
import { PageHeading, Panel, Badge } from "./shared";
import { Link } from "@tanstack/react-router";
export function SystemPage() {
  return (
    <div className="page">
      <PageHeading
        eyebrow="LA TUA WORKSTATION"
        title="Sistema"
        description="Monitoraggio locale. Solo dati reali, nessuna statistica inventata."
      />
      <div className="demo-notice">
        <PlugZap size={16} /> Backend non collegato. Telemetria e processi non disponibili.
      </div>
      <div className="system-stats">
        {[
          { name: "CPU", icon: Cpu },
          { name: "GPU", icon: CircuitBoard },
          { name: "VRAM", icon: CircuitBoard },
          { name: "RAM", icon: MemoryStick },
          { name: "Archiviazione", icon: HardDrive },
          { name: "Rete", icon: Network },
        ].map(({ name, icon: Icon }) => (
          <article className="panel system-stat" key={name}>
            <Icon size={22} />
            <h3>{name}</h3>
            <strong>—</strong>
            <p>
              {name === "Rete"
                ? "Accesso Internet non autorizzato"
                : "Non disponibile · in attesa del backend"}
            </p>
          </article>
        ))}
      </div>
      <div className="content-grid">
        <Panel title="Servizi locali">
          <div className="system-row">
            <span>Backend Python / FastAPI</span>
            <Badge tone="amber">Non collegato</Badge>
          </div>
          <div className="system-row">
            <span>Modello linguistico</span>
            <Badge>Non disponibile</Badge>
          </div>
          <div className="system-row">
            <span>Ollama / llama.cpp</span>
            <Badge>Da integrare</Badge>
          </div>
          <Link className="button outlined m-5" to="/impostazioni">
            Configura i servizi locali
          </Link>
        </Panel>
        <Panel title="Processi attivi">
          <div className="empty-state">
            Nessun dato sui processi disponibile.
            <br />
            <span className="muted">Il frontend non accede al sistema operativo.</span>
          </div>
        </Panel>
      </div>
    </div>
  );
}
