import { useCallback, useEffect, useState } from "react";
import {
  Wrench,
  Globe,
  ShieldAlert,
  RefreshCw,
  RotateCcw,
  FolderPlus,
  Trash2,
  Search,
  Play,
  ExternalLink,
} from "lucide-react";
import { toast } from "sonner";
import { Switch } from "@/components/ui/switch";
import { useJarvis } from "@/lib/jarvis/store";
import {
  closeIsolatedBrowser,
  configureSearxngUrl,
  fetchAllowedRoots,
  fetchToolInvocations,
  fetchToolsCatalog,
  fetchWebStatus,
  invokeTool,
  resetGlobalKillSwitch,
  runWebSearch,
  setInternetEnabled,
  triggerGlobalKillSwitch,
  updateAllowedRoots,
  type KillSwitchStatusDto,
  type ToolCatalogItemDto,
  type ToolInvocationDto,
  type WebSearchResponseDto,
  type WebStatusDto,
} from "@/lib/jarvis/autonomy-api";
import { Panel, Badge } from "./shared";

const QUICK_TEST_TOOLS = new Set(["system.read", "system.process_list"]);

export function AutonomyPanel() {
  const { settings, backendSessionReady } = useJarvis();
  const [tab, setTab] = useState<"tools" | "web" | "history">("tools");
  const [tools, setTools] = useState<ToolCatalogItemDto[]>([]);
  const [invocations, setInvocations] = useState<ToolInvocationDto[]>([]);
  const [webStatus, setWebStatus] = useState<WebStatusDto | null>(null);
  const [killSwitch, setKillSwitch] = useState<KillSwitchStatusDto | null>(null);
  const [allowedRoots, setAllowedRoots] = useState<string[]>([]);
  const [newRoot, setNewRoot] = useState("");
  const [searxngDraft, setSearxngDraft] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResult, setSearchResult] = useState<WebSearchResponseDto | null>(null);
  const [toolTestOutput, setToolTestOutput] = useState<{
    tool: string;
    ok: boolean;
    summary: string;
    preview: string;
  } | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyInternet, setBusyInternet] = useState(false);
  const [busySearxng, setBusySearxng] = useState(false);
  const [busySearch, setBusySearch] = useState(false);
  const [busyRoots, setBusyRoots] = useState(false);
  const [busyTool, setBusyTool] = useState<string | null>(null);

  const canQuery = settings.adapter === "http" && !settings.offline && backendSessionReady;

  const load = useCallback(async () => {
    if (!canQuery) return;
    setLoading(true);
    try {
      const [cat, inv, web, roots] = await Promise.all([
        fetchToolsCatalog(settings.endpoint),
        fetchToolInvocations(settings.endpoint, 25),
        fetchWebStatus(settings.endpoint),
        fetchAllowedRoots(settings.endpoint),
      ]);
      setTools(cat.tools);
      setKillSwitch(cat.kill_switch);
      setInvocations(inv.items);
      setWebStatus(web);
      setSearxngDraft(web.search.base_url ?? "");
      setAllowedRoots(roots.allowed_roots);
    } catch {
      /* backend offline o in riavvio */
    } finally {
      setLoading(false);
    }
  }, [canQuery, settings.endpoint]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleKillToggle() {
    if (!canQuery) return;
    try {
      if (killSwitch?.active) {
        const res = await resetGlobalKillSwitch(settings.endpoint);
        setKillSwitch(res);
        toast.success("Kill Switch disattivato: operazioni ripristinate.");
      } else {
        const res = await triggerGlobalKillSwitch(
          settings.endpoint,
          "Arresto di emergenza da pannello Sistema",
        );
        setKillSwitch(res);
        toast.error("Kill Switch attivo: agenti, tool, browser e ascolto fermati.");
      }
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore Kill Switch.");
    }
  }

  async function handleInternetToggle(enabled: boolean) {
    if (!canQuery) return;
    setBusyInternet(true);
    try {
      const next = await setInternetEnabled(settings.endpoint, enabled);
      setWebStatus(next);
      toast.success(
        enabled
          ? "Accesso a Internet controllato abilitato (ricerca HTTPS e fetch sicuri attivi)."
          : "Accesso a Internet disabilitato (browser isolato chiuso).",
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Impossibile aggiornare stato Internet.");
    } finally {
      setBusyInternet(false);
    }
  }

  async function handleSaveSearxng() {
    if (!canQuery) return;
    setBusySearxng(true);
    try {
      const search = await configureSearxngUrl(settings.endpoint, searxngDraft.trim());
      setWebStatus((prev) => (prev ? { ...prev, search } : prev));
      toast.success(
        searxngDraft.trim()
          ? "URL SearXNG salvato."
          : "SearXNG rimosso: verrà usato il fallback HTTPS diretto DuckDuckGo.",
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore salvataggio SearXNG.");
    } finally {
      setBusySearxng(false);
    }
  }

  async function handleRunSearch() {
    if (!canQuery || !searchQuery.trim()) return;
    setBusySearch(true);
    setSearchResult(null);
    try {
      const res = await runWebSearch(settings.endpoint, {
        query: searchQuery.trim(),
        limit: 6,
        language: "it",
      });
      setSearchResult(res);
      if (!res.ok) {
        toast.error(res.error ?? "Ricerca web bloccata o non riuscita.");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore durante la ricerca web.");
    } finally {
      setBusySearch(false);
    }
  }

  async function handleAddRoot() {
    const cleaned = newRoot.trim();
    if (!canQuery || !cleaned) return;
    setBusyRoots(true);
    try {
      const nextRoots = Array.from(new Set([...allowedRoots, cleaned]));
      const res = await updateAllowedRoots(settings.endpoint, nextRoots);
      setAllowedRoots(res.allowed_roots);
      setNewRoot("");
      toast.success("Cartella autorizzata aggiunta al Path Guard.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore aggiornamento cartelle.");
    } finally {
      setBusyRoots(false);
    }
  }

  async function handleRemoveRoot(target: string) {
    if (!canQuery) return;
    setBusyRoots(true);
    try {
      const nextRoots = allowedRoots.filter((item) => item !== target);
      const res = await updateAllowedRoots(settings.endpoint, nextRoots);
      setAllowedRoots(res.allowed_roots);
      toast.success("Cartella rimossa dalle autorizzazioni PC.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore rimozione cartella.");
    } finally {
      setBusyRoots(false);
    }
  }

  async function handleQuickToolTest(toolName: string) {
    if (!canQuery) return;
    setBusyTool(toolName);
    try {
      const res = await invokeTool(settings.endpoint, {
        tool_name: toolName,
        args: {},
        reason: "Test rapido sola lettura da pannello Sistema",
      });
      const preview =
        res.data !== undefined && res.data !== null
          ? JSON.stringify(res.data, null, 2).slice(0, 1200)
          : "";
      setToolTestOutput({
        tool: toolName,
        ok: res.ok,
        summary: res.ok ? res.summary : (res.error ?? res.status),
        preview,
      });
      if (res.ok) toast.success(`Test ${toolName} riuscito.`);
      else toast.error(res.error ?? `Test ${toolName} non riuscito.`);
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore invocazione tool.");
    } finally {
      setBusyTool(null);
    }
  }

  return (
    <Panel
      title="Strumenti, Web & Kill Switch"
      extra={
        canQuery ? (
          <div className="flex items-center gap-2">
            <button
              type="button"
              className={`button ${killSwitch?.active ? "primary" : "outlined"}`}
              onClick={() => void handleKillToggle()}
            >
              {killSwitch?.active ? <RotateCcw size={14} /> : <ShieldAlert size={14} />}
              {killSwitch?.active ? "Ripristina Kill Switch" : "Kill Switch globale"}
            </button>
            <button
              type="button"
              className="button outlined"
              onClick={() => void load()}
              disabled={loading}
            >
              <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna
            </button>
          </div>
        ) : undefined
      }
    >
      {!canQuery ? (
        <div className="empty-state">
          Collega il backend locale per consultare tool registrati, browser isolato e Kill Switch
          globale.
        </div>
      ) : (
        <div className="space-y-4">
          <div className="filters">
            <button
              className={`filter ${tab === "tools" ? "selected" : ""}`}
              onClick={() => setTab("tools")}
            >
              <Wrench size={13} className="mr-1 inline" /> Tool ({tools.length})
            </button>
            <button
              className={`filter ${tab === "web" ? "selected" : ""}`}
              onClick={() => setTab("web")}
            >
              <Globe size={13} className="mr-1 inline" /> Web & Browser isolato
            </button>
            <button
              className={`filter ${tab === "history" ? "selected" : ""}`}
              onClick={() => setTab("history")}
            >
              Invocazioni recenti ({invocations.length})
            </button>
          </div>

          {killSwitch?.active && (
            <div className="rounded-md border border-red-500/50 bg-red-500/10 p-3 text-xs">
              <strong>Kill Switch attivo</strong> —{" "}
              {killSwitch.reason ?? "Arresto di emergenza in corso"}. Nessun tool, agente o ascolto
              può essere avviato finché non ripristini manualmente.
            </div>
          )}

          {tab === "tools" && (
            <div className="space-y-4">
              <div className="space-y-2 rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <strong>Cartelle PC autorizzate (Path Guard)</strong>
                  <Badge tone={allowedRoots.length > 0 ? "success" : "amber"}>
                    {allowedRoots.length} {allowedRoots.length === 1 ? "cartella" : "cartelle"}
                  </Badge>
                </div>
                <p className="muted">
                  Aggiungi le cartelle locali (es. <code>C:\Users\TuoNome\Documents</code>) in cui
                  JARVIS può leggere o elencare file dalla chat. I percorsi fuori elenco restano
                  bloccati.
                </p>
                <div className="flex flex-wrap gap-2">
                  <input
                    type="text"
                    className="min-w-[220px] flex-1 rounded-md border border-border/70 bg-background px-2.5 py-1.5 text-xs"
                    placeholder="C:\Users\Nome\Documents"
                    value={newRoot}
                    onChange={(e) => setNewRoot(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        void handleAddRoot();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="button outlined"
                    onClick={() => void handleAddRoot()}
                    disabled={busyRoots || !newRoot.trim()}
                  >
                    <FolderPlus size={13} /> Aggiungi cartella
                  </button>
                </div>
                {allowedRoots.length > 0 ? (
                  <div className="space-y-1.5 pt-1">
                    {allowedRoots.map((root) => (
                      <div
                        key={root}
                        className="flex items-center justify-between gap-2 rounded border border-border/50 px-2 py-1"
                      >
                        <code className="truncate">{root}</code>
                        <button
                          type="button"
                          className="button outlined"
                          onClick={() => void handleRemoveRoot(root)}
                          disabled={busyRoots}
                          title="Rimuovi cartella autorizzata"
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="text-amber-400">
                    Nessuna cartella autorizzata: i tool file system risponderanno negando
                    l&apos;accesso finché non ne aggiungi almeno una.
                  </p>
                )}
              </div>

              {toolTestOutput && (
                <div className="space-y-1.5 rounded-md border border-border/60 bg-background/50 p-3 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <strong>
                      Esito test <code>{toolTestOutput.tool}</code>
                    </strong>
                    <div className="flex items-center gap-2">
                      <Badge tone={toolTestOutput.ok ? "success" : "danger"}>
                        {toolTestOutput.ok ? "OK" : "Errore"}
                      </Badge>
                      <button
                        type="button"
                        className="button outlined"
                        onClick={() => setToolTestOutput(null)}
                      >
                        Chiudi
                      </button>
                    </div>
                  </div>
                  <p className="muted">{toolTestOutput.summary}</p>
                  {toolTestOutput.preview && (
                    <pre className="max-h-44 overflow-auto rounded bg-background/80 p-2 text-[11px]">
                      {toolTestOutput.preview}
                    </pre>
                  )}
                </div>
              )}

              <div className="space-y-2">
                {tools.map((tool) => (
                  <div
                    key={tool.name}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 bg-background/40 p-2.5 text-xs"
                  >
                    <div>
                      <strong>{tool.name}</strong> <span className="muted">— {tool.title}</span>
                      <p className="muted mt-0.5">{tool.description}</p>
                      {!tool.availability.available && tool.availability.reason && (
                        <p className="mt-0.5 text-amber-400">{tool.availability.reason}</p>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5">
                      {QUICK_TEST_TOOLS.has(tool.name) && (
                        <button
                          type="button"
                          className="button outlined"
                          onClick={() => void handleQuickToolTest(tool.name)}
                          disabled={busyTool === tool.name || !tool.availability.available}
                        >
                          <Play size={12} /> {busyTool === tool.name ? "Test..." : "Test"}
                        </button>
                      )}
                      <Badge
                        tone={
                          tool.risk_level === "high"
                            ? "danger"
                            : tool.risk_level === "medium"
                              ? "amber"
                              : "default"
                        }
                      >
                        {tool.risk_level.toUpperCase()}
                      </Badge>
                      <Badge tone={tool.availability.available ? "success" : "amber"}>
                        {tool.availability.available ? "Disponibile" : "Non disp."}
                      </Badge>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {tab === "web" && webStatus && (
            <div className="space-y-3 text-xs">
              <div className="system-row">
                <div>
                  <strong>Accesso a Internet controllato</strong>
                  <p className="muted">
                    Consente ricerche HTTPS e lettura pagine dalla chat. Le azioni interattive sul
                    browser (click/fill/download) restano sempre HIGH con conferma UI.
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <Badge tone={webStatus.internet_enabled ? "amber" : "success"}>
                    {webStatus.internet_enabled ? "Abilitato" : "Spento"}
                  </Badge>
                  <Switch
                    checked={webStatus.internet_enabled}
                    disabled={busyInternet}
                    onCheckedChange={(checked) => void handleInternetToggle(checked)}
                    aria-label="Accesso a Internet controllato"
                  />
                </div>
              </div>

              <div className="space-y-2 rounded-md border border-border/60 bg-background/40 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <strong>Provider ricerca web ({webStatus.search.provider})</strong>
                  <Badge tone={webStatus.search.configured ? "success" : "default"}>
                    {webStatus.search.base_url
                      ? "SearXNG attivo"
                      : webStatus.search.direct_fallback_enabled
                        ? "Fallback DuckDuckGo HTTPS"
                        : "Non configurato"}
                  </Badge>
                </div>
                {webStatus.search.reason && <p className="muted">{webStatus.search.reason}</p>}
                <div className="flex flex-wrap gap-2">
                  <input
                    type="text"
                    className="min-w-[220px] flex-1 rounded-md border border-border/70 bg-background px-2.5 py-1.5 text-xs"
                    placeholder="URL SearXNG opzionale (es. http://127.0.0.1:8080) — vuoto = DuckDuckGo HTTPS"
                    value={searxngDraft}
                    onChange={(e) => setSearxngDraft(e.target.value)}
                  />
                  <button
                    type="button"
                    className="button outlined"
                    onClick={() => void handleSaveSearxng()}
                    disabled={busySearxng}
                  >
                    {busySearxng ? "Salvataggio..." : "Salva URL"}
                  </button>
                </div>
              </div>

              <div className="space-y-2 rounded-md border border-border/60 bg-background/40 p-3">
                <strong>Test ricerca web dal vivo</strong>
                <div className="flex flex-wrap gap-2">
                  <input
                    type="text"
                    className="min-w-[220px] flex-1 rounded-md border border-border/70 bg-background px-2.5 py-1.5 text-xs"
                    placeholder="Prova una query (es. meteo Roma oggi, novità Python)"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        void handleRunSearch();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="button outlined"
                    onClick={() => void handleRunSearch()}
                    disabled={busySearch || !searchQuery.trim()}
                  >
                    <Search size={13} /> {busySearch ? "Ricerca..." : "Cerca"}
                  </button>
                </div>
                {searchResult && (
                  <div className="space-y-1.5 pt-1">
                    {!searchResult.ok ? (
                      <p className="text-amber-400">
                        {searchResult.error ?? "Ricerca non riuscita."}
                      </p>
                    ) : searchResult.results.length === 0 ? (
                      <p className="muted">Nessun risultato restituito dal provider.</p>
                    ) : (
                      searchResult.results.map((item) => (
                        <div
                          key={`${item.url}-${item.title}`}
                          className="rounded border border-border/50 bg-background/50 p-2"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <a
                              href={item.url}
                              target="_blank"
                              rel="noreferrer noopener"
                              className="inline-flex items-center gap-1 font-medium underline-offset-2 hover:underline"
                            >
                              {item.title} <ExternalLink size={11} />
                            </a>
                            <Badge tone="amber">tainted</Badge>
                          </div>
                          {item.snippet && <p className="muted mt-1">{item.snippet}</p>}
                          <p className="muted mt-0.5 truncate text-[10px]">{item.url}</p>
                        </div>
                      ))
                    )}
                  </div>
                )}
              </div>

              <div className="system-row">
                <span>Browser isolato ({webStatus.browser.browser_kind ?? "non rilevato"})</span>
                <Badge tone={webStatus.browser.available ? "success" : "amber"}>
                  {webStatus.browser.available ? "Pronto" : "Non disponibile"}
                </Badge>
              </div>
              <p className="muted">
                Profilo dedicato: {webStatus.browser.profile_dir ?? "n/d"} (isolato dalle sessioni
                personali).
              </p>
              {webStatus.browser.reason && (
                <p className="text-amber-400">{webStatus.browser.reason}</p>
              )}
              {webStatus.browser.session_open && (
                <button
                  className="button outlined"
                  onClick={() => {
                    void closeIsolatedBrowser(settings.endpoint).then(() => {
                      toast.success("Browser isolato chiuso.");
                      void load();
                    });
                  }}
                >
                  Chiudi sessione browser
                </button>
              )}
            </div>
          )}

          {tab === "history" && (
            <div className="space-y-2 text-xs">
              {invocations.length === 0 ? (
                <p className="muted">Nessuna invocazione tool registrata in operations.db.</p>
              ) : (
                invocations.map((inv) => (
                  <div
                    key={inv.id}
                    className="rounded-md border border-border/60 bg-background/40 p-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <strong>
                        {inv.tool_name} <span className="muted">({inv.agent_id})</span>
                      </strong>
                      <div className="flex items-center gap-1.5">
                        <Badge
                          tone={
                            inv.status === "succeeded"
                              ? "success"
                              : inv.status === "awaiting_approval"
                                ? "amber"
                                : "danger"
                          }
                        >
                          {inv.status}
                        </Badge>
                        {inv.tainted && <Badge tone="amber">tainted</Badge>}
                      </div>
                    </div>
                    {inv.output_summary && <p className="muted mt-1">{inv.output_summary}</p>}
                    {inv.error && <p className="connection-result mt-1">{inv.error}</p>}
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      )}
    </Panel>
  );
}
