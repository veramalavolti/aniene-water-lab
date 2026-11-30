#!/usr/bin/env python3
"""Costruisce il sito statico in dist/ a partire da contenuti/, templates/ e dati/.

    python3 build.py

Chi modifica i testi dal pannello di redazione tocca solo i file in contenuti/:
questo script rigenera le pagine e viene eseguito automaticamente a ogni
modifica (vedi .github/workflows/pubblica.yml).
"""

from __future__ import annotations

import datetime
import hashlib
import html
import json
import math
import re
import shutil
import sys
import pathlib
from pathlib import Path
from functools import lru_cache

try:
    import yaml
    from jinja2 import Environment, FileSystemLoader, StrictUndefined
    from markupsafe import Markup, escape
except ImportError:  # pragma: no cover
    sys.exit("Servono PyYAML e Jinja2: pip install pyyaml jinja2")

REPO = Path(__file__).resolve().parent
CONTENUTI = REPO / "contenuti"
TEMPLATES = REPO / "templates"
ASSETS = REPO / "assets"
DATI = REPO / "dati"
DIST = REPO / "dist"

# Le righe su cui si posano i nomi delle stazioni, dalla più vicina al punto
# alla più lontana, una sopra e una sotto a turno.
RIGHE_NOMI = (-18, 26, -40, 48, -62, 70, -84, 92)

PAGINE = [
    ("index", "index.html.j2", "home.yml"),
    ("citizen-science", "citizen-science.html.j2", "citizen-science.yml"),
    ("campagna-2022-2023", "campagna-2022-2023.html.j2", "campagna-2022-2023.yml"),
    ("campagna-2023-2024", "campagna-2023-2024.html.j2", "campagna-2023-2024.yml"),
    ("campagna-2025-2026", "campagna-2025-2026.html.j2", "campagna-2025-2026.yml"),
    ("contatti", "contatti.html.j2", "contatti.yml"),
]


def leggi(nome: str) -> dict:
    with (CONTENUTI / nome).open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def numero_it(valore) -> str:
    """Formatta un numero all'italiana: 1.234,5 invece di 1234.5."""
    if valore is None:
        return "—"
    if isinstance(valore, str):
        return valore
    if float(valore) == int(valore):
        t = f"{int(valore):,}".replace(",", ".")
    else:
        t = f"{valore:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")
        t = t.rstrip("0").rstrip(",") if "," in t else t
    return t


def senza_segni(testo) -> str:
    """Il testo nudo, per i metadati: niente asterischi, niente a capo.

    Titolo e descrizione di una pagina finiscono nelle anteprime dei
    collegamenti, dove **così** si leggerebbe con gli asterischi in chiaro.
    """
    t = re.sub(r"\*+", "", str(testo))
    return " ".join(t.split())


def grassetto(testo) -> "Markup":
    """Permette grassetto e corsivo nei testi di contenuto: **così** e *così*.

    Chi scrive dal pannello di redazione non deve conoscere l'HTML: mette gli
    asterischi attorno alle parole da mettere in evidenza, due per il grassetto
    e uno per il corsivo. Il testo viene prima reso innocuo, quindi non può
    rompere la pagina. L'ordine conta: prima i doppi, altrimenti il corsivo si
    mangerebbe metà di ogni grassetto.
    """
    t = str(escape(str(testo)))
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t, flags=re.S)
    t = re.sub(r"\*(.+?)\*", r"<em>\1</em>", t, flags=re.S)
    return Markup(t)


def impronta_cartella(cartella: Path) -> str:
    """Un codice che cambia quando cambia uno qualunque dei file dentro."""
    h = hashlib.sha1()
    for f in sorted(cartella.rglob("*")):
        if f.is_file():
            h.update(f.name.encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:8]


def impronta(percorso: Path) -> str:
    """Un codice breve che cambia quando cambia il file.

    Serve ad attaccarlo agli indirizzi di CSS e JavaScript: senza, i browser
    continuerebbero a usare la copia vecchia anche dopo un aggiornamento del
    sito, e le correzioni non si vedrebbero.
    """
    if not percorso.exists():
        return "1"
    return hashlib.sha1(percorso.read_bytes()).hexdigest()[:8]


def peso_file(percorso: str) -> str:
    """Quanto pesa un documento, per dirlo prima di farlo scaricare."""
    file = DIST / percorso
    if not file.exists():
        return ""
    mb = file.stat().st_size / (1024 * 1024)
    return f"{mb:.1f} MB".replace(".", ",") if mb >= 1 else f"{file.stat().st_size // 1024} kB"


