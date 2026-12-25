import { describe, expect, it } from "vitest";
import {
  SentenceStreamSplitter,
  downsampleTo16kPcmS16Le,
  stripMarkdownForSpeech,
} from "@/lib/jarvis/voice-audio";

describe("stripMarkdownForSpeech", () => {
  it("rimuove markdown e sostituisce i blocchi di codice con un annuncio naturale", () => {
    const input = "**Ciao**! Ecco un `esempio`:\n```python\nprint('hi')\n```\nFine.";
    const cleaned = stripMarkdownForSpeech(input);
    expect(cleaned).not.toContain("**");
    expect(cleaned).not.toContain("```");
    expect(cleaned).toContain("Ciao");
    expect(cleaned).toContain("esempio");
    expect(cleaned).toContain("blocco di codice");
  });
});

describe("SentenceStreamSplitter", () => {
  it("emette progressivamente le frasi man mano che arrivano i token dello stream", () => {
    const splitter = new SentenceStreamSplitter();
    expect(splitter.push("Ciao, sono pronto ad ")).toEqual([]);
    const first = splitter.push("aiutarti oggi. Ecco ");
    expect(first).toEqual(["Ciao, sono pronto ad aiutarti oggi."]);
    const second = splitter.push("la seconda frase!\nTerza");
    expect(second).toEqual(["Ecco la seconda frase!"]);
    expect(splitter.flush()).toEqual(["Terza"]);
  });

  it("salta il contenuto interno dei blocchi di codice", () => {
    const splitter = new SentenceStreamSplitter();
    const out = [
      ...splitter.push("Ecco il codice per te. ```ts\nconst x = 1; const y = 2;\n``` "),
      ...splitter.push("Dimmi se funziona."),
      ...splitter.flush(),
    ];
    expect(out.some((s) => s.includes("const x"))).toBe(false);
    expect(out.some((s) => s.includes("blocco di codice"))).toBe(true);
    expect(out.some((s) => s.includes("Dimmi se funziona"))).toBe(true);
  });
});

describe("downsampleTo16kPcmS16Le", () => {
  it("converte Float32 48kHz in PCM signed 16-bit LE 16kHz", () => {
    const chunk = new Float32Array(4800);
    chunk.fill(0.5);
    const pcm = downsampleTo16kPcmS16Le([chunk], 48000, 16000);
    expect(pcm.byteLength).toBe(1600 * 2);
    const view = new DataView(pcm);
    const sample = view.getInt16(0, true);
    expect(sample).toBeGreaterThan(16000);
    expect(sample).toBeLessThan(17000);
  });
});
