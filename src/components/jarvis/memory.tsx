import { useState } from "react";
import { Plus, Search, Pencil, Trash2, BrainCircuit, Eye } from "lucide-react";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import type { Memory, Category } from "@/lib/jarvis/contracts";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectItem,
} from "@/components/ui/select";
import { PageHeading, DemoNotice, Badge, date } from "./shared";
const categories: Category[] = ["Working", "Episodic", "Semantic", "Procedural"];
export function MemoryPage() {
  const { memories, setMemories } = useJarvis();
  const search = useSearch({ from: "/memoria" });
  const navigate = useNavigate({ from: "/memoria" });
  const q = search.q ?? "";
  const category = search.category ?? "Tutte";
  const [editing, setEditing] = useState<Memory | null>(null);
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<Memory | null>(null);
  const [remove, setRemove] = useState<Memory | null>(null);
  function edit(memory: Memory | null) {
    setEditing(memory);
    setOpen(true);
  }
  const filtered = memories.filter(
    (m) =>
      (category === "Tutte" || m.category === category) &&
      `${m.title} ${m.content}`.toLowerCase().includes(q.toLowerCase()),
  );
  return (
    <div className="page">
      <PageHeading
        eyebrow="IL CONTESTO PRENDE FORMA"
        title="Memoria"
        description="Conoscenze, esperienze e procedure. Organizza ciò che conta."
        action={
          <button className="button primary" onClick={() => edit(null)}>
            <Plus size={15} /> Nuova memoria
          </button>
        }
      />
      <DemoNotice />
      <div className="toolbar">
        <div className="search-input">
          <Search size={16} />
          <input
            className="input"
            aria-label="Cerca nella memoria"
            placeholder="Cerca nella memoria…"
            value={q}
            onChange={(e) =>
              navigate({ to: ".", search: (prev) => ({ ...prev, q: e.target.value }) })
            }
          />
        </div>
        <span className="muted">{filtered.length} memorie · demo</span>
      </div>
      <div className="filters">
        {["Tutte", ...categories].map((c) => (
          <button
            className={`filter ${category === c ? "selected" : ""}`}
            key={c}
            onClick={() => navigate({ to: ".", search: (prev) => ({ ...prev, category: c }) })}
          >
            {c === "Tutte" ? "Tutte le memorie" : `${c} Memory`}
          </button>
        ))}
      </div>
      <div className="content-grid">
        {filtered.map((m) => (
          <article className="panel content-card" key={m.id}>
            <div className="card-top">
              <Badge tone="cyan">{m.category} Memory</Badge>
              <Badge>DIMOSTRATIVA</Badge>
            </div>
            <h3>{m.title}</h3>
            <p>{m.content}</p>
            <div className="card-bottom">
              <span>
                {date(m.modified)}
                <br />
                {m.source}
              </span>
              <div className="card-actions">
                <button aria-label={`Dettagli ${m.title}`} onClick={() => setDetail(m)}>
                  <Eye size={15} />
                </button>
                <button aria-label={`Modifica ${m.title}`} onClick={() => edit(m)}>
                  <Pencil size={15} />
                </button>
                <button aria-label={`Elimina ${m.title}`} onClick={() => setRemove(m)}>
                  <Trash2 size={15} />
                </button>
              </div>
            </div>
          </article>
        ))}
      </div>
      {!filtered.length && (
        <div className="empty-state">
          <BrainCircuit size={28} className="mx-auto" />
          <p>Nessuna memoria trovata. Prova un’altra ricerca o crea una memoria.</p>
        </div>
      )}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogTitle>{editing ? "Modifica memoria" : "Nuova memoria"}</DialogTitle>
          <DialogDescription>
            Memoria dimostrativa conservata soltanto nella sessione.
          </DialogDescription>
          <MemoryForm
            key={editing?.id ?? "new"}
            memory={editing}
            onCancel={() => setOpen(false)}
            onSave={(value) => {
              setMemories((prev) =>
                editing ? prev.map((m) => (m.id === editing.id ? value : m)) : [value, ...prev],
              );
              setOpen(false);
              toast.success("Memoria salvata nella sessione demo.");
            }}
          />
        </DialogContent>
      </Dialog>
      <Dialog open={!!detail} onOpenChange={() => setDetail(null)}>
        <DialogContent>
          <DialogTitle>{detail?.title}</DialogTitle>
          <DialogDescription>Dettaglio della memoria dimostrativa</DialogDescription>
          <Badge tone="cyan">{detail?.category} Memory</Badge>
          <p className="muted">{detail?.content}</p>
          <p className="muted">
            Fonte: {detail?.source}
            <br />
            Creazione: {detail && date(detail.created)}
            <br />
            Modifica: {detail && date(detail.modified)}
          </p>
        </DialogContent>
      </Dialog>
      <Dialog open={!!remove} onOpenChange={() => setRemove(null)}>
        <DialogContent>
          <DialogTitle>Eliminare questa memoria?</DialogTitle>
          <DialogDescription>
            “{remove?.title}” verrà rimossa dalla sessione. Questa operazione non può essere
            annullata.
          </DialogDescription>
          <div className="dialog-actions">
            <button className="button" onClick={() => setRemove(null)}>
              Mantieni memoria
            </button>
            <button
              className="button primary"
              onClick={() => {
                setMemories((prev) => prev.filter((m) => m.id !== remove?.id));
                setRemove(null);
                toast.success("Memoria eliminata.");
              }}
            >
              Conferma eliminazione
            </button>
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
  memory: Memory | null;
  onSave: (m: Memory) => void;
  onCancel: () => void;
}) {
  const [category, setCategory] = useState<Category>(memory?.category ?? "Working");
  return (
    <form
      className="form-fields"
      onSubmit={(e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        const title = String(data.get("title") ?? "").trim(),
          content = String(data.get("content") ?? "").trim();
        if (!title || !content) {
          toast.error("Inserisci titolo e contenuto.");
          return;
        }
        const now = new Date().toISOString();
        onSave({
          id: memory?.id ?? crypto.randomUUID(),
          title,
          content,
          category,
          source:
            String(data.get("source") ?? "Inserimento manuale demo").trim() ||
            "Inserimento manuale demo",
          created: memory?.created ?? now,
          modified: now,
        });
      }}
    >
      <label>
        Titolo
        <input
          className="input"
          name="title"
          defaultValue={memory?.title ?? ""}
          required
          maxLength={140}
        />
      </label>
      <label>
        Categoria
        <Select
          value={category}
          onValueChange={(v) => {
            if (categories.includes(v as Category)) setCategory(v as Category);
          }}
        >
          <SelectTrigger aria-label="Categoria memoria">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {categories.map((c) => (
              <SelectItem key={c} value={c}>
                {c} Memory
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </label>
      <label>
        Contenuto
        <textarea
          className="input"
          name="content"
          required
          defaultValue={memory?.content ?? ""}
          maxLength={10000}
        />
      </label>
      <label>
        Fonte
        <input
          className="input"
          name="source"
          defaultValue={memory?.source ?? "Inserimento manuale demo"}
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
