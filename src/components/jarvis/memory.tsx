import { useCallback, useEffect, useRef, useState } from "react";
import {
  Plus,
  Search,
  Pencil,
  Trash2,
  BrainCircuit,
  Eye,
  Link2,
  Download,
  Upload,
  ShieldCheck,
  Database,
  History,
  RefreshCw,
  CheckCircle2,
  AlertCircle,
  MessageSquare,
} from "lucide-react";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import {
  createMemoryBackup,
  createMemoryItem,
  createMemoryLink,
  deleteExperienceItem,
  deleteImprovementProposal,
  deleteMemoryCategory,
  deleteMemoryItem,
  deleteMemoryLink,
  deleteStoredConversation,
  EPISTEMIC_LABELS,
  EXPERIENCE_KIND_LABELS,
  EXPERIENCE_SCOPE_LABELS,
  exportMemoryData,
  fetchExperiences,
  fetchExperienceStats,
  fetchImprovementProposals,
  fetchMemoryBackups,
  fetchMemoryItems,
  fetchMemoryLinks,
  fetchMemoryPolicy,
  fetchMemoryStats,
  fetchStoredConversationMessages,
  fetchStoredConversations,
  fetchStrategyStats,
  getExtractionStatus,
  importMemoryData,
  LINK_RELATION_LABELS,
  MEMORY_KIND_LABELS,
  restoreMemoryBackup,
  retryExtractions,
  updateMemoryItem,
  updateMemoryPolicy,
  wipeAllMemoryData,
  type ExperienceKind,
  type ExperienceRecordDto,
  type ExperienceStatsDto,
  type ExtractionStatsDto,
  type ImprovementProposalDto,
  type MemoryBackupItemDto,
  type MemoryItemDto,
  type MemoryLinkDto,
  type MemoryPolicyDto,
  type MemoryStatsDto,
  type StoredConversationDto,
  type StoredMessageDto,
  type StrategyStatsDto,
  type V4EpistemicStatus,
  type V4LinkRelation,
  type V4MemoryKind,
  type V4SensitivityLevel,
} from "@/lib/jarvis/memory-api";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectItem,
} from "@/components/ui/select";
import { PageHeading, DemoNotice, Badge, Panel, date } from "./shared";

const V4_KINDS: V4MemoryKind[] = [
  "personal",
  "preference",
  "project",
  "conversational",
  "semantic",
  "temporal",
  "procedural",
  "episodic",
  "working",
];

type MemoryTab = "records" | "experiences" | "links" | "conversations" | "policy" | "backups";

