import { Link } from "@tanstack/react-router";
import {
  ArrowRight,
  ArrowUpRight,
  Cpu,
  CircuitBoard,
  MemoryStick,
  Activity,
  MessageSquare,
  BrainCircuit,
  Network,
  ListTodo,
  PlugZap,
  Shield,
  WifiOff,
  CheckCheck,
  Clock3,
  Terminal,
  CircleHelp,
} from "lucide-react";
import { useJarvis } from "@/lib/jarvis/store";
import { agents } from "@/lib/jarvis/demo";
import { PageHeading, Panel, Badge } from "./shared";
import { JarvisCore } from "./core";
export function Dashboard() {
  const { core, memories, tasks, backendStatus } = useJarvis();
  return (
    <div className="page dashboard-page">
      <PageHeading
        eyebrow="IL TUO CENTRO DI COMANDO"
        title="Bentornato, Jacobs."
        description="Tutto sotto controllo. Il tuo universo JARVIS, in un unico posto."
      />
      <div className="dashboard-grid">
        <div className="dashboard-main">
          <section className="core-panel panel">
            <div className="core-panel-top">
              <span className="eyebrow">
                <span className="status-dot" /> JARVIS CORE
              </span>
              <Badge>INATTIVO</Badge>
            </div>
            <div className="core-stage">
              <div className="core-side-label">
                SISTEMA DI INTELLIGENZA PERSONALE<span>ARCHITETTURA MODULARE</span>
              </div>
              <JarvisCore state={core} />
              <div className="core-side-label right-label">
                AMBIENTE PRIVATO<span>CONTROLLO COMPLETO</span>
              </div>
            </div>
            <div className="core-description">
              <h2>Pronto per il prossimo passo.</h2>
              <p>
                Il centro di comando è online. Connetti un backend locale
                <br className="desktop-break" /> per dare vita all’intelligenza di JARVIS.
              </p>
              <Link className="button primary" to="/conversazione">
                <MessageSquare size={15} /> Apri conversazione <ArrowRight size={15} />
              </Link>
            </div>
            <div className="core-panel-footer">
              <span>
                <span className="status-dot" /> INTERFACCIA OPERATIVA
              </span>
              <span>
                <Shield size={12} /> LOCAL-FIRST BY DESIGN
              </span>
            </div>
          </section>
          <div className="resource-grid">
            {[
              { icon: Cpu, label: "CPU", desc: "Utilizzo processore" },
              { icon: CircuitBoard, label: "GPU", desc: "Utilizzo grafica" },
              { icon: MemoryStick, label: "RAM", desc: "Memoria di sistema" },
            ].map(({ icon: Icon, label, desc }) => (
              <div className="resource-card panel" key={label}>
                <div>
                  <Icon size={17} />
                  <span>{label}</span>
                  <CircleHelp size={13} />
                </div>
                <strong>
                  —<small>Non disponibile</small>
                </strong>
                <div className="resource-track" />
                <p>
                  {desc} <span>In attesa del backend</span>
                </p>
              </div>
            ))}
          </div>
          <Panel
            title="Attività recenti"
            extra={
              <Link className="text-link" to="/attivita">
                Tutte le attività <ArrowUpRight size={13} />
              </Link>
            }
          >
            <div className="activity-header">
              <span>ATTIVITÀ</span>
              <span>STATO</span>
            </div>
            {tasks.slice(0, 3).map((task, i) => (
              <Link to="/attivita" className="activity-row" key={task.id}>
                <span className={`activity-icon icon-${i}`}>
                  {i === 0 ? (
                    <Terminal size={17} />
                  ) : i === 1 ? (
                    <BrainCircuit size={17} />
                  ) : (
                    <CheckCheck size={17} />
                  )}
                </span>
                <div>
                  <strong>{task.title}</strong>
                  <small>
                    {task.agent} <span>· Esempio dimostrativo</span>
                  </small>
                </div>
                <Badge
                  tone={
                    task.status === "Completata"
                      ? "success"
                      : task.status === "In corso"
                        ? "cyan"
                        : "amber"
                  }
                >
                  {task.status}
                </Badge>
              </Link>
            ))}
          </Panel>
        </div>
        <div className="dashboard-context">
          <Panel title="Stato del sistema" extra={<Activity size={16} />}>
            <div className="connection-status">
              <div className="connection-icon">
                <PlugZap size={23} />
              </div>
              <div>
                <strong>
                  {backendStatus.status === "model_ready"
                    ? "Backend e modello pronti"
                    : backendStatus.status === "model_missing"
                      ? "Modello non installato"
                      : backendStatus.status === "ollama_unreachable"
                        ? "Ollama non raggiungibile"
                        : backendStatus.connected
                          ? "Backend operativo"
                          : "Backend non connesso"}
                </strong>
                <p>{backendStatus.message}</p>
              </div>
              <span
                className={`status-dot ${backendStatus.status === "model_ready" ? "" : "amber"}`}
              />
            </div>
            <div className="system-row">
              <span>Modello AI</span>
              <span>
                {backendStatus.status === "model_ready"
                  ? (backendStatus.model ?? "Pronto")
                  : backendStatus.status === "model_missing"
                    ? "Non installato"
                    : "Non disponibile"}
              </span>
            </div>
            <div className="system-row">
              <span>Agenti specializzati</span>
              <span>
                {backendStatus.connected ? "7" : "0"} <small>pronti (backend)</small>
              </span>
            </div>
            <div className="system-row">
              <span>Internet</span>
              <span>
                <WifiOff size={13} /> Disabilitato per default
              </span>
            </div>
            <Link className="button outlined full-width" to="/impostazioni">
              Configura connessione <ArrowRight size={14} />
            </Link>
          </Panel>
          <Panel title="La tua memoria" extra={<BrainCircuit size={17} />}>
            <div className="memory-total">
              <strong>{memories.length.toString().padStart(2, "0")}</strong>
              <span>
                memorie dimostrative<small>Il contesto prende forma.</small>
              </span>
            </div>
            <div className="memory-categories">
              {["Working", "Episodic", "Semantic", "Procedural"].map((cat, i) => (
                <div key={cat}>
                  <span>
                    <i className={`category-dot category-${i}`} />
                    {cat}
                  </span>
                  <strong>
                    {memories
                      .filter((m) => m.category === cat)
                      .length.toString()
                      .padStart(2, "0")}
                  </strong>
                </div>
              ))}
            </div>
            <Link className="text-link memory-link" to="/memoria">
              Esplora la memoria <ArrowRight size={14} />
            </Link>
          </Panel>
          <Panel title="Agenti configurati" extra={<Network size={17} />}>
            <div className="agent-preview">
              {agents.slice(0, 3).map((a, i) => (
                <Link to="/agenti" key={a.name}>
                  <span className="agent-avatar">
                    {i === 0 ? (
                      <Network size={15} />
                    ) : i === 1 ? (
                      <Activity size={15} />
                    ) : (
                      <Terminal size={15} />
                    )}
                  </span>
                  <div>
                    <strong>{a.name}</strong>
                    <small>Configurato, non operativo</small>
                  </div>
                  <span className="status-dot muted-dot" />
                </Link>
              ))}
            </div>
            <Link className="text-link memory-link" to="/agenti">
              Visualizza tutti gli agenti{" "}
              <span>
                08 <ArrowRight size={14} />
              </span>
            </Link>
          </Panel>
          <div className="privacy-panel">
            <Shield size={22} />
            <h3>L’intelligenza è personale.</h3>
            <p>
              I tuoi dati rimangono tuoi.
              <br />
              Nessun cloud. Nessun compromesso.
            </p>
            <span>
              PROGETTATO PER LA TUA PRIVACY <ArrowUpRight size={12} />
            </span>
          </div>
        </div>
      </div>
      <div className="quick-heading">
        <span>ACCESSO RAPIDO</span>
        <span>IL PROSSIMO PASSO È TUO</span>
      </div>
      <div className="quick-grid">
        {[
          {
            to: "/conversazione",
            icon: MessageSquare,
            title: "Inizia una conversazione",
            desc: "Uno spazio per pensare, insieme.",
          },
          {
            to: "/memoria",
            icon: BrainCircuit,
            title: "Esplora la memoria",
            desc: "Conoscenze, esperienze, contesto.",
          },
          {
            to: "/attivita",
            icon: ListTodo,
            title: "Gestisci le attività",
            desc: "Dall’intenzione all’organizzazione.",
          },
        ].map(({ to, icon: Icon, title, desc }) => (
          <Link to={to} className="quick-card panel" key={to}>
            <Icon size={21} />
            <div>
              <strong>{title}</strong>
              <p>{desc}</p>
            </div>
            <ArrowUpRight size={17} />
          </Link>
        ))}
      </div>
      <div className="dashboard-note">
        <Clock3 size={12} /> Dati dimostrativi chiaramente identificati. Telemetria hardware
        disponibile solo con un backend reale.
      </div>
    </div>
  );
}
