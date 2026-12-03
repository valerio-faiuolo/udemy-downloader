# udl — Udemy course downloader (con supporto DRM Widevine)

`udl` è un tool a linea di comando per scaricare un intero corso Udemy a cui hai
accesso: video (inclusi quelli protetti da Widevine L3, se configuri un device
CDM), sottotitoli, articoli, allegati, link esterni e metadati di
quiz/esercizi.

> **Avvertenza legale**
>
> Scaricare corsi Udemy viola i Termini di Servizio di Udemy. La decifratura di
> contenuti protetti da DRM può inoltre violare le leggi sul diritto d'autore
> (per esempio DMCA e direttiva EU 2001/29/CE) in molte giurisdizioni. Usa
> questo tool solo per corsi che hai acquistato o a cui sei iscritto,
> esclusivamente per uso personale e offline. Non ridistribuire i contenuti e
> non condividere device WVD, chiavi o file decifrati. La responsabilità è tua.
> Per il download offline ufficiale usa l'app Udemy.
>
> Il supporto DRM è opzionale: con `--no-drm` il tool non richiede licenze e
> salta i video protetti, limitandosi ai contenuti non-DRM.

## Cosa scarica

| Contenuto | Comportamento |
|---|---|
| Video non-DRM | MP4 alla qualità scelta, da sorgente progressiva o HLS, con sottotitoli SRT |
| Video DRM | Decifrato via Widevine L3 se è disponibile un device `.wvd` e `mp4decrypt`; altrimenti saltato e registrato nel report |
| Sottotitoli dei video DRM | Recuperati dall'API quando disponibili, perché il testo non è protetto dal DRM del video |
| Articoli | HTML autonomo, con immagini scaricate e link riscritti |
| Allegati / source code | File originali dalle URL firmate |
| Link esterni | File `- links.txt` per lezione + `links.md` globale |
| Quiz / esercizi | Metadati JSON (non le soluzioni) |
| E-book, PDF, audio, presentazioni | Download diretto o stream via yt-dlp |
| Altri asset | Metadati JSON, senza perdere informazioni |

Udemy può servire i video non protetti sia come MP4 progressivo sia come HLS
(`.m3u8`). Entrambi vengono scaricati con yt-dlp. La sola presenza di
`media_sources` non classifica un video come DRM: il tool usa
`media_license_token` e `course_is_drmed` come indicatori.

## Requisiti

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- `ffmpeg` nel `PATH` (merge video, conversione sottotitoli, mux DRM)
- Un browser con sessione Udemy attiva (default: Brave)
- Per i video DRM:
  - `pywidevine` (installato da `uv sync`);
  - un device Widevine L3 in formato `.wvd`;
  - `mp4decrypt` di Bento4 nel `PATH` oppure installato da `udl drm-setup`.

## Installazione

```bash
cd /home/valerio/Progetti/udemy-downloader
uv sync
uv run udl doctor
```

Per installare il comando `udl` globalmente:

```bash
uv tool install .
```

Per preparare il supporto DRM:

```bash
uv run udl drm-setup
```

Il comando scarica un device WVD pubblico e `mp4decrypt` in directory XDG
(`~/.config/udl/` e `~/.local/share/udl/`). Il device viene salvato con permessi
`600`. Se preferisci usare un tuo device, passa `--wvd /percorso/device.wvd`
oppure imposta `UDL_WVD`.

`mp4decrypt` viene installato su Linux x86_64, macOS (binario universale) e
Windows x64. Su Linux ARM non esiste un archivio Bento4 ufficiale: installa
`mp4decrypt` nel `PATH` e configura il device con `--wvd` o `UDL_WVD`.

> **Sicurezza**: `drm-setup` scarica un WVD da un repository GitHub di terze
> parti e Bento4 da `bok.net` senza verifica di checksum. In ambienti non
> fidati usa un device e un binario forniti da te. Un WVD contiene segreti del
> CDM: non condividerlo e non committarlo.

## Autenticazione

