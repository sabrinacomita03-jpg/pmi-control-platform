# PMI Control Platform

Piattaforma intelligente, gratuita (**€0 / 100% open source**) e multi-azienda per il **controllo di gestione delle PMI italiane**.

- Gira interamente sul **tuo computer** (zero abbonamenti, zero server esterni, zero virus, zero tracciamento).
- **Nessuna app nativa invasiva:** si apre dal browser o come Web App installabile nel Dock / Menu Start.
- **Sempre attiva in background:** ricerca automaticamente alert economici (ogni 6 ore), indicatori macroeconomici BCE (ogni 24 ore), flussi Agenzia delle Entrate (se configurati) e invia riepiloghi automatici via **Email** (settimanali o mensili).
- **Zero CDN esterni:** anche `Chart.js` è salvato localmente dentro il pacchetto.

---

## ⬇ Download Diretto (Pronto per Mac & Windows)

**[Scarica il pacchetto completo (.zip)](https://github.com/sabrinacomita03-jpg/pmi-control-platform/archive/refs/heads/main.zip)**

---

## Come installarla e lasciarla sempre attiva

### Su macOS
1. Scarica ed estrai lo `.zip` in una cartella permanente (es. `Documenti/pmi-control-platform`).
2. Fai clic destro su **`Installa_e_Attiva_Mac.command`** → **Apri** *(la prima volta confermare l'apertura nelle impostazioni di sicurezza di macOS, oppure eseguire da Terminale `chmod +x Installa_e_Attiva_Mac.command && ./Installa_e_Attiva_Mac.command`)*.
3. Il programma configura l'avvio automatico in background (`LaunchAgent`), crea l'icona **PMI Control Platform** sul Desktop e apre subito `http://127.0.0.1:8890/`.

*Per disattivare in qualsiasi momento l'avvio automatico (senza cancellare i dati): esegui `Disattiva_Mac.command`.*

### Su Windows
1. Assicurati di avere [Python 3](https://www.python.org/downloads/) installato (spuntando *"Add Python to PATH"*).
2. Scarica ed estrai lo `.zip` in una cartella permanente (es. `Documenti\pmi-control-platform`).
3. Fai doppio clic su **`Installa_e_Attiva_Windows.bat`**: configura l'avvio automatico silenzioso all'accensione di Windows, crea l'icona sul Desktop e apre subito `http://127.0.0.1:8890/`.

*Per disattivare in qualsiasi momento l'avvio automatico (senza cancellare i dati): esegui `Disattiva_Windows.bat`.*

---

## Sicurezza e Privacy
- Tutto il codice è **aperto e leggibile** (Python + HTML/CSS/JS).
- Non accede ad altre app né a file personali esterni alla propria cartella.
- Questo repository e lo `.zip` **non contengono mai** database, fatture, password o dati privati.
- Le password utenti sono salvate come hash `PBKDF2-SHA256`, mentre documenti e credenziali SMTP/PEC/API sono cifrati localmente con `Fernet`.
- Primo accesso locale: `admin@posellaworld.it` / `Posella2026!` *(oppure registra subito una nuova azienda isolata da "Registra Nuova Azienda")*.
