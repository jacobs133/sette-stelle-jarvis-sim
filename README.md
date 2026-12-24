# JARVIS — centro di comando personale
Frontend italiano, privato e local-first. Nessuna AI o backend simulata come reale. Sette sezioni, Core animato, demo interattiva e contratti per un backend Python futuro.

```sh
npm install
npm run dev:standalone
npm test -- --maxWorkers=2
npm run build:standalone
npm run start:standalone
```
La piattaforma ha imposto TanStack Start sopra React/Vite: la configurazione standalone usa solo plugin aperti. Il progetto non richiede Cloud, servizi AI esterni o account Lovable per funzionare localmente. Dati demo solo nella sessione, non persistenti.

Consultare [Guida di sviluppo](docs/DEVELOPMENT_GUIDE.md), [Architettura](docs/ARCHITECTURE.md), [Specifica API](docs/API_SPECIFICATION.md), [Sicurezza](docs/SECURITY.md), [Visione](docs/PROJECT_VISION.md), [Roadmap](docs/DEVELOPMENT_ROADMAP.md) e [Decisioni tecnologiche](docs/TECHNOLOGY_DECISIONS.md).
