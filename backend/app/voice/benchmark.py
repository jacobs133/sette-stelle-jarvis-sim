"""Harness locale di valutazione STT italiano (JARVIS v0.5.1).

Garanzie di onestà:
- Calcola WER (Word Error Rate) e CER (Character Error Rate) reali su coppie
  (riferimento, ipotesi) fornite localmente dall'utente o da test riproducibili.
- Non inventa punteggi, latenze o benchmark quando pacchetti o campioni audio mancano:
  riporta esplicitamente lo stato reale di disponibilità locale.
"""

from __future__ import annotations

import importlib.util
import re
from dataclasses import dataclass
from typing import Any

_NORMALIZE_RE = re.compile(r"[^\w\sàèéìòù]", re.UNICODE)


def normalize_transcript(text: str) -> str:
    """Normalizza punteggiatura e maiuscole mantenendo le vocali accentate italiane."""
    cleaned = _NORMALIZE_RE.sub(" ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _levenshtein(seq_a: list[str] | str, seq_b: list[str] | str) -> int:
    len_a = len(seq_a)
    len_b = len(seq_b)
    if len_a == 0:
        return len_b
    if len_b == 0:
        return len_a
    prev = list(range(len_b + 1))
    for i in range(1, len_a + 1):
        curr = [i] + [0] * len_b
        item_a = seq_a[i - 1]
        for j in range(1, len_b + 1):
            cost = 0 if item_a == seq_b[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[len_b]


def compute_wer(reference: str, hypothesis: str) -> float:
    """Word Error Rate reale su trascrizione italiana normalizzata (0.0 = perfetto)."""
    ref_words = normalize_transcript(reference).split()
    hyp_words = normalize_transcript(hypothesis).split()
    if not ref_words:
        return 0.0 if not hyp_words else 1.0
    return round(_levenshtein(ref_words, hyp_words) / len(ref_words), 4)


def compute_cer(reference: str, hypothesis: str) -> float:
    """Character Error Rate reale su trascrizione italiana normalizzata (0.0 = perfetto)."""
    ref_chars = normalize_transcript(reference)
    hyp_chars = normalize_transcript(hypothesis)
    if not ref_chars:
        return 0.0 if not hyp_chars else 1.0
    return round(_levenshtein(ref_chars, hyp_chars) / len(ref_chars), 4)


def evaluate_transcript_pairs(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """Valuta un insieme di coppie (riferimento, ipotesi) senza dati simulati."""
    if not pairs:
        return {"sample_count": 0, "avg_wer": None, "avg_cer": None, "samples": []}
    samples: list[dict[str, Any]] = []
    wer_sum = 0.0
    cer_sum = 0.0
    for ref, hyp in pairs:
        w = compute_wer(ref, hyp)
        c = compute_cer(ref, hyp)
        wer_sum += w
        cer_sum += c
        samples.append({"reference": ref, "hypothesis": hyp, "wer": w, "cer": c})
    count = len(samples)
    return {
        "sample_count": count,
        "avg_wer": round(wer_sum / count, 4),
        "avg_cer": round(cer_sum / count, 4),
        "samples": samples,
    }


@dataclass(frozen=True, slots=True)
class SttCandidateSpec:
    candidate_id: str
    display_name: str
    package_name: str
    italian_support: str
    notes: str


STT_CANDIDATES: tuple[SttCandidateSpec, ...] = (
    SttCandidateSpec(
        candidate_id="faster_whisper",
        display_name="Faster-Whisper (CTranslate2)",
        package_name="faster_whisper",
        italian_support="Nativo multilingua (it ottimale su medium/large-v3-turbo)",
        notes="Provider principale attuale; ottimo equilibrio su RTX 4090.",
    ),
    SttCandidateSpec(
        candidate_id="sherpa_onnx",
        display_name="sherpa-onnx",
        package_name="sherpa_onnx",
        italian_support="Dipende dal modello ONNX multilingua caricato",
        notes="Bassa latenza CPU/ONNX per streaming continuo.",
    ),
    SttCandidateSpec(
        candidate_id="parakeet_tdt_06b_ultra",
        display_name="Parakeet TDT 0.6B Ultra (NeMo)",
        package_name="nemo",
        italian_support="Verifica richiesta sul set multilingua/italiano locale",
        notes="Richiede pacchetti NeMo/PyTorch e download modello separato.",
    ),
)


def inspect_stt_candidates() -> dict[str, Any]:
    """Rileva la reale disponibilità locale dei candidati STT senza stimare metriche fittizie."""
    items: list[dict[str, Any]] = []
    for spec in STT_CANDIDATES:
        installed = importlib.util.find_spec(spec.package_name) is not None
        items.append(
            {
                "candidate_id": spec.candidate_id,
                "display_name": spec.display_name,
                "package_name": spec.package_name,
                "installed": installed,
                "status": "installed" if installed else "unavailable",
                "italian_support": spec.italian_support,
                "measured_wer_it": None,
                "measured_cer_it": None,
                "notes": spec.notes,
            }
        )
    return {
        "benchmark_executed": False,
        "reason": "Richiede campioni audio italiani locali reali e backend STT installato.",
        "candidates": items,
    }
