# Sicurezza e privacy
- Nessun Lovable Cloud, Supabase, Firebase, database ospitato, API AI esterna o sincronizzazione obbligatoria.
- Nessuna chiamata automatica del codice applicativo a servizi esterni. Nessun font remoto. Il rendering Markdown non abilita HTML raw.
- Modalità offline attiva per impostazione predefinita. L'accesso Internet è disattivato e non è implementata navigazione automatica.
- Nessuna credenziale nel frontend o negli URL del backend. `.env.example` contiene solo un endpoint pubblico locale.
- Le memorie e conversazioni demo sono nello stato React della sessione. Non sono un archivio sicuro o persistente; evitare di inserirvi segreti.
- Eliminazione memorie e annullamento attività richiedono conferma esplicita.
- Nessun accesso nativo al sistema operativo, ai processi o al microfono. Permessi agenti descrittivi, non grant effettivi.
- Nella preview, l'editor può inserire strumenti di ispezione propri. La configurazione standalone non usa tali plugin. Il codice applicativo non invia contenuti a telemetria esterna.

## Prima del backend reale
Richiedere autenticazione per tutti i dati personali, limitare CORS a origini fidate, verificare grant nel server, confermare operazioni distruttive, connettere solo host fidati. HTTPS e pairing per client remoti; non esporre una API locale senza protezione. Implementare backup cifrati e audit locali senza segreti. SQLite, cifratura, auth e pairing non sono inclusi.
