# IC-7400 CAT Station Control (`Cat7400_py`)

Interfaccia desktop in Python per il controllo CAT del ricetrasmettitore **Icom IC-7400**, con gestione VFO, filtri e Twin PBT, Band Scope, integrazione DX Cluster e analisi AI locale.

![IC-7400 CAT Station Control](Screenshot%202026-12-18%20121043.png)

## Funzionalità principali

- **Controllo VFO e Frequenza**
  - Visualizzazione e gestione indipendente di **VFO A** e **VFO B**
  - Sincronizzazione VFO (`Sync VFO`) e funzioni di copia rapida tra VFO
  - Tastierino numerico integrato per l'inserimento diretto della frequenza e regolazione dello `STEP`
  - **S-meter** in tempo reale con indicazione del livello e del picco
- **Controlli Radio e Filtri**
  - Selezione rapida dei modi operativi: `LSB`, `USB`, `DIGI`, `AM`, `CW`, `CW-R`, `RTTY`, `RTTY-R`, `FM`
  - Selezione filtri (`FIL1`, `FIL2`, `FIL3`), `P.AMP`, `ATT` e comando `TUNE`
  - Cambio banda rapido (`160m` – `2m` e `GEN`)
- **Banda Passante & Twin PBT**
  - Visualizzazione grafica della banda passante e delle curve dei filtri (`IF 0 / PBT1 / PBT2`)
- **Band Scope**
  - Scansione dello spettro con `Avvia Scan`, `Stop`, `Marca picchi` e salvataggio frequenze
  - Regolazione di `SPAN` e `STEP` con zoom e scorrimento da mouse
- **DX Cluster e AI Locale**
  - Connessione al DX Cluster con filtri per banda, modo, prefisso e preferiti
  - Sezione **Risultato AI locale** per l'analisi del segnale/audio e suggerimenti operativi (es. scelta filtro e step)
- **Altre utilità**
  - Gestione memorie, propagazione, impostazioni di connessione e orologio UTC

## Requisiti

- Python 3.x
- Connessione CAT verso l'Icom IC-7400 (interfaccia seriale/USB)
- Dipendenze Python del progetto *(aggiorna questa sezione con l'eventuale file `requirements.txt`)*

## Installazione e avvio

```bash
git clone [https://github.com/lzpNico/Cat7400_py.git](https://github.com/lzpNico/Cat7400_py.git)
cd Cat7400_py