@lru_cache(maxsize=None)
def dimensioni_img(percorso: str) -> tuple:
    """Larghezza e altezza vere di un'immagine in assets/img.

    Servono a scrivere width e height nel tag: il browser riserva lo spazio
    giusto prima ancora di scaricarla, e la pagina non salta mentre carica.
    """
    try:
        from PIL import Image
        with Image.open(ASSETS / "img" / percorso) as im:
            return im.size
    except Exception:
        # senza Pillow si rinuncia all'attributo: meglio nessuna misura che
        # una misura sbagliata, che schiaccerebbe l'immagine a zero
        return (None, None)


# Le anteprime dei link (WhatsApp, Telegram, Facebook, LinkedIn) ritagliano la
# fotografia in una striscia orizzontale di circa 1200×630. Tre delle nostre
# foto di copertina sono verticali: lasciate così, verrebbero tagliate a caso o
# ridotte a una miniatura. Qui ne ricaviamo una cartolina della misura giusta,
# una volta per foto, e nella pagina indichiamo quella.
ANTEPRIMA = (1200, 630)


def cartolina(percorso: str, taglio: float = 0.5) -> tuple:
    """Ritaglia la foto di copertina nella misura delle anteprime dei link.

    «taglio» dice dove sta il soggetto nelle foto verticali: 0 in cima, 1 in
    fondo, 0.5 al centro. Si cambia nella scheda della pagina, con la voce
    «foto_copertina_taglio», quando il ritaglio al centro taglia male.

    Restituisce il percorso della cartolina dentro dist/, oppure None: in quel
    caso la pagina ripiega sulla foto originale.
    """
    try:
        from PIL import Image
    except Exception:
        return None
    origine = ASSETS / "img" / percorso
    if not origine.exists():
        return None
    nome = pathlib.PurePath(percorso).stem
    if taglio != 0.5:
        nome += f"-{int(round(taglio * 100))}"
    relativo = f"assets/img/social/{nome}.jpg"
    fuori = DIST / relativo
    if fuori.exists() and fuori.stat().st_mtime >= origine.stat().st_mtime:
        return (relativo, *ANTEPRIMA)
    try:
        with Image.open(origine) as im:
            im = im.convert("RGB")
            largo, alto = im.size
            voluto = ANTEPRIMA[0] / ANTEPRIMA[1]
            if largo / alto > voluto:
                # foto orizzontale: si taglia ai lati, tenendo il centro
                nuovo = int(round(alto * voluto))
                sinistra = (largo - nuovo) // 2
                riquadro = (sinistra, 0, sinistra + nuovo, alto)
            else:
                # foto verticale: si taglia sopra e sotto, all'altezza che
                # la scheda della pagina indica
                nuovo = int(round(largo / voluto))
                cima = int(round((alto - nuovo) * min(max(taglio, 0.0), 1.0)))
                riquadro = (0, cima, largo, cima + nuovo)
            im = im.crop(riquadro).resize(ANTEPRIMA, Image.LANCZOS)
            fuori.parent.mkdir(parents=True, exist_ok=True)
            im.save(fuori, "JPEG", quality=84, optimize=True, progressive=True)
    except Exception:
        return None
    return (relativo, *ANTEPRIMA)


def pagine_pdf(percorso: str) -> str:
    """Il numero di pagine di un PDF, quando la libreria è disponibile."""
    file = DIST / percorso
    if not file.exists():
        return ""
    try:
        import pypdfium2
    except ImportError:
        return ""
    try:
        with pypdfium2.PdfDocument(str(file)) as pdf:
            n = len(pdf)
        return f"{n} pagine" if n > 1 else "1 pagina"
    except Exception:
        return ""


def occhiello(testo: str) -> str:
    """Trasforma il nome di una pagina in una stringa adatta a un id HTML."""
    t = re.sub(r"[^a-z0-9]+", "-", testo.lower())
    return t.strip("-")


def copia_cartella(sorgente: Path, destinazione: Path) -> int:
    if not sorgente.is_dir():
        return 0
    destinazione.mkdir(parents=True, exist_ok=True)
    n = 0
    for file in sorgente.rglob("*"):
        if file.is_dir() or file.name == ".DS_Store":
            continue
        fuori = destinazione / file.relative_to(sorgente)
        fuori.parent.mkdir(parents=True, exist_ok=True)
        if not fuori.exists() or fuori.stat().st_mtime < file.stat().st_mtime:
            shutil.copy2(file, fuori)
        n += 1
    return n


