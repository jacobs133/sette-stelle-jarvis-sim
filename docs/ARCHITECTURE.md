# Architettura
```text
Presentation: routes + components/jarvis
        |
Application: JarvisProvider (stato della sessione)
        |
Service: JarvisApi
        |-- MockAdapter (demo esplicita)
        |-- HttpAdapter (richieste su azione dell'utente)
        |
Futuro backend Python/FastAPI -> AI locale / SQLite / OS autorizzato
```
Configurazione: `defaultSettings`, `VITE_JARVIS_API_URL`, pagina Impostazioni. Non viene usato localStorage, IndexedDB o un database cloud: le informazioni demo si azzerano al ricaricamento. Questa non è persistenza personale; la persistenza dovrà appartenere al backend locale.

## Vincolo dello stack
La piattaforma ha imposto TanStack Start e Router sopra React, TypeScript e Vite, non una SPA Vite pura. Non è stato sostituito con un servizio proprietario. Il file `vite.config.ts` mantiene la compatibilità dell'anteprima; `vite.standalone.config.ts` usa esclusivamente plugin aperti e produce un server Node locale. Il pacchetto di configurazione Lovable resta una dipendenza di sviluppo del template, ma non è necessario per i comandi standalone e può essere rimosso fuori dall'editor.

## Porte di integrazione
`contracts.ts`: DTO e interfaccia JarvisApi. `api.ts`: adapter demo e HTTP. `platform.ts`: PlatformPort, con capacità native web disabilitate. `store.tsx`: stato applicativo e dizionario italiano, da espandere per internazionalizzazione. Il client non comunica direttamente con modelli AI.

## Stati reali dell'interfaccia
Il nucleo passa a elaborazione/conversazione durante lo streaming, inattivo dopo fine/stop, errore per una richiesta fallita. Ascolto è previsto nel contratto ma non attivato: il riconoscimento vocale non esiste. Gli agenti sono soltanto configurati. Le metriche hardware sono sempre null/non disponibili in demo.
