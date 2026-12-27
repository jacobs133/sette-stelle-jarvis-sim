import { useEffect, useRef, useState } from "react";
import { Plus, Send, Copy, Mic, MicOff, Square, MessageSquare, Volume2 } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import { PageHeading, DemoNotice, Badge, date } from "./shared";
import { JarvisCore } from "./core";

export function ChatPage() {
  const {
    conversations,
    setConversations,
    activeConversation,
    setActiveConversation,
    activeChatIds,
    chatErrors,
    clearChatError,
    sendChatMessage,
    stopChatStream,
    voice,
    settings,
    core,
    backendStatus,
  } = useJarvis();
  const [input, setInput] = useState("");
  const bottom = useRef<HTMLDivElement>(null);
  const conversation = conversations.find((c) => c.id === activeConversation) ?? conversations[0];
  const currentId = conversation?.id ?? "";
  const busy = currentId ? activeChatIds.includes(currentId) : false;
  const error = currentId ? (chatErrors[currentId] ?? "") : "";

  // Nota: NESSUN abort all'unmount. Streaming chat, Wake Word, STT e TTS vivono nel runtime globale
  // (JarvisProvider) e continuano regolarmente anche quando l'utente cambia pagina.
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "instant", block: "nearest" });
  }, [conversation?.messages]);

  function fresh() {
    const id = crypto.randomUUID();
    setConversations((prev) => [{ id, title: "Nuova conversazione", messages: [] }, ...prev]);
    setActiveConversation(id);
    setInput("");
  }

  async function send(text = input) {
    if (busy || !text.trim() || !conversation) return;
    setInput("");
    await sendChatMessage(text, conversation.id);
  }

  async function handleMicClick() {
    if (busy && currentId) {
      stopChatStream(currentId);
    }
    if (currentId) clearChatError(currentId);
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
                  ? "In attesa della wake word «Jarvis» (CPU locale · attiva in tutte le pagine)"
                  : voice.wakeWordStatus && !voice.wakeWordStatus.available
                    ? "Wake Word non ancora pronta (verifica modello nelle Impostazioni) · Push-to-Talk attivo"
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
        description="Idee, domande, controllo PC e ricerche. Continua a elaborare anche se cambi pagina."
      />
      {settings.adapter === "demo" && <DemoNotice />}
      <div className="chat-layout">
        <aside className="panel conversation-list">
          <button
            className="button outlined full-width"
            onClick={fresh}
            disabled={voice.voiceState === "listening"}
          >
            <Plus size={15} /> Nuova conversazione
          </button>
          {conversations.map((c) => {
            const cBusy = activeChatIds.includes(c.id);
            return (
              <button
                key={c.id}
                className={`conversation-item ${c.id === activeConversation ? "active" : ""}`}
                onClick={() => {
                  setActiveConversation(c.id);
                  clearChatError(c.id);
                  voice.clearVoiceError();
                }}
              >
                <MessageSquare size={13} className="inline mr-2" />
                {c.title}
                {cBusy && <span className="ml-2 text-[10px] text-cyan-400">●</span>}
              </button>
            );
          })}
        </aside>
        <section className="panel chat-workspace">
          <div className="chat-top">
            <span className="status-dot" />
            <strong>{conversation?.title}</strong>
            <div className="flex items-center gap-2">
              {voice.voiceState !== "idle" && (
                <Badge tone={voiceBadgeTone}>{voice.voiceLabel}</Badge>
              )}
              {busy && <Badge tone="success">Elaborazione in background</Badge>}
              <Badge tone={badgeTone}>{badgeLabel}</Badge>
            </div>
          </div>
          <div className="messages">
            {!conversation?.messages.length ? (
              <div className="chat-empty">
                <JarvisCore small state={core} />
                <h2>Da dove cominciamo?</h2>
                <p>
                  Scrivi un messaggio, chiedi di aprire un&apos;app Windows o premi il microfono per
                  parlare localmente con JARVIS.
                </p>
                <div className="suggestions">
                  {[
                    "Esploriamo JARVIS",
                    "Quali applicazioni sono aperte?",
                    "Mostrami stato RAM e CPU",
                  ].map((s) => (
                    <button className="filter" key={s} onClick={() => void send(s)}>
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
                    if (currentId) stopChatStream(currentId);
                    if (voice.isVoiceActive) {
                      void voice.interrupt();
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
