# JARVIS V4 – Aggiornamento Automatico (Tauri 2 Updater)

## Come funziona

- L'app desktop utilizza `tauri-plugin-updater` e `tauri-plugin-process` su **GitHub Releases**.
- Al lancio effettua subito un controllo verso:
  `https://github.com/jacobs133/sette-stelle-jarvis-sim/releases/latest/download/latest.json`
- Mostra lo stato di verifica, la disponibilità di nuove versioni, le note di rilascio e una barra di avanzamento del download in background.
- Prima di installare, arresta in modo pulito il processo `jarvis-backend.exe` (`prepare_for_update_install`) per evitare file bloccati su Windows, verifica la firma crittografica Ed25519, installa e riavvia JARVIS.
- Preferenze salvate in `%LOCALAPPDATA%\JARVIS\settings\updater.json` (controllo all'avvio, download automatico in background, intervallo periodico).
- Memoria personale, conversazioni, configurazioni e modelli locali risiedono in `%LOCALAPPDATA%\JARVIS\` e non vengono mai cancellati.

## Configurazione iniziale (una tantum) – GitHub Secrets

Per attivare la firma crittografica degli aggiornamenti:

1. Genera una coppia di chiavi Ed25519 sul tuo PC (una sola volta):
   ```powershell
   bunx tauri signer generate -w "$HOME\.tauri\jarvis.key"
   ```
   (Conserva `jarvis.key` al sicuro e NON committarla mai su Git.)

2. Nel repository GitHub (`Settings → Secrets and variables → Actions`), aggiungi questi **Secrets**:
   - `TAURI_SIGNING_PRIVATE_KEY` → contenuto completo del file `jarvis.key`.
   - `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` → password scelta (se impostata; altrimenti stringa vuota o non necessaria).
   - `TAURI_UPDATER_PUBLIC_KEY` → contenuto completo del file `jarvis.key.pub`.

Finché i Secrets non sono configurati, le build manuali continuano a funzionare in modalità standby (senza bloccare GitHub Actions).

## Procedura per pubblicare ogni nuova versione

1. Allinea la versione su tutti i file (frontend, Tauri, Rust, backend Python) con un solo comando:
   ```bash
   node scripts/bump-version.mjs 0.2.1
   ```
2. Committa e crea il tag Git:
   ```bash
   git add -A
   git commit -m "chore(release): v0.2.1"
   git tag v0.2.1
   git push origin main --tags
   ```
3. GitHub Actions eseguirà automaticamente:
   - build frontend React/Vite SPA,
   - packaging backend PyInstaller `--onedir` + smoke test,
   - attivazione firma updater tramite `scripts/configure-updater.mjs`,
   - build installer NSIS firmato + generazione `.sig` e `latest.json`,
   - pubblicazione della GitHub Release.
4. Le installazioni Windows esistenti rileveranno automaticamente la nuova versione all'apertura successiva.