Il tool legge i cookie dal browser e non li salva. La cache del curriculum in
`~/.cache/udl/` può contenere token di licenza (`media_license_token`): viene
creata con permessi privati (`700` directory, `600` file), ma trattala come dato
sensibile.

1. Apri Udemy in Brave e fai login.
2. Se usi il keyring di sistema, sbloccalo (su Linux è necessario
   `secretstorage`, già incluso nelle dipendenze).
3. Verifica:

```bash
uv run udl doctor
```

Se `access_token` risulta assente:

- assicurati di aver fatto login su `www.udemy.com` (non solo su Udemy Business);
- chiudi e riapri il browser dopo il login;
- in alternativa esporta i cookie in formato Netscape e usa `--cookies`:

```bash
uv run udl course "https://www.udemy.com/course/nome-corso/" \
  --cookies ~/udemy-cookies.txt
```

Non committare mai `cookies.txt`.

## Comandi

### Diagnostica

```bash
uv run udl doctor
```

Controlla Python, yt-dlp, ffmpeg, curl_cffi, cookie, sessione API, pywidevine,
`mp4decrypt` e device WVD. Con `--browser`/`--profile`/`--cookies` scegli la
sessione da verificare.

### Elenco del corso

```bash
uv run udl list "https://www.udemy.com/course/nome-corso/"
uv run udl list "https://www.udemy.com/course/nome-corso/" --json
```

`list` funziona anche senza login sui corsi pubblici, usando il curriculum
pubblico come fallback. Per scaricare un corso acquistato serve il login.

### Download completo

```bash
uv run udl course "https://www.udemy.com/course/nome-corso/"
```

Esempi:

```bash
# qualità massima 1080p, cartella personalizzata
uv run udl course "https://..." -o ~/Downloads/Udemy -q 1080

# solo video, senza risorse
uv run udl course "https://..." --no-resources

# solo articoli/allegati/link/sottotitoli, senza video
uv run udl course "https://..." --no-videos

# riprendi un download interrotto (i file esistenti vengono saltati)
uv run udl course "https://..."

# riscarica tutto
uv run udl course "https://..." --overwrite

# solo rileva i duplicati, senza creare hardlink
uv run udl course "https://..." --dedupe report

# disabilita il rilevamento duplicati
uv run udl course "https://..." --dedupe off

# prova rapida su poche lezioni
uv run udl course "https://..." --limit 5

# solo elenco, senza scrivere nulla
uv run udl course "https://..." --dry-run

# salta i video DRM e scarica solo i contenuti non protetti
uv run udl course "https://..." --no-drm

# usa un device Widevine specifico
uv run udl course "https://..." --wvd ~/device.wvd

# conserva le tracce cifrate/decifrate temporanee per il debug
uv run udl course "https://..." --keep-temp
```

### Verifica duplicati

```bash
uv run udl verify-duplicates "downloads/Nome del corso"
uv run udl verify-duplicates "downloads/Nome del corso" --apply
```

Il comando confronta dimensione e SHA-256 di tutti i video nella cartella. Senza
`--apply` mostra solo i gruppi di file identici; con `--apply` sostituisce ogni
duplicato con un hardlink al primo file del gruppo. I nomi restano tutti
presenti, ma occupano spazio una sola volta.

### Opzioni principali

