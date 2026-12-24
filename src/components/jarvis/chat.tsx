import { useEffect, useRef, useState } from "react";
import { Plus, Send, Copy, MicOff, Square, MessageSquare } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { toast } from "sonner";
import { useJarvis, type Message } from "@/lib/jarvis/store";
import { MockAdapter, HttpAdapter } from "@/lib/jarvis/api";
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
    const id = crypto.randomUUID();
    setConversations((prev) => [{ id, title: "Nuova conversazione", messages: [] }, ...prev]);
    setActiveConversation(id);
    setInput("");
    setError("");
  }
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
  async function send(text = input) {
    if (busy || !text.trim() || !conversation) return;
    const content = text.trim();
    const id = conversation.id;
    const history = conversation.messages
      .filter((m) => m.content.trim().length > 0)
      .slice(-30)
      .map((m) => ({ role: m.role, content: m.content }));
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
          <button className="button outlined full-width" onClick={fresh} disabled={busy}>
            <Plus size={15} /> Nuova conversazione
          </button>
          {conversations.map((c) => (
            <button
              key={c.id}
              className={`conversation-item ${c.id === activeConversation ? "active" : ""}`}
              disabled={busy}
              onClick={() => {
                setActiveConversation(c.id);
                setError("");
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
            <Badge tone={badgeTone}>{badgeLabel}</Badge>
          </div>
          <div className="messages">
            {!conversation?.messages.length ? (
              <div className="chat-empty">
                <JarvisCore small state={core} />
                <h2>Da dove cominciamo?</h2>
                <p>
                  Questa conversazione è uno spazio dimostrativo. Le risposte AI reali saranno
                  disponibili collegando il tuo modello locale.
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
          {error && (
            <p className="demo-notice" role="alert">
              {error}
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
              maxLength={10000}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void send();
                }
              }}
            />
            <div className="composer-actions">
              <div>
                <button
                  className="icon-button"
                  type="button"
                  aria-label="Voce non disponibile"
                  onClick={() =>
                    toast.info(
                      "La voce richiede un motore locale: integrazione non ancora implementata.",
                    )
                  }
                >
                  <MicOff size={17} />
                </button>
                <span>Voce non collegata · Invio per inviare, ⇧ Invio per andare a capo</span>
              </div>
              {busy ? (
                <button
                  className="button outlined"
                  type="button"
                  onClick={() => {
                    controller.current?.abort();
                    setCore("inattivo");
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