def dati_campagna(nome: str) -> dict:
    percorso = DATI / f"{nome}.json"
    if not percorso.exists():
        raise SystemExit(
            f"Manca {percorso.relative_to(REPO)}. "
            "Esegui prima: python3 scripts/estrai_dati.py"
        )
    return json.loads(percorso.read_text(encoding="utf-8"))


_FIUMI = None


def corsi_dacqua() -> list:
    """Il tracciato dell'Aniene e del Tevere, da OpenStreetMap.

    Serve a disegnare le mappe dei punti di campionamento sul corso reale del
    fiume, senza chiedere le mappe di sfondo a nessun servizio esterno: il
    disegno è un SVG scritto dentro la pagina.
    """
    global _FIUMI
    if _FIUMI is None:
        percorso = DATI / "fiumi.geojson"
        if not percorso.exists():
            _FIUMI = []
        else:
            dati = json.loads(percorso.read_text(encoding="utf-8"))
            _FIUMI = [
                {
                    "nome": f.get("properties", {}).get("name", ""),
                    "linee": f["geometry"]["coordinates"]
                    if f["geometry"]["type"] == "MultiLineString"
                    else [f["geometry"]["coordinates"]],
                }
                for f in dati.get("features", [])
            ]
    return _FIUMI


def mappa_svg(nome: str, altezza: int = 420, verticale: bool = False,
              resa: int = 0) -> "Markup":
    """Disegna la mappa dei punti di campionamento sul corso reale del fiume.

    L'inquadratura si adatta ai punti della campagna: il fiume entra ed esce
    dai bordi come in una mappa vera, e ogni punto sta alle sue coordinate.

    Con verticale=True la mappa viene ruotata di un quarto di giro, così da
    stare in una colonna stretta accanto alle schede dei luoghi: il monte
    finisce in alto, la valle in basso e il nord punta a sinistra.

    «resa» è la larghezza in pixel con cui la mappa viene mostrata davvero
    nella pagina. Serve alle scritte: il disegno si allarga o si stringe per
    riempire il suo spazio, e con lui le scritte, che così finivano per
    essere grandi il doppio in una mappa rispetto a un'altra della stessa
    pagina. Sapendo la larghezza vera le misuriamo al contrario, e il nome
    di una stazione risulta della stessa grandezza in tutte le mappe.
    """
    dati = dati_campagna(nome)
    punti = [s for s in dati["stazioni"]
             if isinstance(s.get("lat"), (int, float))
             and isinstance(s.get("lon"), (int, float))]
    if not punti:
        return Markup("")

    larghezza = 520 if verticale else 900
    bordo = 46
    # quanto il disegno verrà rimpicciolito o ingrandito nella pagina
    fattore = larghezza / resa if resa else 1.0

    def reso(misura: float) -> float:
        """Una misura che deve risultare uguale in tutte le mappe.

        Scritte, pallini, spessori: tutto ciò che non è geografia va scritto
        nelle dimensioni con cui verrà visto, e qui convertito nelle unità
        del disegno. Così lo stesso pallino è largo undici pixel tanto nella
        mappa piccola quanto in quella a tutta pagina.
        """
        return misura * fattore

    def corpo(misura: float) -> str:
        return f"{reso(misura):.1f}"

    # La larghezza vera, passata al foglio di stile: è lì che la mappa viene
    # tenuta fra quattro quinti e una volta questa misura, così le scritte
    # non scendono mai sotto i dieci pixel né salgono sopra i tredici.
    misura = f"--mappa-resa:{resa}px;" if resa else ""

    lat = [p["lat"] for p in punti]
    lon = [p["lon"] for p in punti]
    k = math.cos((min(lat) + max(lat)) / 2 * math.pi / 180)

    # Coordinate già orientate come lo schermo: "a" cresce verso destra,
    # "b" verso il basso. Ruotare la mappa vuol dire solo scambiarle.
    def assi(lon_, lat_):
        if verticale:
            # un quarto di giro: il monte va in alto e il nord punta a sinistra
            return (-lat_, -lon_ * k)
        return (lon_ * k, -lat_)

    coppie = [assi(p["lon"], p["lat"]) for p in punti]
    a_min, a_max = min(c[0] for c in coppie), max(c[0] for c in coppie)
    b_min, b_max = min(c[1] for c in coppie), max(c[1] for c in coppie)

    # un margine minimo perché i punti agli estremi non tocchino il bordo
    respiro = max(a_max - a_min, b_max - b_min) * 0.07
    a_min, a_max = a_min - respiro, a_max + respiro
    b_min, b_max = b_min - respiro, b_max + respiro

    # la scala tiene le proporzioni geografiche: niente mappe schiacciate.
    # Poi la finestra si allarga fino a riempire il riquadro, così attorno ai
    # punti si vede altro fiume invece di fondo vuoto.
    utile_x, utile_y = larghezza - bordo * 2, altezza - bordo * 2
    scala = min(utile_x / (a_max - a_min), utile_y / (b_max - b_min))
    centro_a, centro_b = (a_min + a_max) / 2, (b_min + b_max) / 2
    a_min, a_max = centro_a - utile_x / scala / 2, centro_a + utile_x / scala / 2
    b_min, b_max = centro_b - utile_y / scala / 2, centro_b + utile_y / scala / 2

    def proietta(lon_, lat_):
        a, b = assi(lon_, lat_)
        return (bordo + (a - a_min) * scala, bordo + (b - b_min) * scala)

    def dentro(x, y, tolleranza=240):
        return -tolleranza < x < larghezza + tolleranza and -tolleranza < y < altezza + tolleranza

    riquadro = f"maschera-{occhiello(nome)}"
    pezzi = [
        f'<svg viewBox="0 0 {larghezza} {altezza}" role="img" '
        f'aria-label="Mappa dei punti di campionamento sul fiume Aniene" '
        f'xmlns="http://www.w3.org/2000/svg" '
        f'style="{misura}width:100%;height:auto;display:block">',
        f'<defs><clipPath id="{riquadro}">'
        f'<rect x="0" y="0" width="{larghezza}" height="{altezza}" rx="8"/>'
        f'</clipPath></defs>',
        f'<rect width="{larghezza}" height="{altezza}" rx="8" fill="#EDF1EE"/>',
        f'<g clip-path="url(#{riquadro})">',
    ]

    # i corsi d'acqua: il Tevere più sottile, l'Aniene in evidenza
    for fiume in corsi_dacqua():
        principale = fiume["nome"].lower().startswith("aniene")
        colore = "#2D7A9A" if principale else "#9CC4D6"
        spessore = reso(5 if principale else 3.2)
        for linea in fiume["linee"]:
            tratto, visibile = [], False
            for lon_, lat_ in linea:
                x, y = proietta(lon_, lat_)
                if dentro(x, y):
                    visibile = True
                tratto.append(f"{x:.1f} {y:.1f}")
            if visibile and len(tratto) > 1:
                d = "M" + " L".join(tratto)
                pezzi.append(
                    f'<path d="{d}" fill="none" stroke="{colore}" '
                    f'stroke-width="{spessore}" stroke-linejoin="round" '
                    f'stroke-linecap="round" opacity="{1 if principale else .7}"/>'
                )

    # i punti di campionamento, da valle a monte
    etichette = len(punti) <= 10
    scritti = []
    for indice, p in enumerate(punti):
        x, y = proietta(p["lon"], p["lat"])
        sigla = html.escape(str(p["id"]))
        nome_punto = html.escape(p["nome"])
        pezzi.append(
            f'<g><title>{sigla} · {nome_punto}</title>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{reso(11):.1f}" '
            f'fill="#1A3340" stroke="#fff" stroke-width="{reso(2.5):.1f}"/>'
            f'<text x="{x:.1f}" y="{y + reso(4):.1f}" text-anchor="middle" '
            f'font-family="Barlow, sans-serif" font-size="{corpo(12)}" '
            f'font-weight="800" fill="#B8D432">{sigla}</text></g>'
        )
        if etichette:
            if verticale:
                # in colonna i nomi stanno di fianco, alternati destra e sinistra
                destra = indice % 2 == 0
                x_testo = x + reso(17) if destra else x - reso(17)
                y_testo = y + reso(4.5)
                ancora = "start" if destra else "end"
            else:
                # I nomi stanno sopra o sotto il punto. Alternarli e basta non
                # bastava: nel tratto urbano le stazioni sono vicine, e due
                # nomi non consecutivi finivano sulla stessa riga, uno sopra
                # l'altro. Per ciascuno si prova una riga alla volta,
                # allontanandosi dal punto, e si prende la prima dove non
                # tocca nessuno dei nomi già scritti.
                largo = len(p["nome"]) * reso(13) * 0.52
                x_testo, ancora = x, "middle"
                for salto in RIGHE_NOMI:
                    y_testo = y + reso(salto)
                    libero = all(abs(y_testo - yy) > reso(17) or
                                 x + largo / 2 < xx - ll / 2 - reso(5) or
                                 x - largo / 2 > xx + ll / 2 + reso(5)
                                 for xx, yy, ll in scritti)
                    if libero:
                        break
                scritti.append((x, y_testo, largo))
            pezzi.append(
                f'<text x="{x_testo:.1f}" y="{y_testo:.1f}" text-anchor="{ancora}" '
                f'font-family="Barlow, sans-serif" font-size="{corpo(13)}" '
                f'font-weight="700" fill="#1A3340" '
                f'stroke="#EDF1EE" stroke-width="{reso(4):.1f}" paint-order="stroke" '
                f'>{nome_punto}</text>'
            )

    pezzi.append("</g>")
    stile = (f'font-family="Barlow, sans-serif" font-size="{corpo(12)}" '
             f'font-weight="800" fill="#4A5568" letter-spacing="1.4"')
    if verticale:
        pezzi.append(
            f'<text x="{larghezza / 2:.0f}" y="24" text-anchor="middle" {stile}>MONTE</text>'
            f'<text x="{larghezza / 2:.0f}" y="{altezza - 14}" text-anchor="middle" '
            f'{stile}>VALLE</text>'
            f'<text x="12" y="{altezza - 14}" font-family="Barlow, sans-serif" '
            f'font-size="{corpo(11)}" fill="#6B7A85">← nord</text>'
            f'<text x="{larghezza - 12}" y="{altezza - 14}" text-anchor="end" '
            f'font-family="Barlow, sans-serif" font-size="{corpo(11)}" fill="#6B7A85">'
            f'Corso del fiume: OpenStreetMap</text>'
        )
    else:
        pezzi.append(
            f'<text x="{bordo - 18}" y="{altezza - 14}" {stile}>VALLE</text>'
            f'<text x="{larghezza - bordo + 18}" y="{altezza - 14}" text-anchor="end" '
            f'{stile}>MONTE</text>'
            f'<text x="{larghezza - bordo + 18}" y="18" text-anchor="end" '
            f'font-family="Barlow, sans-serif" font-size="{corpo(11)}" fill="#6B7A85">'
            f'Corso del fiume: OpenStreetMap</text>'
        )
    pezzi.append("</svg>")
    return Markup("".join(pezzi))