| Opzione | Default | Descrizione |
|---|---|---|
| `-o, --output` | `downloads` | Cartella di destinazione |
| `-b, --browser` | `brave` | Browser da cui leggere i cookie (`brave`, `chrome`, `firefox`, ...) |
| `--profile` | — | Profilo browser, es. `Default` o `Profile 1` |
| `--cookies` | — | File cookies.txt alternativo al browser |
| `-q, --quality` | `1080` | `best` oppure altezza massima (`2160`, `1440`, `1080`, `720`, `480`) |
| `--subs` | `all` | Lingue sottotitoli per yt-dlp (`all`, `en,it`, `none`) |
| `--drm/--no-drm` | `--drm` | Abilita la decifratura Widevine; con `--no-drm` i video protetti vengono saltati |
| `--wvd` | `~/.config/udl/device.wvd` o `$UDL_WVD` | Device Widevine L3 |
| `--keep-temp` | off | Conserva le tracce temporanee dei video DRM |
| `--videos/--no-videos` | video | Abilita/disabilita i video |
| `--resources/--no-resources` | risorse | Articoli, allegati, link, quiz e sottotitoli API |
| `--overwrite` | off | Riscarica file esistenti |
| `--dedupe` | `hardlink` | Duplicati video: `hardlink` (un solo file fisico, tutti i nomi), `report` (solo segnalazione) o `off` |
| `--limit N` | — | Processa solo i primi N elementi |
| `--dry-run` | off | Mostra il piano senza scrivere |
| `--refresh` | off | Ignora la cache del curriculum |
| `--include-unpublished` | off | Include lezioni non pubblicate |
| `--fragments N` | `8` | Frammenti HLS/DASH in parallelo |
| `--impersonate` | `chrome` | Target curl_cffi; usa `none` per disabilitare |

La cache del curriculum sta in `~/.cache/udl/` e dura 24 ore; `--refresh` la
ignora. La cache pubblica non viene riusata quando sei autenticato (e
viceversa), così non perdi i dettagli degli asset acquistati.

## Struttura dell'output

```text
downloads/
└── Nome del corso/
    ├── 01 - Sezione/
    │   ├── 001 - 1.2 - Lezione.mp4
    │   ├── 001 - 1.2 - Lezione.en.srt
    │   ├── 001 - 1.2 - Lezione - files/
    │   │   ├── esercizio.zip
    │   │   └── images/
    │   ├── 002 - 3.3.1 - Articolo.html
    │   ├── 003 - Quiz - quiz.json
    │   └── 004 - Link - links.txt
    ├── _manifest.json
    ├── _report.json
    ├── _videos.json
    └── links.md
```

I nomi vengono sanitizzati per Linux, macOS e Windows (inclusi i nomi riservati
come `CON` e `LPT1`). I punti interni al titolo vengono conservati: `0.1 - Titolo`
diventa `001 - 0.1 - Titolo.mp4`, non `001 - 0.mp4`. I file già presenti vengono
saltati, salvo `--overwrite`.

### Duplicati video

Udemy può riutilizzare lo stesso asset in più lezioni e un titolo modificato può
creare un secondo nome per un video già scaricato. `udl` mantiene
`_videos.json` con identità e SHA-256 di ogni file e, con `--dedupe hardlink`
(default), tratta i duplicati come hardlink: ogni lezione conserva il proprio
nome, ma i byte sono condivisi. Il primo avvio in una cartella senza indice
effettua il backfill dei video esistenti. Attenzione: modificare un file
collegato modifica tutte le sue copie; eliminarlo è invece sicuro. Usa
`--dedupe report` per non toccare i file e `--dedupe off` per disattivare tutto.

## Formati e rilevamento DRM

I corsi non protetti possono usare MP4 progressivo o HLS. In entrambi i casi il
download passa da yt-dlp e non richiede `pywidevine`, `mp4decrypt` o un device
WVD. Un video viene trattato come DRM solo quando l'asset contiene
`media_license_token` oppure `course_is_drmed`; non basta la presenza di
`media_sources` o di un manifest HLS.

## DRM Widevine

Il flusso per un video protetto è:

1. legge il manifest DASH dell'asset e individua traccia video/audio, PSSH e KID;
2. scarica le tracce cifrate con yt-dlp;
3. richiede le chiavi al license server Udemy usando `pywidevine` e il device
   `.wvd`;
4. decifra con `mp4decrypt`;
5. esegue il mux video+audio con `ffmpeg`.

Se il device manca, la licenza viene rifiutata o `mp4decrypt` non è disponibile,
il video viene saltato e l'errore finisce in `_report.json`; il resto del corso
continua. Con `--no-drm` la pipeline non viene mai avviata.

Un device L3 può essere revocato da Google/Udemy: in quel caso la licenza fallisce
e serve un device diverso. Non condividere il tuo WVD.

