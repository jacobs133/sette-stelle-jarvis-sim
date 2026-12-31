import { useCallback, useEffect, useState } from "react";
import { Cpu, CircuitBoard, MemoryStick, HardDrive, Network, PlugZap } from "lucide-react";
import { Link } from "@tanstack/react-router";
import { useJarvis } from "@/lib/jarvis/store";
import { fetchResourcesStatus, type ResourcesStatusDto } from "@/lib/jarvis/permissions-api";
import { GovernancePanel } from "./governance-panel";
import { AutonomyPanel } from "./autonomy-panel";
import { ComputerActivityPanel } from "./computer-activity-panel";
import { DiagnosticsPanel } from "./diagnostics-panel";
import { PageHeading, Panel, Badge } from "./shared";

function fmtGb(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${value.toFixed(1)} GB` : "—";
}

function fmtPct(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${Math.round(value)}%` : "—";
}

export function SystemPage() {
  const { backendStatus, settings, backendSessionReady } = useJarvis();
  const [resourcesStatus, setResourcesStatus] = useState<ResourcesStatusDto | null>(null);

  const canQuery = settings.adapter === "http" && !settings.offline && backendSessionReady;

  const loadResources = useCallback(async () => {
    if (!canQuery) {
      setResourcesStatus(null);
      return;
    }
    try {
      const snap = await fetchResourcesStatus(settings.endpoint);
      setResourcesStatus(snap);
    } catch {
      // Mantiene null se backend non raggiungibile o non pronto.
    }
  }, [canQuery, settings.endpoint]);

  useEffect(() => {
    void loadResources();
  }, [loadResources]);

  const hw = resourcesStatus?.hardware;
  const backendLabel = backendStatus.connected ? "Operativo" : "Non collegato";
  const ollamaLabel =
    backendStatus.status === "model_ready" || backendStatus.status === "model_missing"
      ? "Raggiungibile"
      : backendStatus.status === "ollama_unreachable"
        ? "Non raggiungibile"
        : "Non verificato";
  const modelLabel =
    backendStatus.status === "model_ready"
      ? (backendStatus.model ?? "Pronto")
      : backendStatus.status === "model_missing"
        ? `Assente (${backendStatus.model ?? "configurato"})`
        : "Non disponibile";

  const cards = [
    {
      name: "CPU",
      icon: Cpu,
      value: fmtPct(hw?.cpu_percent),
      detail:
        hw?.cpu_percent !== null && hw?.cpu_percent !== undefined
          ? `Fonte: ${hw.detection_source}`
          : "Non disponibile",
    },
    {
      name: "GPU",
      icon: CircuitBoard,
      value: fmtPct(hw?.gpu_percent),
      detail: hw?.gpu_name ?? "GPU NVIDIA non rilevata",
    },
    {
      name: "VRAM",
      icon: CircuitBoard,
      value:
        hw?.vram_used_gb !== null &&
        hw?.vram_used_gb !== undefined &&
        hw?.vram_total_gb !== null &&
        hw?.vram_total_gb !== undefined
          ? `${hw.vram_used_gb.toFixed(1)} / ${hw.vram_total_gb.toFixed(1)} GB`
          : "—",
      detail:
        resourcesStatus?.budget.estimated_free_for_new_lease_gb !== null &&
        resourcesStatus?.budget.estimated_free_for_new_lease_gb !== undefined
          ? `Libera stimata: ${fmtGb(resourcesStatus.budget.estimated_free_for_new_lease_gb)}`
          : "Telemetria VRAM non disponibile",
    },
    {
      name: "RAM",
      icon: MemoryStick,
      value:
        hw?.ram_used_gb !== null &&
        hw?.ram_used_gb !== undefined &&
        hw?.ram_total_gb !== null &&
        hw?.ram_total_gb !== undefined
          ? `${hw.ram_used_gb.toFixed(1)} / ${hw.ram_total_gb.toFixed(1)} GB`
          : "—",
      detail:
        hw?.ram_available_gb !== null && hw?.ram_available_gb !== undefined
          ? `Disponibile: ${fmtGb(hw.ram_available_gb)}`
          : "Non disponibile",
    },
    {
      name: "Lease attive",
      icon: HardDrive,
      value: resourcesStatus ? String(resourcesStatus.active_leases.length) : "—",
      detail: resourcesStatus
        ? `In coda: ${resourcesStatus.queue.length}`
        : "Coordinatore non collegato",
    },
    {
      name: "Rete",
      icon: Network,
      value: settings.internet ? "Attiva" : "Bloccata",
      detail: settings.internet
        ? "Accesso Internet autorizzato nelle impostazioni"
        : "Accesso Internet disabilitato per default",
    },
  ];

  return (
    <div className="page">
      <PageHeading
        eyebrow="LA TUA WORKSTATION"
        title="Sistema"
        description="Monitoraggio locale reale, autorizzazioni deterministiche, lease GPU e audit log."
        action={<Badge tone={backendStatus.connected ? "success" : "amber"}>{backendLabel}</Badge>}
      />
      <div className="demo-notice">
        <PlugZap size={16} />{" "}
        {backendStatus.connected
          ? `${backendStatus.message} Telemetria reale collegata al backend locale.`
          : "Backend non collegato. Telemetria e autorizzazioni non disponibili."}
      </div>
      <div className="system-stats">
        {cards.map(({ name, icon: Icon, value, detail }) => (
          <article className="panel system-stat" key={name}>
            <Icon size={22} />
            <h3>{name}</h3>
            <strong>{value}</strong>
            <p>{detail}</p>
          </article>
        ))}
      </div>
      <div className="content-grid">
        <Panel title="Servizi locali">
          <div className="system-row">
            <span>Backend Python / FastAPI</span>
            <Badge tone={backendStatus.connected ? "success" : "amber"}>{backendLabel}</Badge>
          </div>
          <div className="system-row">
            <span>Ollama locale</span>
            <Badge
              tone={
                ollamaLabel === "Raggiungibile"
                  ? "success"
                  : ollamaLabel === "Non raggiungibile"
                    ? "amber"
                    : "default"
              }
            >
              {ollamaLabel}
            </Badge>
          </div>
          <div className="system-row">
            <span>Modello linguistico</span>
            <Badge
              tone={
                backendStatus.status === "model_ready"
                  ? "success"
                  : backendStatus.status === "model_missing"
                    ? "amber"
                    : "default"
              }
            >
              {modelLabel}
            </Badge>
          </div>
          <Link className="button outlined m-5" to="/impostazioni">
            Configura i servizi locali
          </Link>
        </Panel>
        <Panel title="Priorità risorse (GpuLeaseCoordinator)">
          {resourcesStatus ? (
            <>
              {Object.entries(resourcesStatus.priorities)
                .sort((a, b) => a[1] - b[1])
                .map(([workload, prio]) => (
                  <div className="system-row" key={workload}>
                    <span>{workload}</span>
                    <Badge tone="default">P{prio}</Badge>
                  </div>
                ))}
            </>
          ) : (
            <div className="empty-state">
              Collega il backend locale per consultare la gerarchia delle priorità.
            </div>
          )}
        </Panel>
      </div>
      <GovernancePanel resourcesStatus={resourcesStatus} onResourcesRefresh={loadResources} />
      <DiagnosticsPanel />
      <ComputerActivityPanel />
      <AutonomyPanel />
    </div>
  );
}