def riepilogo(dati: dict, parametri: dict) -> dict:
    """Numeri di sintesi mostrati sopra la dashboard."""
    valori = [
        (p, (v["v"] if isinstance(v, dict) else v))
        for m in dati["misure"] for p, v in m["p"].items()
    ]
    return {
        "stazioni": len(dati["stazioni"]),
        "campagne": len(dati["campagne"]),
        "prelievi": len(dati["misure"]),
        "misure": len(valori),
        "parametri": sorted(
            {p for p, _ in valori},
            key=lambda p: list(parametri).index(p) if p in parametri else 99,
        ),
        "da": dati["campagne"][0]["etichetta"] if dati["campagne"] else "",
        "a": dati["campagne"][-1]["etichetta"] if dati["campagne"] else "",
    }


def ruoli_soglie(parametri: dict) -> None:
    """Assegna a ogni soglia il suo ruolo, che nei grafici è il suo colore.

    Nelle dashboard i colori delle soglie seguono una regola sola:

      limite     -> rossa. La soglia da non superare: oltre quella il valore
                    è nella classe peggiore prevista per il parametro.
      attenzione -> gialla. Il bordo dell'intervallo di accettabilità: il
                    valore è ancora leggibile come tollerabile, ma sta
                    uscendo dalla norma.

    Dove l'intervallo ha due bordi, un minimo e un massimo come il pH fra 6,5
    e 9, sono gialli entrambi e non c'è nessuna linea rossa: non esiste un
    «oltre» peggiore, esiste solo il dentro e il fuori.

    Il campo livello resta quello che era, la classe LIMeco del parametro:
    serve ai testi e alla tabella delle classi, non ai colori dei grafici.
    """
    for p in parametri.values():
        soglie = p.get("soglie") or []
        if not soglie:
            continue
        if p.get("verso") == "intervallo":
            for s in soglie:
                s["ruolo"] = "attenzione"
            continue
        peggiore = max(s["livello"] for s in soglie)
        for s in soglie:
            s["ruolo"] = "limite" if s["livello"] == peggiore else "attenzione"