## Report e DRM

`_report.json` contiene:

- conteggi per video (`downloaded`, `decrypted`, `skipped`, `duplicate`, `drm`, `failed`);
- conteggi per tipo di risorsa;
- elenco dei video DRM non scaricati con sezione, titolo e URL;
- elenco dei video DRM decifrati con il percorso del file;
- elenco dei duplicati con file canonico, copie e motivo (`video_key` o `sha256`);
- elenco degli errori;
- tutti i link esterni.

I video DRM saltati non sono un errore bloccante: il comando termina con codice
0 se non ci sono altri errori. Se un corso è interamente DRM e non è configurato
un device, il report lo dice esplicitamente e non viene scaricato alcun video.

## Risoluzione problemi

### `HTTP 403` / Cloudflare

Apri Udemy nel browser, risolvi l'eventuale challenge Cloudflare, verifica di
essere loggato e riprova. Il tool usa `--impersonate chrome` e i cookie del
browser per ridurre i blocchi.

### `access_token` assente

- Fai login su `www.udemy.com` nel browser scelto.
- Su Linux installa/sblocca il keyring; le dipendenze includono `secretstorage`.
- Usa `--cookies cookies.txt` come fallback.
- Controlla il profilo con `--profile`.
- Esegui `udl doctor` per vedere l'errore reale di lettura cookie.

### `yt-dlp` non trova ffmpeg

Installa `ffmpeg` e verifica `ffmpeg -version`. Senza ffmpeg i video possono
essere scaricati senza merge/remux, i sottotitoli restano in VTT e il mux DRM
fallisce.

### Licenza DRM rifiutata

- Controlla che il device sia L3 e non revocato: `udl doctor`.
- Rigenera/scarica il device con `udl drm-setup --force` oppure passa `--wvd`.
- Il token di licenza dell'asset scade: riprova con `--refresh`.
- Verifica che `mp4decrypt` sia eseguibile e che `ffmpeg` sia nel `PATH`.
- Con `--keep-temp` puoi ispezionare le tracce temporanee.

### Video non-DRM classificato come DRM

Se un corso non protetto produce errori come `asset DRM senza manifest DASH`,
verifica di usare la versione aggiornata del tool: il rilevamento DRM non usa più
la sola presenza di `media_sources`. Con `udl list --json` puoi controllare che
l'asset abbia `media_license_token: null`; in quel caso il video deve passare dal
normale download yt-dlp.

### Nomi file troncati da versioni precedenti

Le versioni precedenti potevano trasformare `0.1 - Titolo` in `001 - 0.mp4`.
Ora il nome completo viene conservato. Rilanciando il corso i video mancanti
vengono scaricati con il nome corretto; i vecchi file troncati restano e possono
essere rimossi manualmente se non servono.

### Sessione scaduta

Rifai login nel browser e riprova. I cookie non vengono memorizzati dal tool.

### L'API Udemy cambia

L'API v2.0 usata qui non è ufficiale e può cambiare. Aggiorna il progetto e
`yt-dlp`:

```bash
uv sync --upgrade
```

## Sviluppo

```bash
uv run pytest -q
```

I test coprono parsing URL, sanitizzazione nomi, costruzione manifest (inclusi
titoli con punti), rilevamento DRM/HLS, comandi yt-dlp, parsing MPD, conversione
chiavi DRM, cache e permessi, `drm-setup`, report, download di articoli e asset.

## Limiti

- La decifratura DRM richiede un device Widevine L3 valido e non revocato; non
  viene fornito alcun modo per crearlo o aggirarne la revoca.
- I quiz vengono salvati come metadati; le soluzioni non sono incluse.
- I link esterni non vengono scaricati, solo elencati.
- Alcuni asset interattivi non hanno un formato scaricabile: vengono salvati i
  metadati.
- Il tool richiede che il corso sia acquistato/iscritto nel profilo Udemy
  autenticato.
- L'uso è personale; rispetta i Termini di Servizio Udemy e il copyright.