export function MemoryPage() {
  const { settings } = useJarvis();
  const search = useSearch({ from: "/memoria" });
  const navigate = useNavigate({ from: "/memoria" });
  const q = search.q ?? "";
  const category = search.category ?? "Tutte";

  const backendReady = settings.adapter === "http" && !settings.offline;
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [tab, setTab] = useState<MemoryTab>("records");
  const [items, setItems] = useState<MemoryItemDto[]>([]);
  const [experiences, setExperiences] = useState<ExperienceRecordDto[]>([]);
  const [experienceStats, setExperienceStats] = useState<ExperienceStatsDto | null>(null);
  const [strategies, setStrategies] = useState<StrategyStatsDto[]>([]);
  const [proposals, setProposals] = useState<ImprovementProposalDto[]>([]);
  const [expQuery, setExpQuery] = useState("");
  const [expKind, setExpKind] = useState<ExperienceKind | "all">("all");
  const [links, setLinks] = useState<MemoryLinkDto[]>([]);
  const [stats, setStats] = useState<MemoryStatsDto | null>(null);
  const [policy, setPolicy] = useState<MemoryPolicyDto | null>(null);
  const [backups, setBackups] = useState<MemoryBackupItemDto[]>([]);
  const [conversations, setConversations] = useState<StoredConversationDto[]>([]);
  const [selectedConvMessages, setSelectedConvMessages] = useState<StoredMessageDto[] | null>(null);
  const [selectedConvTitle, setSelectedConvTitle] = useState("");
  const [includeSuperseded, setIncludeSuperseded] = useState(true);
  const [includeSensitive, setIncludeSensitive] = useState(true);
  const [loading, setLoading] = useState(false);
  const [retryingExtractions, setRetryingExtractions] = useState(false);
  const [extractionStats, setExtractionStats] = useState<ExtractionStatsDto | null>(null);
  const [error, setError] = useState("");

  const [editing, setEditing] = useState<MemoryItemDto | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [detail, setDetail] = useState<MemoryItemDto | null>(null);
  const [removeTarget, setRemoveTarget] = useState<MemoryItemDto | null>(null);
  const [removeCategory, setRemoveCategory] = useState<V4MemoryKind | null>(null);
  const [wipeOpen, setWipeOpen] = useState(false);
  const [wipeIncludeConvs, setWipeIncludeConvs] = useState(false);
  const [linkSource, setLinkSource] = useState("");
  const [linkTarget, setLinkTarget] = useState("");
  const [linkRelation, setLinkRelation] = useState<V4LinkRelation>("related_to");

  const loadAll = useCallback(async () => {
    if (!backendReady) {
      setError("");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const kindFilter =
        category !== "Tutte" && V4_KINDS.includes(category as V4MemoryKind)
          ? (category as V4MemoryKind)
          : undefined;
      const [
        fetchedItems,
        fetchedLinks,
        fetchedStats,
        fetchedPolicy,
        fetchedBackups,
        fetchedConvs,
        fetchedExtractions,
        fetchedExps,
        fetchedExpStats,
        fetchedStrats,
        fetchedProps,
      ] = await Promise.all([
        fetchMemoryItems(settings.endpoint, {
          q,
          kind: kindFilter,
          includeSuperseded,
          includeSensitive,
        }),
        fetchMemoryLinks(settings.endpoint),
        fetchMemoryStats(settings.endpoint),
        fetchMemoryPolicy(settings.endpoint),
        fetchMemoryBackups(settings.endpoint),
        fetchStoredConversations(settings.endpoint),
        getExtractionStatus(settings.endpoint).catch(() => null),
        fetchExperiences(settings.endpoint, {
          q: expQuery.trim() || undefined,
          kind: expKind === "all" ? undefined : expKind,
        }).catch(() => []),
        fetchExperienceStats(settings.endpoint).catch(() => null),
        fetchStrategyStats(settings.endpoint).catch(() => []),
        fetchImprovementProposals(settings.endpoint).catch(() => []),
      ]);
      setItems(fetchedItems);
      setLinks(fetchedLinks);
      setStats(fetchedStats);
      setPolicy(fetchedPolicy);
      setBackups(fetchedBackups.items);
      setConversations(fetchedConvs);
      setExtractionStats(fetchedExtractions ?? fetchedStats.extraction_stats ?? null);
      setExperiences(fetchedExps);
      setExperienceStats(fetchedExpStats);
      setStrategies(fetchedStrats);
      setProposals(fetchedProps);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Impossibile caricare la memoria personale dal backend locale.",
      );
    } finally {
      setLoading(false);
    }
  }, [
    backendReady,
    category,
    expKind,
    expQuery,
    includeSensitive,
    includeSuperseded,
    q,
    settings.endpoint,
  ]);

  useEffect(() => {
    const timer = setTimeout(() => void loadAll(), q ? 200 : 0);
    return () => clearTimeout(timer);
  }, [loadAll, q]);

  const titleById = new Map(items.map((m) => [m.id, m.title]));

  async function handleExport() {
    if (!backendReady) return;
    try {
      const payload = await exportMemoryData(settings.endpoint);
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `jarvis-memory-export-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
      toast.success("Esportazione della memoria completata.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Esportazione non riuscita.");
    }
  }

  async function handleImportFile(file: File, replace: boolean) {
    if (!backendReady) return;
    try {
      const raw = await file.text();
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      const res = await importMemoryData(settings.endpoint, parsed, replace);
      toast.success(
        `Importati ${res.imported_memories} ricordi, ${res.imported_links} collegamenti e ${res.imported_messages} messaggi.`,
      );
      await loadAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "File di importazione non valido.");
    }
  }

  async function handleUpdatePolicy(patch: Partial<MemoryPolicyDto>) {
    if (!backendReady) return;
    try {
      const next = await updateMemoryPolicy(settings.endpoint, patch);
      setPolicy(next);
      toast.success("Preferenze di apprendimento salvate.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore salvataggio preferenze.");
    }
  }

  const detailLinks = detail
    ? links.filter((lnk) => lnk.source_id === detail.id || lnk.target_id === detail.id)
    : [];

  return (
    <div className="page">
      <PageHeading
        eyebrow="MEMORIA PERSONALE PERSISTENTE · V4"
        title="Memoria"
        description="Conoscenze personali, progetti, decisioni, collegamenti semantici e cronologia locale."
        action={
          <div className="flex flex-wrap items-center gap-2">
            {backendReady && (
              <>
                <button className="button outlined" onClick={() => void handleExport()}>
                  <Download size={14} /> Esporta
                </button>
                <button className="button outlined" onClick={() => fileInputRef.current?.click()}>
                  <Upload size={14} /> Importa
                </button>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="application/json"
                  className="hidden"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) void handleImportFile(file, false);
                    e.target.value = "";
                  }}
                />
                <button
                  className="button primary"
                  onClick={() => {
                    setEditing(null);
                    setFormOpen(true);
                  }}
                >
                  <Plus size={15} /> Nuova memoria
                </button>
              </>
            )}
          </div>
        }
      />

      {!backendReady ? (
        <DemoNotice />
      ) : (
        <>
          {stats && (
            <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-5">
              <div className="panel p-3">
                <div className="muted text-xs">Ricordi attivi</div>
                <strong className="text-xl">{stats.total_active}</strong>
              </div>
              <div className="panel p-3">
                <div className="muted text-xs">Storico superato</div>
                <strong className="text-xl">{stats.total_superseded}</strong>
              </div>
              <div className="panel p-3">
                <div className="muted text-xs">Collegamenti</div>
                <strong className="text-xl">{stats.total_links}</strong>
              </div>
              <div className="panel p-3">
                <div className="muted text-xs">Conversazioni</div>
                <strong className="text-xl">{stats.total_conversations}</strong>
              </div>
              <div className="panel p-3">
                <div className="muted text-xs">Ricerca semantica</div>
                <strong className="text-xs">
                  {stats.fts5_enabled ? "FTS5 + " : ""}
                  {stats.embedding.neural ? stats.embedding.model : "Hash ibrido locale"}
                </strong>
              </div>
            </div>
          )}

          {extractionStats && (
            <div className="panel mb-4 flex flex-wrap items-center justify-between gap-3 p-3 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <strong>Coda estrazione automatica:</strong>
                <span>Completate: {Number(extractionStats.completed ?? 0)}</span>
                <span>In attesa: {Number(extractionStats.pending ?? 0)}</span>
                <span
                  className={Number(extractionStats.failed ?? 0) > 0 ? "text-amber-400" : undefined}
                >
                  Fallite: {Number(extractionStats.failed ?? 0)}
                </span>
                {Number(extractionStats.skipped ?? 0) > 0 && (
                  <span className="muted">Saltate: {Number(extractionStats.skipped ?? 0)}</span>
                )}
              </div>
              <button
                type="button"
                className="button outlined"
                disabled={retryingExtractions}
                onClick={async () => {
                  setRetryingExtractions(true);
                  try {
                    const res = await retryExtractions(settings.endpoint, 50);
                    toast.success(
                      `Estrazioni riprovate: ${res.completed} completate, ${res.failed} fallite (${res.memories_saved} nuovi ricordi).`,
                    );
                    await loadAll();
                  } catch (err) {
                    toast.error(
                      err instanceof Error ? err.message : "Errore durante il retry estrazioni.",
                    );
                  } finally {
                    setRetryingExtractions(false);
                  }
                }}
              >
                <RefreshCw size={13} className={retryingExtractions ? "animate-spin" : ""} />
                {retryingExtractions ? "Elaborazione…" : "Riprova estrazioni"}
              </button>
            </div>
          )}

          <div className="filters mb-4">
            {(
              [
                ["records", "Ricordi"],
                ["experiences", "Esperienze"],
                ["links", "Collegamenti"],
                ["conversations", "Cronologia chat"],
                ["policy", "Apprendimento & Privacy"],
                ["backups", "Backup & Integrità"],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                className={`filter ${tab === id ? "selected" : ""}`}
                onClick={() => setTab(id)}
              >
                {label}
              </button>
            ))}
            <button
              type="button"
              className="filter"
              onClick={() => void loadAll()}
              disabled={loading}
            >
              <RefreshCw size={13} className={`mr-1 inline ${loading ? "animate-spin" : ""}`} />
              Aggiorna
            </button>
          </div>

          {error && (
            <p className="demo-notice mb-4" role="alert">
              {error}
            </p>
          )}

          {tab === "experiences" && (
            <div className="space-y-4">
              {experienceStats && (
                <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                  <div className="panel p-3">
                    <div className="muted text-xs">Esperienze attive</div>
                    <strong className="text-xl">{experienceStats.total_active}</strong>
                  </div>
                  <div className="panel p-3">
                    <div className="muted text-xs">Strategie monitorate</div>
                    <strong className="text-xl">{experienceStats.strategy_entries}</strong>
                  </div>
                  <div className="panel p-3">
                    <div className="muted text-xs">Proposte in revisione</div>
                    <strong className="text-xl">{experienceStats.pending_proposals}</strong>
                  </div>
                  <div className="panel p-3">
                    <div className="muted text-xs">Auto-modifica codice</div>
                    <strong className="text-xs text-emerald-400">
                      Disabilitata (solo revisione)
                    </strong>
                  </div>
                </div>
              )}

              <Panel title="Esperienze operative e correzioni apprese">
                <div className="toolbar mb-3">
                  <div className="search-input">
                    <Search size={16} />
                    <input
                      className="input"
                      aria-label="Cerca nelle esperienze"
                      placeholder="Cerca errori, correzioni, soluzioni…"
                      value={expQuery}
                      onChange={(e) => setExpQuery(e.target.value)}
                    />
                  </div>
                  <div className="filters">
                    {(
                      [
                        ["all", "Tutte"],
                        ["error", "Errori"],
                        ["success", "Successi"],
                        ["correction", "Correzioni"],
                        ["preference_rule", "Preferenze"],
                        ["workaround", "Alternative"],
                      ] as const
                    ).map(([k, lbl]) => (
                      <button
                        key={k}
                        className={`filter ${expKind === k ? "selected" : ""}`}
                        onClick={() => setExpKind(k)}
                      >
                        {lbl}
                      </button>
                    ))}
                  </div>
                </div>

                {experiences.length === 0 ? (
                  <p className="muted text-xs">
                    Nessuna esperienza registrata per i filtri attuali.
                  </p>
                ) : (
                  <div className="space-y-2">
                    {experiences.map((exp) => (
                      <div
                        key={exp.id}
                        className="rounded border border-border/60 p-3 text-xs space-y-1.5"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge {...(exp.kind === "error" ? {} : { tone: "cyan" })}>
                              {EXPERIENCE_KIND_LABELS[exp.kind]}
                            </Badge>
                            <Badge>{EXPERIENCE_SCOPE_LABELS[exp.scope_type]}</Badge>
                            <Badge>Conf. {Math.round(exp.confidence * 100)}%</Badge>
                            <span className="muted">
                              Evidenze: {exp.evidence_count} · {exp.environment_scope}
                            </span>
                          </div>
                          <button
                            type="button"
                            className="button outlined"
                            onClick={async () => {
                              try {
                                await deleteExperienceItem(settings.endpoint, exp.id);
                                toast.success("Esperienza eliminata.");
                                await loadAll();
                              } catch (err) {
                                toast.error(
                                  err instanceof Error ? err.message : "Errore eliminazione.",
                                );
                              }
                            }}
                          >
                            <Trash2 size={12} /> Elimina
                          </button>
                        </div>
                        <div className="font-medium text-sm">{exp.goal}</div>
                        {exp.tools_used.length > 0 && (
                          <div className="muted">Strumenti: {exp.tools_used.join(", ")}</div>
                        )}
                        {exp.error_summary && (
                          <div className="text-amber-400">Errore: {exp.error_summary}</div>
                        )}
                        {exp.solution && <div>Soluzione: {exp.solution}</div>}
                        {exp.limitations && <div className="muted">Limiti: {exp.limitations}</div>}
                      </div>
                    ))}
                  </div>
                )}
              </Panel>

              {strategies.length > 0 && (
                <Panel title="Affidabilità delle strategie per strumento">
                  <div className="space-y-2 text-xs">
                    {strategies.slice(0, 12).map((st) => (
                      <div
                        key={`${st.tool_name}-${st.context_key}-${st.environment_scope}`}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-border/60 px-3 py-2"
                      >
                        <div>
                          <strong>{st.tool_name}</strong>{" "}
                          <span className="muted">({st.environment_scope})</span>
                          {st.preferred_alternative && (
                            <span className="ml-2 text-cyan-400">
                              Alternativa: {st.preferred_alternative}
                            </span>
                          )}
                        </div>
                        <div className="muted">
                          Affidabilità {Math.round(st.reliability * 100)}% · OK {st.success_count} /
                          KO {st.failure_count}
                        </div>
                      </div>
                    ))}
                  </div>
                </Panel>
              )}

              {proposals.length > 0 && (
                <Panel title="Proposte di miglioramento (solo revisione manuale)">
                  <div className="space-y-2 text-xs">
                    {proposals.map((prop) => (
                      <div
                        key={prop.id}
                        className="flex flex-wrap items-start justify-between gap-2 rounded border border-border/60 p-3"
                      >
                        <div className="space-y-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge>{prop.category}</Badge>
                            <Badge>Rischio {prop.risk_level}</Badge>
                          </div>
                          <div className="font-medium text-sm">{prop.title}</div>
                          <div className="muted">{prop.description}</div>
                        </div>
                        <button
                          type="button"
                          className="button outlined"
                          onClick={async () => {
                            try {
                              await deleteImprovementProposal(settings.endpoint, prop.id);
                              toast.success("Proposta rimossa.");
                              await loadAll();
                            } catch (err) {
                              toast.error(
                                err instanceof Error ? err.message : "Errore rimozione proposta.",
                              );
                            }
                          }}
                        >
                          <Trash2 size={12} /> Rimuovi
                        </button>
                      </div>
                    ))}
                  </div>
                </Panel>
              )}
            </div>
          )}

          {tab === "records" && (
            <>
              <div className="toolbar">
                <div className="search-input">
                  <Search size={16} />
                  <input
                    className="input"
                    aria-label="Ricerca ibrida nella memoria"
                    placeholder="Ricerca ibrida (testuale + semantica)…"
                    value={q}
                    onChange={(e) =>
                      navigate({ to: ".", search: (prev) => ({ ...prev, q: e.target.value }) })
                    }
                  />
                </div>
                <div className="flex flex-wrap items-center gap-3 text-xs">
                  <label className="flex items-center gap-1.5">
                    <Switch checked={includeSuperseded} onCheckedChange={setIncludeSuperseded} />
                    <span>Includi superati</span>
                  </label>
                  <label className="flex items-center gap-1.5">
                    <Switch checked={includeSensitive} onCheckedChange={setIncludeSensitive} />
                    <span>Includi sensibili</span>
                  </label>
                  <span className="muted">{items.length} risultati</span>
                </div>
              </div>

              <div className="filters">
                {["Tutte", ...V4_KINDS].map((c) => (
                  <button
                    className={`filter ${category === c ? "selected" : ""}`}
                    key={c}
                    onClick={() =>
                      navigate({ to: ".", search: (prev) => ({ ...prev, category: c }) })
                    }
                  >
                    {c === "Tutte" ? "Tutte" : MEMORY_KIND_LABELS[c as V4MemoryKind]}
                  </button>
                ))}
                {category !== "Tutte" && V4_KINDS.includes(category as V4MemoryKind) && (
                  <button
                    type="button"
                    className="button outlined"
                    onClick={() => setRemoveCategory(category as V4MemoryKind)}
                  >
                    <Trash2 size={13} /> Elimina categoria
                  </button>
                )}
              </div>

              <div className="content-grid">
                {items.map((m) => (
                  <article className="panel content-card" key={m.id}>
                    <div className="card-top">
                      <Badge tone="cyan">{MEMORY_KIND_LABELS[m.kind] ?? m.kind}</Badge>
                      <div className="flex items-center gap-1.5">
                        {m.status === "superseded" && <Badge tone="amber">SUPERATO</Badge>}
                        {m.sensitivity !== "normal" && (
                          <Badge tone="amber">{m.sensitivity.toUpperCase()}</Badge>
                        )}
                        <Badge>{Math.round(m.confidence * 100)}%</Badge>
                      </div>
                    </div>
                    <h3>{m.title}</h3>
                    <p>{m.content}</p>
                    <div className="muted mb-2 text-xs">
                      {EPISTEMIC_LABELS[m.epistemic_status] ?? m.epistemic_status}
                      {m.valid_until ? ` · Scadenza: ${m.valid_until}` : ""}
                      {m.event_date ? ` · Data: ${m.event_date}` : ""}
                      {m.match_reason ? ` · Match: ${m.match_reason}` : ""}
                    </div>
                    <div className="card-bottom">
                      <span>
                        {m.updated_at ? date(m.updated_at) : ""}
                        <br />
                        {m.source}
                      </span>
                      <div className="card-actions">
                        <button aria-label={`Dettagli ${m.title}`} onClick={() => setDetail(m)}>
                          <Eye size={15} />
                        </button>
                        <button
                          aria-label={`Modifica ${m.title}`}
                          onClick={() => {
                            setEditing(m);
                            setFormOpen(true);
                          }}
                        >
                          <Pencil size={15} />
                        </button>
                        <button
                          aria-label={`Elimina ${m.title}`}
                          onClick={() => setRemoveTarget(m)}
                        >
                          <Trash2 size={15} />
                        </button>
                      </div>
                    </div>
                  </article>
                ))}
              </div>
              {!items.length && (
                <div className="empty-state">
                  <BrainCircuit size={28} className="mx-auto" />
                  <p>
                    Nessun ricordo trovato. Conversa con JARVIS o aggiungi un ricordo manualmente.
                  </p>
                </div>
              )}
            </>
          )}

          {tab === "links" && (
            <Panel title="Collegamenti semantici e temporali">
              <div className="space-y-4">
                <div className="grid gap-2 md:grid-cols-4">
                  <Select value={linkSource} onValueChange={setLinkSource}>
                    <SelectTrigger aria-label="Ricordo origine">
                      <SelectValue placeholder="Ricordo origine…" />
                    </SelectTrigger>
                    <SelectContent>
                      {items.map((m) => (
                        <SelectItem key={m.id} value={m.id}>
                          {m.title}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Select
                    value={linkRelation}
                    onValueChange={(v) => setLinkRelation(v as V4LinkRelation)}
                  >
                    <SelectTrigger aria-label="Tipo di collegamento">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {(Object.keys(LINK_RELATION_LABELS) as V4LinkRelation[]).map((rel) => (
                        <SelectItem key={rel} value={rel}>
                          {LINK_RELATION_LABELS[rel]}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Select value={linkTarget} onValueChange={setLinkTarget}>
                    <SelectTrigger aria-label="Ricordo destinazione">
                      <SelectValue placeholder="Ricordo destinazione…" />
                    </SelectTrigger>
                    <SelectContent>
                      {items.map((m) => (
                        <SelectItem key={m.id} value={m.id}>
                          {m.title}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <button
                    type="button"
                    className="button primary"
                    disabled={!linkSource || !linkTarget || linkSource === linkTarget}
                    onClick={async () => {
                      try {
                        await createMemoryLink(settings.endpoint, {
                          source_id: linkSource,
                          target_id: linkTarget,
                          relation: linkRelation,
                          reason: "Collegamento manuale dell'utente",
                        });
                        toast.success("Collegamento creato.");
                        await loadAll();
                      } catch (err) {
                        toast.error(
                          err instanceof Error ? err.message : "Errore creazione collegamento.",
                        );
                      }
                    }}
                  >
                    <Link2 size={14} /> Collega
                  </button>
                </div>

                {!links.length ? (
                  <p className="muted">Nessun collegamento registrato.</p>
                ) : (
                  <div className="space-y-2">
                    {links.map((lnk) => (
                      <div
                        key={lnk.id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 px-3 py-2 text-xs"
                      >
                        <div>
                          <strong>{titleById.get(lnk.source_id) ?? lnk.source_id}</strong>{" "}
                          <Badge tone="cyan">
                            {LINK_RELATION_LABELS[lnk.relation] ?? lnk.relation}
                          </Badge>{" "}
                          <strong>{titleById.get(lnk.target_id) ?? lnk.target_id}</strong>
                          {lnk.reason && <div className="muted mt-0.5">{lnk.reason}</div>}
                        </div>
                        <button
                          className="icon-button"
                          aria-label="Rimuovi collegamento"
                          onClick={async () => {
                            await deleteMemoryLink(settings.endpoint, lnk.id);
                            await loadAll();
                          }}
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </Panel>
          )}

          {tab === "conversations" && (
            <Panel title="Cronologia conversazionale separata">
              <div className="space-y-2">
                {!conversations.length ? (
                  <p className="muted">Nessuna conversazione salvata localmente.</p>
                ) : (
                  conversations.map((conv) => (
                    <div
                      key={conv.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2 font-medium">
                          <MessageSquare size={14} className="text-cyan-400" />
                          <span>{conv.title}</span>
                          <Badge>{conv.message_count} messaggi</Badge>
                        </div>
                        <div className="muted mt-0.5">
                          Aggiornata: {date(conv.updated_at)}
                          {conv.topics.length ? ` · Argomenti: ${conv.topics.join(", ")}` : ""}
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          className="button outlined"
                          onClick={async () => {
                            const msgs = await fetchStoredConversationMessages(
                              settings.endpoint,
                              conv.id,
                            );
                            setSelectedConvTitle(conv.title);
                            setSelectedConvMessages(msgs);
                          }}
                        >
                          <Eye size={13} /> Apri
                        </button>
                        <button
                          type="button"
                          className="icon-button"
                          aria-label={`Elimina conversazione ${conv.title}`}
                          onClick={async () => {
                            await deleteStoredConversation(settings.endpoint, conv.id);
                            toast.success("Conversazione eliminata.");
                            await loadAll();
                          }}
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>
            </Panel>
          )}

          {tab === "policy" && policy && (
            <div className="settings-grid">
              <Panel title="Apprendimento automatico">
                <div className="settings-section">
                  <div className="setting-row">
                    <div>
                      <strong>Estrazione automatica dai turni</strong>
                      <p>
                        Individua informazioni importanti, preferenze, decisioni e scadenze senza
                        salvare frasi banali.
                      </p>
                    </div>
                    <Switch
                      checked={policy.auto_learn_enabled}
                      onCheckedChange={(v) => void handleUpdatePolicy({ auto_learn_enabled: v })}
                    />
                  </div>
                  <div className="setting-row">
                    <div>
                      <strong>Salva cronologia conversazioni</strong>
                      <p>Archivio separato in jarvis_conversations.db.</p>
                    </div>
                    <Switch
                      checked={policy.save_conversations}
                      onCheckedChange={(v) => void handleUpdatePolicy({ save_conversations: v })}
                    />
                  </div>
                  <div className="setting-row">
                    <div>
                      <strong>Consenti salvataggio automatico dati sensibili</strong>
                      <p>
                        Disattivato di default. Password, token, IBAN e chiavi private restano
                        sempre bloccati.
                      </p>
                    </div>
                    <Switch
                      checked={policy.allow_sensitive_auto_save}
                      onCheckedChange={(v) =>
                        void handleUpdatePolicy({ allow_sensitive_auto_save: v })
                      }
                    />
                  </div>
                  <div className="setting-row">
                    <div>
                      <strong>Includi dati sensibili nel prompt LLM</strong>
                      <p>Consigliato lasciare disattivato.</p>
                    </div>
                    <Switch
                      checked={policy.allow_sensitive_in_prompt}
                      onCheckedChange={(v) =>
                        void handleUpdatePolicy({ allow_sensitive_in_prompt: v })
                      }
                    />
                  </div>
                </div>
              </Panel>
              <Panel title="Categorie apprendibili automaticamente">
                <div className="settings-section">
                  {V4_KINDS.map((kind) => (
                    <div className="setting-row" key={kind}>
                      <div>
                        <strong>{MEMORY_KIND_LABELS[kind]}</strong>
                      </div>
                      <Switch
                        checked={policy.auto_learn_categories[kind] ?? true}
                        onCheckedChange={(v) =>
                          void handleUpdatePolicy({
                            auto_learn_categories: {
                              ...policy.auto_learn_categories,
                              [kind]: v,
                            },
                          })
                        }
                      />
                    </div>
                  ))}
                </div>
              </Panel>
            </div>
          )}

          {tab === "backups" && (
            <Panel
              title="Backup, integrità e archiviazione locale"
              extra={
                <button
                  type="button"
                  className="button outlined"
                  onClick={async () => {
                    await createMemoryBackup(settings.endpoint);
                    toast.success("Backup locale creato.");
                    await loadAll();
                  }}
                >
                  <Database size={14} /> Crea backup ora
                </button>
              }
            >
              <div className="space-y-4 text-xs">
                {stats && (
                  <div className="rounded-md border border-border/60 bg-background/40 p-3 space-y-1">
                    <div className="flex items-center gap-2 font-medium">
                      {stats.integrity.ok ? (
                        <CheckCircle2 size={15} className="text-emerald-400" />
                      ) : (
                        <AlertCircle size={15} className="text-amber-400" />
                      )}
                      <span>
                        Integrità DB: {stats.integrity.ok ? "OK" : "Attenzione"} (Schema v
                        {stats.integrity.schema_version})
                      </span>
                    </div>
                    <p className="muted break-all">Memory DB: {stats.memory_db_path}</p>
                    <p className="muted break-all">
                      Conversations DB: {stats.conversations_db_path}
                    </p>
                    <p className="muted break-all">Backup: {stats.backups_dir}</p>
                  </div>
                )}

                <div className="space-y-2">
                  {backups.map((b) => (
                    <div
                      key={b.name}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 px-3 py-2"
                    >
                      <div>
                        <strong>{b.name}</strong>
                        <div className="muted">
                          {date(b.modified_at)} · {(b.size_bytes / 1024).toFixed(1)} KB
                        </div>
                      </div>
                      <button
                        type="button"
                        className="button outlined"
                        onClick={async () => {
                          try {
                            await restoreMemoryBackup(settings.endpoint, b.name);
                            toast.success(`Backup ${b.name} ripristinato.`);
                            await loadAll();
                          } catch (err) {
                            toast.error(
                              err instanceof Error ? err.message : "Ripristino non riuscito.",
                            );
                          }
                        }}
                      >
                        <History size={13} /> Ripristina
                      </button>
                    </div>
                  ))}
                </div>

                <div className="border-t border-border/60 pt-3 flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2 muted">
                    <ShieldCheck size={15} />
                    <span>
                      Gli aggiornamenti dell’app non toccano mai i file in %LOCALAPPDATA%\JARVIS\.
                    </span>
                  </div>
                  <button
                    type="button"
                    className="button outlined"
                    onClick={() => setWipeOpen(true)}
                  >
                    <Trash2 size={13} /> Cancella memoria
                  </button>
                </div>
              </div>
            </Panel>
          )}
        </>
      )}

      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent>
          <DialogTitle>{editing ? "Modifica memoria" : "Nuova memoria"}</DialogTitle>
          <DialogDescription>
            Salvata localmente in %LOCALAPPDATA%\JARVIS\database\jarvis_memory.db.
          </DialogDescription>
          <MemoryForm
            key={editing?.id ?? "new"}
            memory={editing}
            onCancel={() => setFormOpen(false)}
            onSave={async (payload) => {
              try {
                if (editing) {
                  await updateMemoryItem(settings.endpoint, editing.id, payload);
                  toast.success("Memoria aggiornata.");
                } else {
                  await createMemoryItem(settings.endpoint, payload);
                  toast.success("Memoria salvata.");
                }
                setFormOpen(false);
                await loadAll();
              } catch (err) {
                toast.error(err instanceof Error ? err.message : "Salvataggio non riuscito.");
              }
            }}
          />
        </DialogContent>
      </Dialog>

      <Dialog open={!!detail} onOpenChange={() => setDetail(null)}>
        <DialogContent>
          <DialogTitle>{detail?.title}</DialogTitle>
          <DialogDescription>
            Provenienza, affidabilità e collegamenti del ricordo
          </DialogDescription>
          {detail && (
            <div className="space-y-3 text-xs">
              <div className="flex flex-wrap gap-1.5">
                <Badge tone="cyan">{MEMORY_KIND_LABELS[detail.kind]}</Badge>
                <Badge>{EPISTEMIC_LABELS[detail.epistemic_status]}</Badge>
                <Badge>
                  {detail.status === "active" ? "ATTUALE" : detail.status.toUpperCase()}
                </Badge>
                <Badge>Affidabilità {Math.round(detail.confidence * 100)}%</Badge>
              </div>
              <p className="text-sm">{detail.content}</p>
              <div className="muted space-y-1">
                <div>Provenienza: {detail.source}</div>
                {detail.conversation_id && <div>Conversazione: {detail.conversation_id}</div>}
                {detail.project_id && <div>Progetto: {detail.project_id}</div>}
                {detail.event_date && <div>Data evento: {detail.event_date}</div>}
                {detail.valid_until && <div>Scadenza: {detail.valid_until}</div>}
                {detail.supersedes_id && <div>Aggiorna ricordo: {detail.supersedes_id}</div>}
                {detail.superseded_by_id && <div>Sostituito da: {detail.superseded_by_id}</div>}
              </div>
              {detailLinks.length > 0 && (
                <div className="space-y-1 border-t border-border/60 pt-2">
                  <strong>Collegamenti</strong>
                  {detailLinks.map((lnk) => {
                    const otherId = lnk.source_id === detail.id ? lnk.target_id : lnk.source_id;
                    return (
                      <div key={lnk.id} className="muted">
                        • {LINK_RELATION_LABELS[lnk.relation]}: {titleById.get(otherId) ?? otherId}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={!!removeTarget} onOpenChange={() => setRemoveTarget(null)}>
        <DialogContent>
          <DialogTitle>Eliminare questo ricordo?</DialogTitle>
          <DialogDescription>
            “{removeTarget?.title}” verrà rimosso definitivamente dal database locale.
          </DialogDescription>
          <div className="dialog-actions">
            <button className="button" onClick={() => setRemoveTarget(null)}>
              Annulla
            </button>
            <button
              className="button primary"
              onClick={async () => {
                if (!removeTarget) return;
                await deleteMemoryItem(settings.endpoint, removeTarget.id);
                setRemoveTarget(null);
                toast.success("Ricordo eliminato.");
                await loadAll();
              }}
            >
              Elimina
            </button>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={!!removeCategory} onOpenChange={() => setRemoveCategory(null)}>
        <DialogContent>
          <DialogTitle>Eliminare l’intera categoria?</DialogTitle>
          <DialogDescription>
            Tutti i ricordi nella categoria{" "}
            <strong>{removeCategory ? MEMORY_KIND_LABELS[removeCategory] : ""}</strong> saranno
            eliminati. Verrà creato automaticamente un backup preventivo.
          </DialogDescription>
          <div className="dialog-actions">
            <button className="button" onClick={() => setRemoveCategory(null)}>
              Annulla
            </button>
            <button
              className="button primary"
              onClick={async () => {
                if (!removeCategory) return;
                const res = await deleteMemoryCategory(settings.endpoint, removeCategory);
                setRemoveCategory(null);
                toast.success(`Eliminati ${res.deleted} ricordi (backup creato).`);
                await loadAll();
              }}
            >
              Conferma eliminazione
            </button>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={wipeOpen} onOpenChange={setWipeOpen}>
        <DialogContent>
          <DialogTitle>Cancellazione completa memoria</DialogTitle>
          <DialogDescription>
            Verrà creato un backup automatico di sicurezza prima della cancellazione.
          </DialogDescription>
          <div className="setting-row">
            <span>Cancella anche la cronologia conversazioni</span>
            <Switch checked={wipeIncludeConvs} onCheckedChange={setWipeIncludeConvs} />
          </div>
          <div className="dialog-actions">
            <button className="button" onClick={() => setWipeOpen(false)}>
              Annulla
            </button>
            <button
              className="button primary"
              onClick={async () => {
                await wipeAllMemoryData(settings.endpoint, wipeIncludeConvs);
                setWipeOpen(false);
                toast.success("Memoria cancellata (backup preventivo disponibile).");
                await loadAll();
              }}
            >
              Conferma cancellazione
            </button>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog
        open={selectedConvMessages !== null}
        onOpenChange={() => setSelectedConvMessages(null)}
      >
        <DialogContent>
          <DialogTitle>{selectedConvTitle}</DialogTitle>
          <DialogDescription>Messaggi salvati nel database conversazioni locale</DialogDescription>
          <div className="max-h-96 space-y-2 overflow-auto text-xs">
            {selectedConvMessages?.map((msg) => (
              <div key={msg.id} className="rounded border border-border/60 p-2">
                <div className="flex flex-wrap items-center gap-2">
                  <strong>{msg.role === "user" ? "Tu" : "JARVIS"}</strong>
                  <span className="muted">{date(msg.created_at)}</span>
                  {msg.input_mode === "voice" && <Badge tone="cyan">VOCE</Badge>}
                  {msg.extraction_status && (
                    <Badge tone={msg.extraction_status === "failed" ? "amber" : "muted"}>
                      {msg.extraction_status}
                      {msg.extracted_count ? ` (${msg.extracted_count})` : ""}
                    </Badge>
                  )}
                </div>
                <p className="mt-1 whitespace-pre-wrap">{msg.content}</p>
              </div>
            ))}
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function MemoryForm({
  memory,
  onSave,
  onCancel,
}: {
  memory: MemoryItemDto | null;
  onSave: (payload: {
    kind: V4MemoryKind;
    title: string;
    content: string;
    source: string;
    epistemic_status: V4EpistemicStatus;
    sensitivity: V4SensitivityLevel;
    project_id: string | null;
    event_date: string | null;
    valid_until: string | null;
  }) => Promise<void>;
  onCancel: () => void;
}) {
  const [kind, setKind] = useState<V4MemoryKind>(memory?.kind ?? "personal");
  const [epistemic, setEpistemic] = useState<V4EpistemicStatus>(
    memory?.epistemic_status ?? "stated_fact",
  );
  const [sensitivity, setSensitivity] = useState<V4SensitivityLevel>(
    memory?.sensitivity ?? "normal",
  );

  return (
    <form
      className="form-fields"
      onSubmit={(e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        const title = String(data.get("title") ?? "").trim();
        const content = String(data.get("content") ?? "").trim();
        if (!title || !content) {
          toast.error("Inserisci titolo e contenuto.");
          return;
        }
        void onSave({
          kind,
          title,
          content,
          source:
            String(data.get("source") ?? "Inserimento manuale").trim() || "Inserimento manuale",
          epistemic_status: epistemic,
          sensitivity,
          project_id: String(data.get("project_id") ?? "").trim() || null,
          event_date: String(data.get("event_date") ?? "").trim() || null,
          valid_until: String(data.get("valid_until") ?? "").trim() || null,
        });
      }}
    >
      <label>
        Titolo
        <input className="input" name="title" defaultValue={memory?.title ?? ""} required />
      </label>
      <label>
        Categoria
        <Select value={kind} onValueChange={(v) => setKind(v as V4MemoryKind)}>
          <SelectTrigger aria-label="Categoria memoria">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {V4_KINDS.map((k) => (
              <SelectItem key={k} value={k}>
                {MEMORY_KIND_LABELS[k]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </label>
      <label>
        Natura del ricordo
        <Select value={epistemic} onValueChange={(v) => setEpistemic(v as V4EpistemicStatus)}>
          <SelectTrigger aria-label="Natura del ricordo">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {(Object.keys(EPISTEMIC_LABELS) as V4EpistemicStatus[]).map((k) => (
              <SelectItem key={k} value={k}>
                {EPISTEMIC_LABELS[k]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </label>
      <label>
        Sensibilità
        <Select value={sensitivity} onValueChange={(v) => setSensitivity(v as V4SensitivityLevel)}>
          <SelectTrigger aria-label="Livello sensibilità">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="normal">Normale</SelectItem>
            <SelectItem value="sensitive">Sensibile</SelectItem>
            <SelectItem value="restricted">Ristretto (mai nel prompt)</SelectItem>
          </SelectContent>
        </Select>
      </label>
      <label>
        Contenuto
        <textarea className="input" name="content" required defaultValue={memory?.content ?? ""} />
      </label>
      <label>
        Progetto (opzionale)
        <input className="input" name="project_id" defaultValue={memory?.project_id ?? ""} />
      </label>
      <div className="grid grid-cols-2 gap-2">
        <label>
          Data evento
          <input
            className="input"
            type="date"
            name="event_date"
            defaultValue={memory?.event_date ?? ""}
          />
        </label>
        <label>
          Scadenza
          <input
            className="input"
            type="date"
            name="valid_until"
            defaultValue={memory?.valid_until ?? ""}
          />
        </label>
      </div>
      <label>
        Fonte
        <input
          className="input"
          name="source"
          defaultValue={memory?.source ?? "Inserimento manuale"}
        />
      </label>
      <div className="dialog-actions">
        <button type="button" className="button" onClick={onCancel}>
          Annulla
        </button>
        <button className="button primary" type="submit">
          Salva memoria
        </button>
      </div>
    </form>
  );
}