def main() -> int:
    if not TEMPLATES.is_dir():
        return print("Manca la cartella templates/") or 1

    impostazioni = leggi("impostazioni.yml")
    contatti = leggi("contatti.yml")
    parametri_file = leggi("parametri.yml")
    parametri = parametri_file["parametri"]
    # il colore di ogni soglia, deciso in un punto solo per pagine e dashboard
    ruoli_soglie(parametri)

    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    # disponibile anche dentro le macro di parti.html.j2
    env.globals["dimensioni"] = dimensioni_img
    env.filters["numero"] = numero_it
    env.filters["t"] = grassetto
    env.filters["nudo"] = senza_segni
    env.filters["ancora"] = occhiello

    DIST.mkdir(exist_ok=True)
    # ripulisce solo le pagine, non gli assets copiati in modo incrementale
    for vecchia in DIST.glob("*.html"):
        vecchia.unlink()

    print("Pagine")
    for nome, template, contenuto in PAGINE:
        pagina = leggi(contenuto)
        copertina = pagina.get("foto_copertina")
        anteprima = cartolina(copertina, pagina.get("foto_copertina_taglio", 0.5)) if copertina else None
        contesto = {
            "pagina": nome,
            "impostazioni": impostazioni,
            "parametri": parametri,
            "legenda_livelli": parametri_file["legenda_livelli"],
            "c": pagina,
            "anteprima": anteprima,
            "versione": {
                "css": impronta(ASSETS / "css" / "sito.css"),
                "js": impronta(ASSETS / "js" / "dashboard.js"),
                # I file dei dati li chiede il browser, non la pagina: senza
                # un'impronta chi ha già visitato il sito continuerebbe a
                # vedere i numeri vecchi anche dopo una correzione.
                "dati": impronta_cartella(DATI),
            },
            "dati_campagna": dati_campagna,
            "peso": peso_file,
            "mappa_svg": mappa_svg,
            "pagine": pagine_pdf,
            "riepilogo": lambda n: riepilogo(dati_campagna(n), parametri),
        }
        uscita = DIST / f"{nome}.html"
        uscita.write_text(env.get_template(template).render(**contesto), encoding="utf-8")
        print(f"  dist/{nome}.html  ({uscita.stat().st_size // 1024} kB)")

    print("Dati")
    (DIST / "dati").mkdir(exist_ok=True)
    n = copia_cartella(DATI, DIST / "dati")
    # le schede dei parametri servono anche al browser, per i tooltip delle soglie
    (DIST / "dati" / "parametri.json").write_text(
        json.dumps(parametri_file, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"  {n + 1} file in dist/dati/")

    print("Assets")
    for sotto in ("css", "js", "img"):
        n = copia_cartella(ASSETS / sotto, DIST / "assets" / sotto)
        if n:
            print(f"  {n} file in dist/assets/{sotto}/")

    # La mappa del sito e le istruzioni per i motori di ricerca: senza, una
    # pagina interna si trova solo se qualcuno ne ha passato il link.
    indirizzo = impostazioni["sito"]["indirizzo"].rstrip("/")
    righe = ["<?xml version=\"1.0\" encoding=\"UTF-8\"?>",
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for nome, _, contenuto in PAGINE:
        # la data è quella dell'ultima modifica al testo, non della
        # ricostruzione: ogni build direbbe «aggiornata oggi»
        file = CONTENUTI / contenuto
        giorno = datetime.date.fromtimestamp(file.stat().st_mtime).isoformat()
        righe.append(f"  <url><loc>{indirizzo}/{nome}.html</loc>"
                     f"<lastmod>{giorno}</lastmod></url>")
    righe.append("</urlset>")
    (DIST / "sitemap.xml").write_text("\n".join(righe) + "\n", encoding="utf-8")
    (DIST / "robots.txt").write_text(
        "User-agent: *\nAllow: /\n"
        f"Sitemap: {indirizzo}/sitemap.xml\n", encoding="utf-8")
    print("  sitemap.xml e robots.txt")

    for file in ("favicon.svg",):
        origine = ASSETS / "img" / file
        if origine.exists():
            shutil.copy2(origine, DIST / file)

    print("Fatto.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
