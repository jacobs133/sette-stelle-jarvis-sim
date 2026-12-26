"""Sistema locale e modulare di embeddings per la ricerca semantica (V4).

Strategia Windows & PyInstaller-friendly (zero PyTorch / zero dipendenze pesanti):
1. ``OllamaEmbeddingProvider``: usa gli embeddings neurali reali di Ollama
   (es. ``nomic-embed-text``, ``mxbai-embed-large``, ``bge-m3``) se disponibili localmente.
2. ``LocalHashVectorProvider``: fallback 100% pure-Python deterministico e istantaneo
   basato su n-grammi di caratteri + token normalizzati italiani (256 dimensioni float32),
   che permette ricerca per affinità semantica/morfologica anche senza scaricare altri modelli.
"""

from __future__ import annotations

import hashlib
import math
import re
import struct
import unicodedata
from abc import ABC, abstractmethod
from collections import Counter

import httpx

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}", re.IGNORECASE)

# Stopword essenziali italiane e inglesi per migliorare il segnale semantico locale.
STOPWORDS_IT_EN = frozenset(
    {
        "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "di", "a", "da", "in", "con",
        "su", "per", "tra", "fra", "e", "o", "ma", "che", "non", "si", "no", "se", "come",
        "dove", "quando", "perche", "cosa", "chi", "cui", "sono", "sei", "siamo", "siete",
        "era", "ho", "hai", "ha", "abbiamo", "hanno", "del", "dello", "della", "dei", "degli",
        "delle", "al", "allo", "alla", "ai", "agli", "alle", "dal", "dallo", "dalla", "nel",
        "nello", "nella", "nei", "negli", "nelle", "sul", "sullo", "sulla", "sui", "sugli",
        "sulle", "mi", "ti", "ci", "vi", "ne", "questo", "questa", "questi", "queste",
        "quello", "quella", "quelli", "quelle", "anche", "molto", "poco", "piu", "meno",
        "mio", "mia", "miei", "mie", "tuo", "tua", "suo", "sua", "nostro", "nostra",
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "have", "has",
        "you", "your", "not", "but", "can", "will", "about", "into", "over", "after",
    }
)

# Sinonimi/concetti italiani ad alta frequenza per collegare parole differenti.
_CONCEPT_GROUPS: dict[str, str] = {
    "pc": "computer",
    "workstation": "computer",
    "macchina": "computer",
    "portatile": "computer",
    "laptop": "computer",
    "desktop": "computer",
    "sviluppo": "coding",
    "programmare": "coding",
    "programmazione": "coding",
    "codice": "coding",
    "software": "coding",
    "app": "application",
    "applicazione": "application",
    "programma": "application",
    "voce": "voice",
    "vocale": "voice",
    "audio": "voice",
    "microfono": "voice",
    "parlare": "voice",
    "tts": "voice",
    "stt": "voice",
    "ricordo": "memory",
    "ricordi": "memory",
    "memoria": "memory",
    "memorizzare": "memory",
    "lavoro": "work",
    "ufficio": "work",
    "azienda": "work",
    "progetto": "project",
    "progetti": "project",
    "scadenza": "deadline",
    "entro": "deadline",
    "termine": "deadline",
    "preferenza": "preference",
    "preferisco": "preference",
    "piace": "preference",
    "amo": "preference",
    "obiettivo": "goal",
    "meta": "goal",
    "piano": "goal",
    "errore": "issue",
    "bug": "issue",
    "problema": "issue",
    "guasto": "issue",
    "modello": "model",
    "llm": "model",
    "ai": "model",
    "qwen": "model",
    "ollama": "model",
    "aggiornamento": "update",
    "aggiornare": "update",
    "versione": "update",
    "release": "update",
    "casa": "location",
    "citta": "location",
    "vivo": "location",
    "abito": "location",
    "residenza": "location",
    "residente": "location",
    "vengo": "origin",
    "originario": "origin",
    "originaria": "origin",
    "nome": "identity",
    "chiamo": "identity",
    "chiamami": "identity",
    "anni": "age",
    "eta": "age",
    "nato": "age",
    "nata": "age",
    "compleanno": "age",
    "professione": "work",
    "mestiere": "work",
    "ruolo": "work",
    "studio": "study",
    "studi": "study",
    "frequento": "study",
    "universita": "study",
    "scuola": "study",
    "preferito": "preference",
    "preferita": "preference",
    "preferiti": "preference",
    "preferite": "preference",
}

DEFAULT_OLLAMA_EMBED_CANDIDATES = (
    "nomic-embed-text",
    "mxbai-embed-large",
    "bge-m3",
    "all-minilm",
)


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokenize_for_semantics(text: str) -> list[str]:
    """Tokenizza in modo resistente ad accenti, minuscole e flessione italiana."""
    cleaned = strip_accents(text.lower())
    raw_tokens = _TOKEN_RE.findall(cleaned)
    result: list[str] = []
    for tok in raw_tokens:
        if tok in STOPWORDS_IT_EN:
            continue
        concept = _CONCEPT_GROUPS.get(tok)
        result.append(tok)
        if concept:
            result.append(f"__c_{concept}")
        # Stem leggero per radici italiane (es. configurazione/configurare -> configur).
        if len(tok) >= 6:
            result.append(f"__s_{tok[:5]}")
    return result


