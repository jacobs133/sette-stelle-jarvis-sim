/**
 * Gestore in memoria del token di sessione loopback (JARVIS v0.4.0 F1).
 *
 * Vincoli di sicurezza:
 * - Il token risiede ESCLUSIVAMENTE in memoria JavaScript (mai localStorage,
 *   mai sessionStorage, mai query string, mai log di console).
 * - L'header ``Authorization: Bearer <token>`` viene aggiunto solo quando la
 *   richiesta è diretta alla stessa origin del backend registrato.
 */

export interface BackendSessionCredentials {
  url: string;
  token: string;
  instanceId: string;
}

type SessionListener = (session: { url: string; instanceId: string } | null) => void;

let activeSession: BackendSessionCredentials | null = null;
const listeners = new Set<SessionListener>();

function normalizeOrigin(rawUrl: string): string | null {
  try {
    return new URL(rawUrl).origin.toLowerCase();
  } catch {
    return null;
  }
}

function notifyListeners(): void {
  const publicView = activeSession
    ? { url: activeSession.url, instanceId: activeSession.instanceId }
    : null;
  for (const listener of listeners) {
    try {
      listener(publicView);
    } catch {
      /* Ignora errori dei singoli listener di UI. */
    }
  }
}

export function setBackendSession(creds: BackendSessionCredentials): void {
  const cleanUrl = creds.url.trim().replace(/\/$/, "");
  const cleanToken = creds.token.trim();
  const cleanInstanceId = creds.instanceId.trim();
  if (!cleanUrl || !cleanToken || !cleanInstanceId) {
    throw new Error("Credenziali di sessione del backend non valide.");
  }
  activeSession = {
    url: cleanUrl,
    token: cleanToken,
    instanceId: cleanInstanceId,
  };
  notifyListeners();
}

export function clearBackendSession(): void {
  if (activeSession === null) return;
  activeSession = null;
  notifyListeners();
}

export function hasBackendSession(): boolean {
  return activeSession !== null;
}

export function getBackendSessionInfo(): { url: string; instanceId: string } | null {
  if (!activeSession) return null;
  return { url: activeSession.url, instanceId: activeSession.instanceId };
}

export function subscribeBackendSession(listener: SessionListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Restituisce ``{ Authorization: "Bearer <token>" }`` solo se ``targetUrl``
 * appartiene alla stessa origin del backend attivo della sessione corrente.
 */
export function buildBackendAuthHeaders(
  targetUrl: string,
  explicitToken?: string,
): Record<string, string> {
  if (explicitToken && explicitToken.trim()) {
    return { Authorization: `Bearer ${explicitToken.trim()}` };
  }
  if (!activeSession) return {};
  const targetOrigin = normalizeOrigin(targetUrl);
  const sessionOrigin = normalizeOrigin(activeSession.url);
  if (!targetOrigin || !sessionOrigin || targetOrigin !== sessionOrigin) {
    return {};
  }
  return { Authorization: `Bearer ${activeSession.token}` };
}

export function mergeHeaders(
  base: Record<string, string>,
  extra?: HeadersInit,
): Record<string, string> {
  const merged: Record<string, string> = { ...base };
  if (!extra) return merged;
  if (extra instanceof Headers) {
    extra.forEach((value, key) => {
      merged[key] = value;
    });
  } else if (Array.isArray(extra)) {
    for (const [key, value] of extra) {
      merged[key] = value;
    }
  } else {
    Object.assign(merged, extra);
  }
  return merged;
}
