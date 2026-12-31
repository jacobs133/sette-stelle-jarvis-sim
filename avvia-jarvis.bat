@echo off
chcp 65001 >nul
setlocal
title JARVIS - Avvio Locale

cd /d "%~dp0"

echo ========================================================
echo   JARVIS - Verifica ambiente e avvio locale
echo ========================================================
echo.

if not exist "package.json" (
  echo [ERRORE] File package.json non trovato in:
  echo          %CD%
  echo Assicurati che questo script si trovi nella cartella principale di JARVIS.
  echo.
  pause
  exit /b 1
)

where node >nul 2>nul
if errorlevel 1 (
  echo [ERRORE] Node.js non risulta installato o non e nel PATH di sistema.
  echo Installa Node.js LTS ^(22.12 o superiore^) da https://nodejs.org/
  echo poi riavvia il computer e fai doppio clic su questo file.
  echo.
  pause
  exit /b 1
)

node -e "const [maj,min]=process.versions.node.split('.').map(Number);const ok=(maj===20&&min>=19)||(maj>=22&&!(maj===22&&min<12));if(!ok){console.error('[ERRORE] Versione Node.js rilevata: '+process.versions.node);console.error('Vite 8 richiede Node.js 20.19+ oppure 22.12+.');process.exit(1);}"
if errorlevel 1 (
  echo Aggiorna Node.js da https://nodejs.org/ e riprova.
  echo.
  pause
  exit /b 1
)

where npm.cmd >nul 2>nul
if errorlevel 1 (
  echo [ERRORE] npm non trovato. Reinstalla Node.js LTS da https://nodejs.org/
  echo.
  pause
  exit /b 1
)

for /f "delims=" %%V in ('node -v') do echo [OK] Node.js: %%V

if not exist "node_modules\.bin\vite.cmd" (
  echo.
  echo [INFO] Dipendenze frontend mancanti o incomplete ^(vite non trovato^).
  echo [INFO] Avvio installazione automatica con npm install...
  echo [INFO] Questa operazione puo richiedere 1-2 minuti la prima volta.
  echo.
  call npm.cmd install
  if errorlevel 1 (
    echo.
    echo [ERRORE] Installazione npm fallita.
    echo Controlla la connessione Internet e riprova con doppio clic.
    echo.
    pause
    exit /b 1
  )
)

if not exist "node_modules\.bin\vite.cmd" (
  echo.
  echo [ERRORE] Dopo npm install, node_modules\.bin\vite.cmd non risulta ancora presente.
  echo Prova a eliminare la cartella node_modules e rilanciare questo file.
  echo.
  pause
  exit /b 1
)

echo [OK] Frontend pronto ^(Vite disponibile^).

if exist "backend\.venv\Scripts\uvicorn.exe" (
  node -e "const net=require('net');const s=net.connect(8000,'127.0.0.1');s.setTimeout(400);s.on('connect',()=>{s.destroy();process.exit(0);});s.on('error',()=>process.exit(1));s.on('timeout',()=>{s.destroy();process.exit(1);});"
  if errorlevel 1 (
    echo [INFO] Avvio backend Python locale su http://127.0.0.1:8000 ...
    start "JARVIS Backend" /D "%~dp0backend" /min cmd /k ".venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000"
  ) else (
    echo [OK] Backend Python gia in ascolto sulla porta 8000.
    node -e "const fs=require('fs'),http=require('http');const exp=JSON.parse(fs.readFileSync('package.json','utf8')).version;const req=http.get('http://127.0.0.1:8000/api/v1/health',{timeout:1500},res=>{let b='';res.on('data',c=>b+=c);res.on('end',()=>{try{const d=JSON.parse(b);const v=d.backend_version||'sconosciuta';if(v!==exp){console.log('[ATTENZIONE] Backend attivo v'+v+' != frontend v'+exp+'. Riavvia il backend per usare la versione corrente.');}else{console.log('[OK] Versione backend allineata: v'+v);}}catch{console.log('[ATTENZIONE] Impossibile verificare la versione del backend sulla porta 8000.');}});});req.on('error',()=>console.log('[ATTENZIONE] Backend sulla porta 8000 non ha risposto a /api/v1/health.'));req.on('timeout',()=>{req.destroy();console.log('[ATTENZIONE] Timeout verifica versione backend sulla porta 8000.');});"
  )
) else (
  echo [INFO] Ambiente backend\.venv non trovato: avvio solo il frontend.
)

echo.
echo [INFO] Avvio interfaccia JARVIS su http://localhost:3000 ...
echo [INFO] Per chiudere JARVIS, chiudi questa finestra ^(e la finestra JARVIS Backend se aperta^).
echo.

start "" /b cmd /c "timeout /t 4 /nobreak >nul && start http://localhost:3000"

call npm.cmd run dev
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
  echo.
  echo [ERRORE] Il frontend si e interrotto con codice %EXIT_CODE%.
  pause
)

exit /b %EXIT_CODE%