def pack_vector(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack_vector(blob: bytes) -> list[float]:
    count = len(blob) // 4
    if count == 0:
        return []
    return list(struct.unpack(f"<{count}f", blob[: count * 4]))


def normalize_vector(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    if dot <= 0.0:
        return 0.0
    return min(1.0, dot)


class EmbeddingProvider(ABC):
    """Contratto astratto per la generazione di vettori locali."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Identificativo del modello/algoritmo usato per salvare i vettori."""

    @property
    @abstractmethod
    def is_neural(self) -> bool:
        """True se usa un modello neurale reale (es. Ollama embedding)."""

    @abstractmethod
    async def embed(self, text: str) -> list[float]:
        """Restituisce il vettore normalizzato L2 per ``text``."""


class LocalHashVectorProvider(EmbeddingProvider):
    """Vettorizzatore locale pure-Python (zero dipendenze, 100% offline).

    Combina token lessicali, radici italiane, concetti/sinonimi condivisi e
    n-grammi di caratteri (3-gram e 4-gram) proiettati in uno spazio L2 a 256 dim.
    """

    def __init__(self, dimensions: int = 256) -> None:
        self._dimensions = dimensions

    @property
    def model_name(self) -> str:
        return f"local-hash-v1-{self._dimensions}"

    @property
    def is_neural(self) -> bool:
        return False

    def embed_sync(self, text: str) -> list[float]:
        vec = [0.0] * self._dimensions
        tokens = tokenize_for_semantics(text)
        counts: Counter[str] = Counter()

        for tok in tokens:
            weight = 1.6 if tok.startswith("__c_") else (0.9 if tok.startswith("__s_") else 1.2)
            counts[tok] += weight
            if not tok.startswith("__") and len(tok) >= 4:
                padded = f"<{tok}>"
                for i in range(len(padded) - 2):
                    counts[f"g3_{padded[i:i + 3]}"] += 0.35

        for feature, weight in counts.items():
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self._dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * (1.0 + math.log(max(weight, 1e-6) + 1.0))

        return normalize_vector(vec)

    async def embed(self, text: str) -> list[float]:
        return self.embed_sync(text)


class OllamaEmbeddingProvider(EmbeddingProvider):
    """Embeddings neurali reali tramite Ollama locale (``/api/embed`` o ``/api/embeddings``)."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float = 8.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout_seconds

    @property
    def model_name(self) -> str:
        return f"ollama:{self._model}"

    @property
    def is_neural(self) -> bool:
        return True

    async def embed(self, text: str) -> list[float]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{self._base_url}/api/embed",
                json={"model": self._model, "input": text},
            )
            if resp.status_code == 200:
                data = resp.json()
                embeddings = data.get("embeddings")
                if isinstance(embeddings, list) and embeddings and isinstance(embeddings[0], list):
                    return normalize_vector([float(x) for x in embeddings[0]])
            # Fallback endpoint legacy /api/embeddings per versioni precedenti di Ollama.
            resp_legacy = await client.post(
                f"{self._base_url}/api/embeddings",
                json={"model": self._model, "prompt": text},
            )
            resp_legacy.raise_for_status()
            data = resp_legacy.json()
            raw = data.get("embedding")
            if not isinstance(raw, list) or not raw:
                raise ValueError("Ollama ha restituito un embedding vuoto.")
            return normalize_vector([float(x) for x in raw])


class CompositeEmbeddingProvider(EmbeddingProvider):
    """Preferisce Ollama embedding locale se configurato/disponibile, altrimenti hash locale."""

    def __init__(
        self,
        *,
        ollama_url: str,
        preferred_model: str | None = None,
        timeout_seconds: float = 4.0,
    ) -> None:
        self._ollama_url = ollama_url.rstrip("/")
        self._preferred_model = preferred_model
        self._timeout = timeout_seconds
        self._fallback = LocalHashVectorProvider()
        self._neural: OllamaEmbeddingProvider | None = None
        self._last_probe_ok: bool | None = None

    @property
    def model_name(self) -> str:
        if self._neural is not None and self._last_probe_ok:
            return self._neural.model_name
        return self._fallback.model_name

    @property
    def is_neural(self) -> bool:
        return bool(self._neural is not None and self._last_probe_ok)

    def active_provider_info(self) -> dict[str, str | bool]:
        return {
            "model": self.model_name,
            "neural": self.is_neural,
            "mode": "ollama_neural" if self.is_neural else "local_hybrid_hash",
        }

    async def probe_ollama_embedding(self) -> bool:
        """Verifica se su Ollama è presente un modello di embedding locale."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(f"{self._ollama_url}/api/tags")
                if resp.status_code != 200:
                    self._last_probe_ok = False
                    return False
                models = [
                    str(item.get("name", ""))
                    for item in resp.json().get("models", [])
                    if isinstance(item, dict)
                ]
        except Exception:
            self._last_probe_ok = False
            return False

        candidates = (
            (self._preferred_model,) + DEFAULT_OLLAMA_EMBED_CANDIDATES
            if self._preferred_model
            else DEFAULT_OLLAMA_EMBED_CANDIDATES
        )
        for cand in candidates:
            if not cand:
                continue
            for installed in models:
                if installed == cand or installed.startswith(f"{cand}:"):
                    self._neural = OllamaEmbeddingProvider(
                        base_url=self._ollama_url,
                        model=installed,
                        timeout_seconds=max(self._timeout, 8.0),
                    )
                    self._last_probe_ok = True
                    return True

        self._last_probe_ok = False
        return False

    def embed_fallback_sync(self, text: str) -> tuple[str, list[float]]:
        return self._fallback.model_name, self._fallback.embed_sync(text)

    async def embed(self, text: str) -> list[float]:
        if self._last_probe_ok is None:
            await self.probe_ollama_embedding()
        if self._neural is not None and self._last_probe_ok:
            try:
                return await self._neural.embed(text)
            except Exception:
                self._last_probe_ok = False
        return self._fallback.embed_sync(text)
