# Guida di sviluppo
## Requisiti
Node.js 22+ e npm oppure Bun. Nessun account Lovable, chiave AI o servizio cloud necessario per lo sviluppo standalone. Il primo download delle dipendenze richiede Internet; dopo l'installazione il frontend demo funziona senza collegamenti AI.

## Clonazione e avvio indipendente
Clonare il proprio repository GitHub e aprire la cartella. Quindi:
```sh
npm install
npm run dev:standalone
```
Aprire `http://localhost:8080`. È una app web; non un installer desktop. Gli script `dev` e `build` mantengono l'integrazione dell'editor. Per indipendenza usare gli script standalone.

## Produzione locale
```sh
npm run build:standalone
npm run start:standalone
```
L'output Node è `.output/server/index.mjs`, con asset statici in `.output/public`. Non servire soltanto i file client: TanStack Start utilizza SSR. Il comando `npm run build` è invece il percorso di pubblicazione della piattaforma.

## Test
```sh
npm test -- --maxWorkers=2
```
Test mantenuti in `src/test`, inclusi telemetria non inventata, mock esplicito, annullamento, endpoint senza credenziali e routing. Verifiche browser effettuate su tutte le sette sezioni, CRUD memoria, chat, stop, filtri, tema e mobile.

## Configurazione e backend
Copiare `.env.example` in `.env` solo fuori dall'editor se necessario. VITE_JARVIS_API_URL non è un segreto. Nelle Impostazioni disattivare offline, indicare un backend fidato e premere Verifica connessione. Per conversazione reale scegliere adapter HTTP e salvare. Richiede backend Python che rispetti `API_SPECIFICATION.md` e CORS per l'origine del frontend.

## Rimozione opzionale del pacchetto di preview
Fuori dall'editor è possibile rimuovere `@lovable.dev/vite-tanstack-config` con il package manager e usare solo `vite.standalone.config.ts`. Non farlo nel progetto aperto nella piattaforma. L'applicazione non importa SDK Lovable. I file generati dal router sono gestiti automaticamente dal plugin TanStack.

## Modifiche
Presentation in components/jarvis, logica applicativa e contratti in lib/jarvis, una route per sezione. Non introdurre fetch verso modelli AI nei componenti. Non salvare segreti nei file, nei log o nel browser.
