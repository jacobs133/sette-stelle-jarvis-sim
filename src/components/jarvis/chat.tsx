import { useEffect, useRef, useState } from "react";
import { Plus, Send, Copy, Mic, MicOff, Square, MessageSquare, Volume2 } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { toast } from "sonner";
import { useJarvis, type Message } from "@/lib/jarvis/store";
import { MockAdapter, HttpAdapter } from "@/lib/jarvis/api";
import { useVoiceAssistant } from "@/hooks/use-voice-assistant";
import { PageHeading, DemoNotice, Badge, date } from "./shared";
import { JarvisCore } from "./core";

export function ChatPage() {
  const {
    conversations,
    setConversations,
    activeConversation,
    setActiveConversation,
    settings,
    setCore,
    core,
    backendStatus,
  } = useJarvis();
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const controller = useRef<AbortController | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const conversation = conversations.find((c) => c.id === activeConversation) ?? conversations[0];
  const conversationRef = useRef(conversation);
  conversationRef.current = conversation;

  function update(id: string, message: Message) {
    setConversations((prev) =>
      prev.map((c) =>
        c.id === id
          ? {
              ...c,
              messages: c.messages.some((m) => m.id === message.id)
                ? c.messages.map((m) => (m.id === message.id ? message : m))
                : [...c.messages, message],
            }
          : c,
      ),
    );
  }

  const voice = useVoiceAssistant(settings, {
    getConversationContext: () => {
      const current = conversationRef.current;
      if (!current) return null;
      const allMessages = current.messages.filter((m) => m.content.trim().length > 0);
      const selected =
        settings.chatHistoryWindow > 0
          ? allMessages.slice(-settings.chatHistoryWindow)
          : allMessages;
      return {
        conversationId: current.id,
        history: selected.map((m) => ({ role: m.role, content: m.content })),
      };
    },
    onUserTranscript: (conversationId, text) => {
      setConversations((prev) =>
        prev.map((c) =>
          c.id === conversationId && c.messages.length === 0
            ? { ...c, title: text.slice(0, 35) }
            : c,
        ),
      );
      update(conversationId, {
        id: crypto.randomUUID(),
        role: "user",
        content: text,
        time: new Date().toISOString(),
      });
    },
    onAssistantStart: (conversationId, messageId) => {
      update(conversationId, {
        id: messageId,
        role: "assistant",
        content: "",
        time: new Date().toISOString(),
      });
    },
    onAssistantUpdate: (conversationId, messageId, content) => {
      setConversations((prev) =>
        prev.map((c) =>
          c.id === conversationId
            ? {
                ...c,
                messages: c.messages.map((m) => (m.id === messageId ? { ...m, content } : m)),
              }
            : c,
        ),
      );
    },
    onAssistantMeta: (conversationId, messageId, modelMeta) => {
      setConversations((prev) =>
        prev.map((c) =>
          c.id === conversationId
            ? {
                ...c,
                messages: c.messages.map((m) => (m.id === messageId ? { ...m, modelMeta } : m)),
              }
            : c,
        ),
      );
    },
    onCoreState: setCore,
  });

  useEffect(
    () => () => {
      controller.current?.abort();
      setCore("inattivo");
    },
    [setCore],
  );
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "instant", block: "nearest" });
  }, [conversation?.messages]);

  function fresh() {
    controller.current?.abort();
    void voice.interrupt();
    const id = crypto.randomUUID();
    setConversations((prev) => [{ id, title: "Nuova conversazione", messages: [] }, ...prev]);
    setActiveConversation(id);
    setInput("");
    setError("");
  }

  async function send(text = input) {
    if (busy || !text.trim() || !conversation) return;
    if (voice.isVoiceActive) {
      await voice.interrupt();
    }
    const content = text.trim();
    const id = conversation.id;
    const nonEmpty = conversation.messages.filter((m) => m.content.trim().length > 0);
    const selectedHistory =
      settings.chatHistoryWindow > 0 ? nonEmpty.slice(-settings.chatHistoryWindow) : nonEmpty;
    const history = selectedHistory.map((m) => ({ role: m.role, content: m.content }));
    const abort = new AbortController();
    controller.current = abort;
    setBusy(true);
    setError("");
    setInput("");
    setCore("elaborazione");
    setConversations((prev) =>
      prev.map((c) =>
        c.id === id && c.messages.length === 0 ? { ...c, title: content.slice(0, 35) } : c,
      ),
    );
    update(id, { id: crypto.randomUUID(), role: "user", content, time: new Date().toISOString() });
    const reply: Message = {
      id: crypto.randomUUID(),
      role: "assistant",
      content: "",
      time: new Date().toISOString(),
    };
    update(id, reply);
    try {
      if (settings.adapter === "http" && settings.offline)
        throw new Error(
          "Disattiva la modalità offline e autorizza la connessione nelle Impostazioni.",
        );
      const adapter =
        settings.adapter === "demo" ? new MockAdapter() : new HttpAdapter(settings.endpoint);
      for await (const chunk of adapter.stream(content, abort.signal, {
        conversationId: id,
        history,
        inputMode: "text",
        temperature: settings.temperature,
        numCtx: settings.context,
        onMeta: (modelMeta) => {
          reply.modelMeta = modelMeta;
          update(id, { ...reply });
        },
      })) {
        reply.content += chunk;
        setCore("conversazione");
        update(id, { ...reply });
      }
      if (abort.signal.aborted && !reply.content)
        update(id, { ...reply, content: "Generazione interrotta." });
      setCore("inattivo");
    } catch (e) {
      if (!abort.signal.aborted) {
        const message = e instanceof Error ? e.message : "Connessione non disponibile.";
        setError(message);
        update(id, {
          ...reply,
          content: "Nessuna risposta ricevuta. Verifica la connessione al backend locale.",
        });
        setCore("errore");
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleMicClick() {
    if (busy) {
      controller.current?.abort();
      setBusy(false);
    }
    setError("");
    voice.clearVoiceError();
    await voice.togglePushToTalk();
  }

  const badgeTone =
    settings.adapter === "demo"
      ? "amber"
      : backendStatus.status === "model_ready"
        ? "success"
        : "amber";
  const badgeLabel =
    settings.adapter === "demo"
      ? "MOCK ADAPTER · DEMO"
      : backendStatus.status === "model_ready"
        ? `BACKEND LOCALE · ${backendStatus.model ?? "PRONTO"}`
        : backendStatus.status === "model_missing"
          ? "MODELLO MANCANTE"
          : backendStatus.status === "ollama_unreachable"
            ? "OLLAMA NON RAGGIUNGIBILE"
            : "BACKEND LOCALE · NON VERIFICATO";

  const voiceBadgeTone =
    voice.voiceState === "error"
      ? "amber"
      : voice.voiceState === "listening" || voice.voiceState === "speaking"
        ? "success"
        : "muted";

  const voiceHint =
    voice.voiceState === "listening"
      ? voice.followUpActive
        ? "Conversazione continua · parla senza ripetere «Jarvis»"
        : "Parla ora · premi di nuovo il microfono per inviare"
      : voice.voiceState === "speaking"
        ? "Premi il microfono per interrompere subito e fare una nuova domanda"
        : voice.voiceState === "processing"
          ? "Elaborazione locale in corso · premi il microfono per interrompere"
          : voice.voiceState === "interrupted"
            ? "Turno vocale interrotto · premi il microfono per riparlare"
            : settings.adapter === "http" && !settings.offline
              ? settings.voiceMode === "wake_word"
                ? voice.wakeListeningActive
                  ? "In attesa della wake word «Jarvis» (CPU locale) · Push-to-Talk sempre pronto"
                  : voice.wakeWordStatus && !voice.wakeWordStatus.available
                    ? "Wake Word non ancora pronta (scarica il modello nelle Impostazioni) · Push-to-Talk attivo"
                    : "Modalità Wake Word «Jarvis» · Push-to-Talk sempre disponibile"
                : settings.voiceMode === "continuous"
                  ? "Conversazione continua · premi il microfono per iniziare"
                  : "Push-to-Talk locale · Invio per scrivere, ⇧ Invio per andare a capo"
              : "Attiva backend locale nelle Impostazioni per il microfono";

  const activeError = voice.voiceError || error;

  return (
    <div className="page">
      <PageHeading
        eyebrow="UNO SPAZIO PER PENSARE"
        title="Conversazione"
        description="Idee, domande e codice. La tua linea diretta con JARVIS."
      />
      {settings.adapter === "demo" && <DemoNotice />}
      <div className="chat-layout">
        <aside className="panel conversation-list">
          <button
            className="button outlined full-width"
            onClick={fresh}
            disabled={busy || voice.voiceState === "listening"}
          >
            <Plus size={15} /> Nuova conversazione
          </button>
          {conversations.map((c) => (
            <button
              key={c.id}
              className={`conversation-item ${c.id === activeConversation ? "active" : ""}`}
              disabled={busy}
              onClick={() => {
                if (voice.isVoiceActive) void voice.interrupt();
                setActiveConversation(c.id);
                setError("");
                voice.clearVoiceError();
              }}
            >
              <MessageSquare size={13} className="inline mr-2" />
              {c.title}
            </button>
          ))}
        </aside>
        <section className="panel chat-workspace">
          <div className="chat-top">
            <span className="status-dot" />
            <strong>{conversation?.title}</strong>
            <div className="flex items-center gap-2">
              {voice.voiceState !== "idle" && (
                <Badge tone={voiceBadgeTone}>{voice.voiceLabel}</Badge>
              )}
              <Badge tone={badgeTone}>{badgeLabel}</Badge>
            </div>
          </div>
          <div className="messages">
            {!conversation?.messages.length ? (
              <div className="chat-empty">
                <JarvisCore small state={core} />
                <h2>Da dove cominciamo?</h2>
                <p>
                  Scrivi un messaggio o premi il microfono per parlare localmente con JARVIS. Puoi
                  interrompere la risposta vocale in qualsiasi momento.
                </p>
                <div className="suggestions">
                  {["Esploriamo JARVIS", "Mostrami un esempio di codice"].map((s) => (
                    <button className="filter" key={s} onClick={() => send(s)}>
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              conversation.messages.map((m) => (
                <article className={`message ${m.role}`} key={m.id}>
                  <div className="message-meta">
                    <strong>{m.role === "user" ? "Tu" : "JARVIS"}</strong>
                    {m.role === "assistant" && m.modelMeta && (
                      <span
                        className={`text-[11px] ${
                          m.modelMeta.fallbackUsed ? "text-amber-400" : "opacity-75"
                        }`}
                        title={[
                          m.modelMeta.taskLabel ? `Task: ${m.modelMeta.taskLabel}` : null,
                          m.modelMeta.reason ?? null,
                          m.modelMeta.fallbackUsed ? "Fallback automatico attivato" : null,
                          settings.chatShowMemoryHint && (m.modelMeta.memoryCount ?? 0) > 0
                            ? "Memoria personale locale applicata"
                            : null,
                          m.modelMeta.contextMode === "chunked"
                            ? `Messaggio archiviato integralmente, elaborato a segmenti (${m.modelMeta.chunksSent ?? "?"}/${m.modelMeta.chunksTotal ?? "?"} inviati al modello).`
                            : null,
                        ]
                          .filter(Boolean)
                          .join(" — ")}
                      >
                        {m.modelMeta.model}
                        {m.modelMeta.routerMode ? ` · ${m.modelMeta.routerMode.toUpperCase()}` : ""}
                        {m.modelMeta.fallbackUsed ? " · fallback" : ""}
                        {settings.chatShowMemoryHint && (m.modelMeta.memoryCount ?? 0) > 0
                          ? ` · ${
                              m.modelMeta.memoryCount === 1
                                ? "1 ricordo"
                                : `${m.modelMeta.memoryCount} ricordi`
                            }`
                          : ""}
                        {m.modelMeta.contextMode === "chunked"
                          ? ` · archiviato integralmente, elaborato a segmenti (${m.modelMeta.chunksSent ?? "?"}/${m.modelMeta.chunksTotal ?? "?"})`
                          : ""}
                      </span>
                    )}
                    <span>{date(m.time)}</span>
                    <button
                      className="icon-button"
                      aria-label={`Copia messaggio ${m.role === "user" ? "utente" : "JARVIS"}`}
                      onClick={async () => {
                        try {
                          await navigator.clipboard.writeText(m.content);
                          toast.success("Messaggio copiato.");
                        } catch {
                          toast.error("Copia non disponibile in questo browser.");
                        }
                      }}
                    >
                      <Copy size={13} />
                    </button>
                  </div>
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>
                    {m.content || "Preparazione della risposta…"}
                  </ReactMarkdown>
                </article>
              ))
            )}
            <div ref={bottom} />
          </div>
          {activeError && (
            <p className="demo-notice" role="alert">
              {activeError}
            </p>
          )}
          <form
            className="chat-composer"
            onSubmit={(e) => {
              e.preventDefault();
              void send();
            }}
          >
            <textarea
              className="input"
              aria-label="Messaggio a JARVIS"
              placeholder="Scrivi un messaggio a JARVIS…"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void send();
                }
              }}
            />
            {input.length > 5000 && (
              <p className="muted text-[11px]" role="status">
                {input.length.toLocaleString("it-IT")} caratteri — verrà archiviato integralmente
                (eventuale elaborazione a segmenti per la finestra del modello).
              </p>
            )}
            <div className="composer-actions">
              <div className="flex items-center gap-2">
                <button
                  className={`icon-button ${
                    voice.voiceState === "listening"
                      ? "text-cyan-300 ring-2 ring-cyan-400/60"
                      : voice.voiceState === "speaking"
                        ? "text-emerald-300 ring-2 ring-emerald-400/60"
                        : voice.voiceState === "error"
                          ? "text-amber-300"
                          : ""
                  }`}
                  type="button"
                  aria-label={
                    voice.voiceState === "listening"
                      ? "Ferma ascolto e invia"
                      : voice.voiceState === "speaking" || voice.voiceState === "processing"
                        ? "Interrompi JARVIS e parla"
                        : "Avvia dettatura vocale locale"
                  }
                  title={voice.voiceLabel}
                  onClick={() => void handleMicClick()}
                >
                  {voice.voiceState === "listening" ? (
                    <Mic size={17} />
                  ) : voice.voiceState === "speaking" ? (
                    <Volume2 size={17} />
                  ) : settings.adapter === "http" && !settings.offline ? (
                    <Mic size={17} />
                  ) : (
                    <MicOff size={17} />
                  )}
                </button>
                {voice.voiceState === "listening" && (
                  <span
                    aria-hidden="true"
                    className="inline-block h-2 w-14 overflow-hidden rounded-full bg-white/10"
                  >
                    <span
                      className="block h-full bg-cyan-400 transition-all duration-75"
                      style={{ width: `${Math.max(8, Math.round(voice.micLevel * 100))}%` }}
                    />
                  </span>
                )}
                <span>{voiceHint}</span>
              </div>
              {busy || voice.isVoiceActive ? (
                <button
                  className="button outlined"
                  type="button"
                  onClick={() => {
                    controller.current?.abort();
                    setBusy(false);
                    if (voice.isVoiceActive) {
                      void voice.interrupt();
                    } else {
                      setCore("inattivo");
                    }
                  }}
                >
                  <Square size={13} /> Interrompi
                </button>
              ) : (
                <button className="button primary" disabled={!input.trim()} type="submit">
                  Invia <Send size={14} />
                </button>
              )}
            </div>
          </form>
        </section>
      </div>
    </div>
  );
}
