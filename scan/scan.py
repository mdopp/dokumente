#!/usr/bin/env python3
"""Scan (laib #568): paper stacks into Paperless.

Two ways in, one way through. A stack is a file in the inbox folder
(/eingang, the share's scan-eingang: a scanner that scans to a network
folder) or a run of a SANE scanner, on the network or the box's USB
(SCANNER, #801; ordered with `laib scan start`). Each page is turned (Tesseract OSD), read (OCR deu)
and judged blank (bright and almost no words, or a back page where the
front's print shows through: a duplex sheet's two sides are compared as pictures,
each with the other mirrored, and a side with no mark of its own is none; what
an OCR reads in a show-through is no evidence). A page
whose Code 128 or QR code reads PATCH T is a separator sheet (#814, Paperless'
CONSUMER_BARCODE_STRING, Homes prints them): a stack with one cuts there, the
documents are the runs between, and the model only names each run. Without one, the
household model marks where a new document starts (an answer that leaves
pages out or starts far too few is asked again once, then the pages'
letterheads fill in, #808); documents are runs from one start to the next,
never page groups the model makes up. A duplex run whose print is on the
backs only lay the wrong way up and is turned round. Each
document becomes a PDF in Paperless' consume folder under SCAN_TAG, named
as Paperless titles it: "JJJJ-MM-TT Absender - Titel". A stack „nur für
mich“ (the order's fuer: person, 2026-10-28) goes in through Paperless' API
instead and is then given to the person who started it (class Paperless).

The scanner is free once its feeder is empty (dokumente#14): a scanned stack is saved with its page
list and queued (gescannt), and one worker splits and files the queue in order, one stack at a time
(the model's lease is one at a time anyway), while the next stack is scanned. The queue is on disk
(each stack's stapel.json, its phase): a restart picks it up again, nothing is scanned twice.
Exactly one closing message per stack through
bote-notify: FERTIG, WARTET (the scanner stopped mid-stack: clear the jam,
put the rest in, then weiter, abschliessen or verwerfen), ABGEBROCHEN
(nothing filed) or FEHLER (also after a crash, with what is filed
already). The state is the status file laib, Homes and the Operator read.

Orders come as files in /data/auftrag/ (laib scan writes them): start,
weiter, abschliessen, verwerfen, redo; and for setting the scanner up
(#571) suchen (scanimage -L, and the LAN's neighbours asked on 1865 and
eSCL, #589: the network's scanners into the status's suche), pruefen (the device opened without paper, into pruefung; also on
the first start with a new SCANNER) and probe (one sheet scanned and read,
never filed). Each stack is archived under
/data/<zeit>/ (the original or the raw pages, plan.json, the model's
answers modell-<fenster>.json, log.txt) for
SCAN_KEEP_DAYS; `laib scan redo --stapel <zeit>` splits it again.

A split the household model could not do because the model failed (the
connection dropped, a timeout, a 5xx, the card lent past the wait; #831),
not because the stack made no sense, files nothing: the stack waits in its
archive, the message says the split will be redone, and the service redoes
it by itself once the model answers again (the card free, the router behind
the lease's proxy listing the model), at most NACHHOLEN times within a day,
WARTEN apart. Only after that does it go to Paperless as „Stapel unsortiert“.

Stdlib only, apart from Pillow and img2pdf for images and PDFs, numpy for that comparison and libzbar
(through ctypes) for the separators' codes; the command-line tools
(scanimage, tesseract, pdftoppm, pdftotext, qpdf) come with the image
(scan/Containerfile).
"""
import collections, concurrent.futures, ctypes, datetime, glob, hashlib, http.client, ipaddress, json, os, re, shutil, socket, ssl, subprocess, sys, tempfile, threading, time, traceback, urllib.error, urllib.parse, urllib.request
from dataclasses import dataclass, field

ZEIT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}$")
PERSON = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
ENDUNGEN = {".pdf", ".tif", ".tiff", ".jpg", ".jpeg", ".png"}
UNFERTIG = (".part", ".tmp", ".crdownload", ".partial", "~")
HELL = 0.94         # a blank page's mean brightness: blank backs 95-97 %, a printed front 92 % (#568)
LEER_WOERTER = 4    # fewer words than this on a bright page: blank
FAST_HELL = 0.88    # no text at all from here up: blank (#808), a photo is darker, handwriting reads as marks
GLEICHMAESSIG = 12  # no text and this little spread of grey: a blank back of coloured paper, however dark (dokumente#2: 8-9)
FENSTER, SCHRITT, AB_FENSTER = 30, 25, 40   # big stacks go to the model in overlapping windows
KLEIN = 8           # pages a window's answer left out twice: asked again in pieces this big (dokumente#12)
MIT_LINK = 3        # so many documents get a link each, more one link to the stack's list
BESCHEID_SPAETESTENS = 600       # „Scan fertig“ waits this long for the documents to be open to the person
LISTE, KURZ = 6, 70  # documents a message names before „… und 3 weitere“, and how much of each title
LANG = 6            # a document this long whose pages hardly say they go on: the person is asked to check it
EPSON2 = 1865       # the epson2 backend's network port (#589)
TRENNER = "PATCH T" # a separator sheet's code (#814): Paperless-ngx' default CONSUMER_BARCODE_STRING
NACHHOLEN, EIN_TAG = 3, 86400    # a split the model failed: redone at most 3 times within a day (#831)
WARTEN = (600, 3600, 4 * 3600)   # before each try, from the last failure: llama back from a restart, then longer
PAPIERKORB = "In den Papierkorb"  # the tag on which laib's workflow puts a person's own document into Paperless' trash
UMLEGEN_VERSUCHE = 6             # the replaced documents looked for this often (uebergabe_s apart) before the person is asked to delete them
NICHT_ANGENOMMEN = 3600          # an upload Paperless has not filed after this long: refused (a duplicate, mostly)


# AUSWERTUNG is the contract helper's last run (ADR 0028), set by dienst.py;
# the status carries it beside the scan's own
AUSWERTUNG = {}


@dataclass
class Config:
    data: str = "/data"
    eingang: str = "/eingang"
    consume: str = "/consume"
    scanner: str = ""
    dpi: int = 300
    mode: str = "Gray"
    area: tuple = (210.0, 297.0)
    duplex: bool = True
    back_first: bool = True
    tag: str = "Stapel"
    notify: str = ""
    keep_days: int = 14
    notify_url: str = ""
    notify_token: str = ""
    model_url: str = ""
    model_lease: str = ""
    model_key: str = ""
    model_name: str = ""
    scanimage: str = "scanimage"
    stable_s: float = 15
    poll_s: float = 2
    remind_s: float = 1800       # WARTET: one reminder after 30 min
    drop_s: float = 86400        # and dropped after a day
    model_wait_s: float = 1800   # the card lent to another mode: wait this long, then the split is redone later (#831)
    ping_s: float = 60           # a split to redo: the model asked whether it answers at most this often
    owner: tuple = (1000, 1000)  # Paperless' user (paperless.container USERMAP_UID): it removes what it filed
    suche_s: float = 3.0         # the direct search's whole budget, after the wake (#589)
    weck_s: float = 1.5          # the wake's wait for ARP answers
    tcp_s: float = 1.5           # one knock on one port
    blick_s: float = 900         # idle, the status looks again this often (#785): its age is a look's
    usb_sys: str = "/sys/bus/usb/devices"   # the host's USB tree (#801)
    usb_dev: str = "/dev/bus/usb"           # the nodes podman passed at the start (AddDevice=/dev/bus/usb)
    paperless_url: str = ""      # a stack „nur für mich“ goes in through the API, as Dokumente's user
    paperless_token: str = ""
    paperless_user: str = "dokumente"
    paperless_public_url: str = ""
    uebergabe_s: float = 10      # its uploads: Paperless asked whether it filed them at most this often

    @classmethod
    def from_env(cls, env):
        def flag(k, d):
            return (env.get(k) or d).strip().lower() in ("1", "true", "yes", "ja")
        # the host network: the model role's proxy is the box's own loopback here
        here = lambda u: (u or "").strip().replace("://host.containers.internal:", "://127.0.0.1:")
        w, _, h = (env.get("SCAN_AREA") or "210x297").partition("x")
        return cls(scanner=(env.get("SCANNER") or "").strip(), dpi=int(env.get("SCAN_DPI") or 300),
                   mode=(env.get("SCAN_MODE") or "Gray").strip(), area=(float(w), float(h or 297)),
                   duplex=flag("SCAN_DUPLEX", "true"), back_first=flag("SCAN_BACK_FIRST", "true"),
                   tag=(env.get("SCAN_TAG") or "Stapel").strip(),
                   notify=(env.get("SCAN_NOTIFY") or env.get("NOTIFY_PERSON") or "").strip(),
                   keep_days=int(env.get("SCAN_KEEP_DAYS") or 14),
                   notify_url=(env.get("NOTIFY_URL") or "").strip(), notify_token=(env.get("NOTIFY_TOKEN") or "").strip(),
                   model_url=here(env.get("MODEL_URL")).rstrip("/"), model_lease=here(env.get("MODEL_LEASE")),
                   model_key=(env.get("MODEL_KEY") or "").strip(), model_name=(env.get("MODEL_NAME") or "").strip(),
                   paperless_url=(env.get("PAPERLESS_URL") or "").strip().rstrip("/"),
                   paperless_token=(env.get("PAPERLESS_TOKEN") or "").strip(),
                   paperless_user=(env.get("PAPERLESS_USER") or "dokumente").strip(),
                   paperless_public_url=(env.get("PAPERLESS_PUBLIC_URL") or "").strip().rstrip("/"))


def log(*a):
    print("scan:", *a, file=sys.stderr, flush=True)


def spur():
    """the exception being handled, for the log: its class and where, never its text, which may quote a letter or a
    file's name; the log is the box's journal, which every agent may read"""
    e = sys.exc_info()[1]
    wo = " < ".join("%s:%d" % (f.name, f.lineno) for f in reversed(traceback.extract_tb(e.__traceback__)[-4:]))
    return "%s in %s" % (type(e).__name__, wo)


def run(cmd, timeout=600):
    """runs a tool; its output as text, never a shell"""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


# ---- images: PGM/PPM, as scanimage and pdftoppm write them ----

@dataclass
class Bild:
    w: int
    h: int
    c: int        # 1 gray, 3 colour
    data: bytes


def lies_pnm(pfad):
    """an 8-bit P5/P6; ValueError for anything else or a cut-off file (a scan the device broke off)"""
    with open(pfad, "rb") as f:
        raw = f.read()
    tokens, i = [], 0
    while len(tokens) < 4:
        while i < len(raw) and raw[i:i + 1].isspace():
            i += 1
        if raw[i:i + 1] == b"#":
            while i < len(raw) and raw[i:i + 1] not in (b"\n", b"\r"):
                i += 1
            continue
        j = i
        while j < len(raw) and not raw[j:j + 1].isspace():
            j += 1
        if j == i:
            raise ValueError("%s: kein PNM-Kopf" % pfad)
        tokens.append(raw[i:j])
        i = j
    magic, w, h, maxval = tokens[0], int(tokens[1]), int(tokens[2]), int(tokens[3])
    if magic not in (b"P5", b"P6") or maxval > 255:
        raise ValueError("%s: nur 8-Bit-PGM/PPM" % pfad)
    c = 1 if magic == b"P5" else 3
    data = raw[i + 1:i + 1 + w * h * c]
    if len(data) != w * h * c:
        raise ValueError("%s: abgeschnitten (%d von %d Bytes)" % (pfad, len(data), w * h * c))
    return Bild(w, h, c, data)


def schreib_pnm(b, pfad):
    with open(pfad, "wb") as f:
        f.write(b"%s\n%d %d\n255\n" % (b"P5" if b.c == 1 else b"P6", b.w, b.h))
        f.write(b.data)


def helligkeit(b):
    return sum(b.data) / (len(b.data) * 255.0) if b.data else 1.0


def streuung(b, schritt=7):
    """the spread of a page's grey values (standard deviation, 0-255), from every seventh byte:
    an empty sheet of coloured paper is even, a photo or a printed page is not"""
    probe = b.data[::schritt]
    if not probe:
        return 0.0
    m = sum(probe) / len(probe)
    return (sum((x - m) * (x - m) for x in probe) / len(probe)) ** 0.5


def _kanaele(data, c):
    return [data[k::c] for k in range(c)]


def _mischen(kanaele, n):
    out = bytearray(n * len(kanaele))
    for k, ch in enumerate(kanaele):
        out[k::len(kanaele)] = ch
    return bytes(out)


def gespiegelt(b):
    """left-right mirrored: how a back page's show-through reads"""
    rows = []
    for r in range(b.h):
        row = b.data[r * b.w * b.c:(r + 1) * b.w * b.c]
        rows.append(row[::-1] if b.c == 1 else _mischen([ch[::-1] for ch in _kanaele(row, b.c)], b.w))
    return Bild(b.w, b.h, b.c, b"".join(rows))


def gedreht(b, grad):
    """turned clockwise by 90, 180 or 270 degrees (Tesseract OSD's Rotate)"""
    if grad == 180:
        return Bild(b.w, b.h, b.c, b.data[::-1] if b.c == 1 else _mischen([ch[::-1] for ch in _kanaele(b.data, b.c)], b.w * b.h))
    if grad not in (90, 270):
        return b
    chans = _kanaele(b.data, b.c)
    rows = []
    for i in range(b.w):
        # clockwise: the new row i is old column i bottom-up; counter-clockwise: column w-1-i top-down
        cols = [ch[i::b.w][::-1] for ch in chans] if grad == 90 else [ch[b.w - 1 - i::b.w] for ch in chans]
        rows.append(cols[0] if b.c == 1 else _mischen(cols, b.h))
    return Bild(b.h, b.w, b.c, b"".join(rows))


# ---- a sheet's two sides against each other: what only shines through is no page ----

ZOLL = 100          # the comparison works at this many dots per inch
MARKE = 0.10        # how much darker than its paper a mark is at least (0 paper, 1 black)
SPUR = 10           # so many pixels (at ZOLL) of its own within 4 mm are something: a digit has about 20 to 40
DEUTLICH = 100      # so many on the page are no speck: a signature has several hundred
DURCH = 0.2         # from this correlation on, the mirrored other side is in the picture
NACHBAR = 0.5       # … a page that is not the sheet's other side by the count, only scanned before or after it
SCHATTEN = 0.25      # the lid's shadow along the sheet's edge is paler than this, and wider than any stroke
SPIEGEL = 0.1       # so much better must it fit mirrored than as it is: two like forms in a row fit unmirrored


@dataclass
class Befund:
    """one side of a sheet, measured on the image; numbers only"""
    grund: float = 1.0       # its paper's brightness: the second sensor's is ~0.15 darker
    korr: float = 0.0        # how well the mirrored other side explains it
    blass: float = 0.0       # how strongly the other side's print comes through
    marken: int = 0          # pixels darker than the paper
    eigen: int = 0           # … that the other side does not explain
    dicht: int = 0           # the most of those within 4 mm
    zu: int = 0              # which page it shows: -1 the one scanned before, 1 the one after, 0 none
    foto: bool = False       # too much of it is dark for a paper with print: left as it is

    @property
    def leer(self):
        return not self.foto and self.dicht < SPUR

    @property
    def fraglich(self):
        """mostly show-through, and still something: kept, and the person is told"""
        return not self.leer and bool(self.zu) and self.eigen < DEUTLICH

    @property
    def sicher(self):
        """marks of its own that no later rule may call blank: enough of them, or left over beside a show-through; a few
        specks on a bright page are the older rules' to judge (dust on the glass, #568)"""
        return self.foto or not self.leer and (self.eigen >= DEUTLICH or bool(self.zu))


def _grau(b):
    import numpy as np
    a = np.frombuffer(b.data, dtype=np.uint8).reshape(b.h, b.w, b.c)
    return a[:, :, 0] if b.c == 1 else a.mean(axis=2).astype(np.uint8)


def _klein(a, k):
    h, w = a.shape[0] // k * k, a.shape[1] // k * k
    return a[:h, :w].reshape(h // k, k, w // k, k).mean(axis=(1, 3)) / 255.0


def _groesse(a, h, w, art=2):
    from PIL import Image
    import numpy as np
    return np.asarray(Image.fromarray(a.astype(np.float32)).resize((w, h), art))


def _filter(a, f):
    """a Pillow filter over values 0…1"""
    from PIL import Image
    import numpy as np
    return np.asarray(Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8)).filter(f)) / 255.0


def papier(g):
    """the paper's brightness everywhere on the page: the bright tenth of each 6 mm, the brightest of its neighbours,
    smoothed; never far below the page's own, or the inside of a photo would count as paper"""
    import numpy as np
    n = 24
    h, w = max(1, g.shape[0] // n), max(1, g.shape[1] // n)
    t = np.percentile(g[:h * n, :w * n].reshape(h, n, w, n).transpose(0, 2, 1, 3).reshape(h, w, n * n), 90, axis=2)
    p = np.pad(t, 1, mode="edge")
    t = np.max([p[y:y + h, x:x + w] for y in range(3) for x in range(3)], axis=0)
    p = np.pad(t, 1, mode="edge")
    t = np.mean([p[y:y + h, x:x + w] for y in range(3) for x in range(3)], axis=0)
    return np.maximum(_groesse(np.maximum(t, 0.8 * np.percentile(t, 90)), *g.shape), 0.05)


def _lage(b, andere):
    """(correlation, which, that page as it lies in this one) for the page that shines through b best. andere: (its
    distance in scan order, whether it is the sheet's other side by the count, its marks). A page counts only mirrored,
    left to right or top to bottom, and clearly better so than unmirrored; one that is not the other side by the count
    only as strongly as a true one, and clearly better than that. Moved up to 10 mm and turned up to 1°"""
    import numpy as np
    from PIL import Image, ImageFilter

    def weich(a):   # the letters, not the lines: two letters set alike have their lines in the same places
        a = _filter(np.minimum(a, 0.4) / 0.4, ImageFilter.GaussianBlur(1.5))
        n = 20   # less the mean of 1 cm of its own line
        summe = np.cumsum(np.pad(a, ((0, 0), (n + 1, n)), mode="edge"), axis=1)
        return a - (summe[:, 2 * n + 1:] - summe[:, :-2 * n - 1]) / (2 * n + 1)
    ziel = weich(b)
    ziel = ziel - ziel.mean()
    betrag = lambda x: float(np.sqrt((x * x).sum()))
    fz, nz, weit = np.fft.rfft2(ziel), betrag(ziel), int(10 / 25.4 * ZOLL)

    def passt(a):
        q = weich(a)
        q = q - q.mean()
        nq = betrag(q)
        if nq * nz < 1e-6:
            return 0.0, 0, 0
        c = np.fft.irfft2(fz * np.conj(np.fft.rfft2(q)), s=ziel.shape)
        c = np.roll(c, (weit, weit), axis=(0, 1))[:2 * weit + 1, :2 * weit + 1]
        y, x = np.unravel_index(int(np.argmax(c)), c.shape)
        return float(c[y, x] / (nq * nz)), y - weit, x - weit
    funde = []
    for weg, blatt, f in andere:
        k, a = max(((passt(a)[0], a) for a in (f[:, ::-1], f[::-1, :])), key=lambda t: t[0])
        if k >= (DURCH if blatt else NACHBAR) and k >= SPIEGEL + max(passt(a)[0] for a in (f, f[::-1, ::-1])):
            funde.append((k - (0 if blatt else SPIEGEL), weg, a))   # the sheet's other side unless the other fits clearly better
    if not funde:
        return 0.0, 0, None
    _, weg, a = max(funde, key=lambda t: t[0])
    dreh = lambda a, w: np.asarray(Image.fromarray(a.astype(np.float32)).rotate(w, resample=2)) if w else a
    a = max((dreh(a, w) for w in (0, -0.5, 0.5, -1, 1)), key=lambda a: passt(a)[0])
    k, dy, dx = passt(a)
    out = np.zeros_like(a)
    h, w = a.shape
    out[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] = a[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
    return k, weg, out


def vergleichen(seite, andere, dpi):
    """a side against the ones scanned right before and after it, andere: [(-1 or 1, whether it is the sheet's other side
    by the count, the page)], all as scanned: (Befund, the page with white paper, the same with only
    its own marks, for the OCR); None where it cannot be told (no numpy, no page's size)"""
    try:
        import numpy as np
        from PIL import ImageFilter
    except ImportError:
        return None
    k = max(1, round(dpi / ZOLL))
    if min(seite.w, seite.h) < 200 * k:
        return None
    g = _klein(_grau(seite), k)
    hell = papier(g)
    b, daneben = np.clip(1 - g / hell, 0, 1), []
    for weg, blatt, bild in andere:
        if min(bild.w, bild.h) < 200 * k:
            continue
        f = _klein(_grau(bild), k)
        d = np.zeros_like(b)   # the pages' lengths differ by a few lines
        h, w = min(b.shape[0], f.shape[0]), min(b.shape[1], f.shape[1])
        d[:h, :w] = np.clip(1 - f / papier(f), 0, 1)[:h, :w]
        daneben.append((weg, blatt, d))
    e = Befund(grund=round(float(np.median(hell)), 3), foto=bool((b > 0.3).mean() > 0.35))
    if e.foto:
        return e, seite, seite
    mitte = float(np.median(b))
    grenze = max(MARKE, mitte + 6 * 1.48 * float(np.median(np.abs(b - mitte))))
    rand = int(5 / 25.4 * ZOLL)
    innen = np.zeros(b.shape, dtype=bool)
    innen[rand:-rand, rand:-rand] = True   # the sheet's edge and its shadow
    e.korr, e.zu, drueben = _lage(b, daneben)
    erklaert = np.full(b.shape, grenze)
    if e.zu:
        kern = _filter(drueben, ImageFilter.GaussianBlur(1))
        wo = (kern > 0.3) & innen
        e.blass = float(np.median(b[wo] / kern[wo])) if wo.sum() > 50 else 0.0
        nah = _filter(kern, ImageFilter.MaxFilter(7))   # blurred by the paper, and a hair beside
        # ink bleeds: a pen's dot comes through far stronger than print does, exactly where it is
        erklaert = np.maximum(grenze + min(0.6, 1.8 * e.blass) * nah, 0.55 * kern)
        # a punched hole or a staple is as dark on both sides, near the edge
        streif = innen.copy()
        s = int(15 / 25.4 * ZOLL)
        streif[s:-s, s:-s] = False
        erklaert = np.where(streif & (nah > 0.3), np.maximum(erklaert, 1.1 * nah), erklaert)
    eigen = (b > erklaert) & innen
    if e.zu:
        # the shadow where the sheet lies loose, in its corners: pale and even over more than 2 mm, which no stroke is
        s = int(25 / 25.4 * ZOLL)
        rahmen = innen.copy()
        rahmen[s:-s, s:-s] = False
        flach = _filter(_filter(b, ImageFilter.MinFilter(9)), ImageFilter.MaxFilter(9))
        eigen &= ~(rahmen & (b < SCHATTEN) & (b - flach < 0.8 * MARKE))
    eigen[:, eigen.mean(axis=0) > 0.5] = False   # a streak down the whole page: dust on the sensor
    e.marken, e.eigen = int(((b > grenze) & innen).sum()), int(eigen.sum())
    n = int(4 / 25.4 * ZOLL)
    summe = np.pad(np.cumsum(np.cumsum(eigen.astype(np.int64), 0), 1), ((1, 0), (1, 0)))
    e.dicht = int((summe[n:, n:] - summe[:-n, n:] - summe[n:, :-n] + summe[:-n, :-n]).max())
    e.korr, e.blass = round(e.korr, 3), round(e.blass, 3)
    # the paper white, every mark as much darker than its paper as it was: pale print stays, and so does what shines through
    a = np.frombuffer(seite.data, dtype=np.uint8).reshape(seite.h, seite.w, seite.c)
    weiss = np.clip(a / _groesse(hell, seite.h, seite.w)[:, :, None], 0, 255).astype(np.uint8)
    sauber_ = Bild(seite.w, seite.h, seite.c, weiss.tobytes())
    if not e.zu:
        return e, sauber_, sauber_
    behalten = _groesse(_filter(eigen.astype(np.float32), ImageFilter.MaxFilter(9)), seite.h, seite.w, 0) > 0.5
    return e, sauber_, Bild(seite.w, seite.h, seite.c, np.where(behalten[:, :, None], weiss, 255).astype(np.uint8).tobytes())


# ---- one page: turned, read, judged ----

@dataclass
class Seite:
    nr: int                  # its place in the stack, from 1
    bild: str                # the turned page image
    drehung: int = 0
    hell: float = 1.0
    woerter: int = 0
    spiegel: int = 0         # words the mirrored page reads (show-through)
    text: str = ""
    leer: bool = False
    warum: str = ""
    quelle: int = 0          # a PDF's page number, 0 for a scanned image
    eigen: bool = False      # marks of its own for certain (vergleichen): no rule and no model calls it blank
    fraglich: bool = False   # kept although hardly more than the other side shines through: the person is told
    mess: dict = field(default_factory=dict)   # the comparison's numbers, for `scan.py pruefe`
    trenner: bool = False    # a separator sheet (#814): it ends the document before it and is dropped


_ZBAR = []


def zbar():
    """the box's libzbar (libzbar0 in the image), None without it"""
    if not _ZBAR:
        try:
            lib = ctypes.CDLL("libzbar.so.0")
        except OSError:
            lib = None
        if lib:
            v, u = ctypes.c_void_p, ctypes.c_uint
            for name, res, args in (("zbar_image_scanner_create", v, []), ("zbar_image_scanner_set_config", ctypes.c_int, [v, ctypes.c_int, ctypes.c_int, ctypes.c_int]),
                                    ("zbar_image_create", v, []), ("zbar_image_set_format", None, [v, ctypes.c_ulong]),
                                    ("zbar_image_set_size", None, [v, u, u]), ("zbar_image_set_data", None, [v, ctypes.c_char_p, ctypes.c_ulong, v]),
                                    ("zbar_scan_image", ctypes.c_int, [v, v]), ("zbar_image_first_symbol", v, [v]), ("zbar_symbol_next", v, [v]),
                                    ("zbar_symbol_get_data", v, [v]), ("zbar_symbol_get_data_length", u, [v]),
                                    ("zbar_image_destroy", None, [v]), ("zbar_image_scanner_destroy", None, [v])):
                f = getattr(lib, name)
                f.restype, f.argtypes = res, args
        _ZBAR.append(lib)
    return _ZBAR[0]


def strichcodes(b):
    """the Code 128 and QR codes on a page, in any of the four turns; nothing without libzbar"""
    lib = zbar()
    if not lib:
        return []
    gray = b.data if b.c == 1 else b.data[1::b.c]   # the green channel stands for gray
    scanner, img = lib.zbar_image_scanner_create(), lib.zbar_image_create()
    try:
        lib.zbar_image_scanner_set_config(scanner, 0, 0, 0)        # ZBAR_NONE, ZBAR_CFG_ENABLE: all off
        for sym in (64, 128):                                        # ZBAR_QRCODE, ZBAR_CODE128
            lib.zbar_image_scanner_set_config(scanner, sym, 0, 1)
        lib.zbar_image_set_format(img, int.from_bytes(b"Y800", "little"))
        lib.zbar_image_set_size(img, b.w, b.h)
        lib.zbar_image_set_data(img, gray, len(gray), None)
        out = []
        if lib.zbar_scan_image(scanner, img) > 0:
            sym = lib.zbar_image_first_symbol(img)
            while sym:
                out.append(ctypes.string_at(lib.zbar_symbol_get_data(sym), lib.zbar_symbol_get_data_length(sym)).decode("utf-8", "replace"))
                sym = lib.zbar_symbol_next(sym)
        return out
    finally:
        lib.zbar_image_destroy(img)
        lib.zbar_image_scanner_destroy(scanner)


def seite_vergleichen(cfg, quellen, i, ziel):
    """page i of quellen, the raw pages in scan order, against the one before and the one after it: what pruefe_seite
    needs, and in ziel, its copy, the page with white paper; {} where the comparison cannot tell. In a duplex run the
    count says which of the two is the sheet's other side; a page missing or a stack put in otherwise shifts that, so
    both are asked. The raw pages stay as they came"""
    seite = lies_pnm(quellen[i])
    e = vergleichen(seite, [(j - i, cfg.duplex and j == i ^ 1, lies_pnm(quellen[j])) for j in (i - 1, i + 1) if 0 <= j < len(quellen)], cfg.dpi)
    if not e:
        return {}
    lesbar = ziel + ".lesen" + os.path.splitext(ziel)[1]
    schreib_pnm(e[1], ziel)
    schreib_pnm(e[2], lesbar)
    return {"befund": e[0], "hell": helligkeit(seite), "lesbar": lesbar}


def ist_trenner(b):
    return TRENNER in strichcodes(b)


def woerter(text):
    return len(re.findall(r"[A-Za-zÄÖÜäöüß]{3,}", text or ""))


def osd(pfad):
    """(degrees clockwise, confidence) from Tesseract's orientation detection; (0, 0) when it cannot tell"""
    try:
        out = run(["tesseract", pfad, "stdout", "--psm", "0", "-l", "osd"], timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        return 0, 0.0
    grad = re.search(r"Rotate:\s*(\d+)", out)
    konf = re.search(r"Orientation confidence:\s*([\d.]+)", out)
    return (int(grad.group(1)) if grad else 0), (float(konf.group(1)) if konf else 0.0)


def ocr(pfad):
    try:
        return run(["tesseract", pfad, "stdout", "-l", "deu", "--psm", "3"], timeout=300).stdout
    except (OSError, subprocess.SubprocessError) as e:
        log("ocr %s: %s" % (pfad, e))
        return ""


def pruefe_seite(pfad, nr, text=None, quelle=0, befund=None, hell=None, lesbar=""):
    """a page's turn, text and blankness. text: a PDF's own text layer, used as it is when it reads. befund: what the
    comparison with the sheet's other side found (blatt_vergleichen); hell: the brightness as scanned, which the older
    rules go by; lesbar: the picture to read, without what shines through"""
    b = lies_pnm(pfad)
    s = Seite(nr=nr, bild=pfad, hell=helligkeit(b) if hell is None else hell, quelle=quelle)
    if befund:
        s.eigen, s.fraglich, s.mess = befund.sicher, befund.fraglich, dict(befund.__dict__)
        if befund.leer and not ist_trenner(b):   # decided by the picture: what an OCR reads in a show-through is no evidence
            s.leer, s.warum = True, "nur die durchscheinende Vorderseite" if befund.marken and befund.zu else "keine eigenen Zeichen"
            return s
    lesen = text is None or woerter(text) < 20
    if not lesen:
        s.text = text
    else:
        grad, konf = osd(lesbar or pfad)
        if konf >= 2 and grad in (90, 180, 270):
            b = gedreht(b, grad)
            s.drehung = grad
            s.bild = re.sub(r"(\.p[gpn]m)$", r"-gedreht\1", pfad)
            schreib_pnm(b, s.bild)
            if lesbar:
                schreib_pnm(gedreht(lies_pnm(lesbar), grad), lesbar)
    if ist_trenner(b):
        # after the turn, before the OCR and the blank checks: a separator is bright and nearly wordless (#814)
        s.trenner, s.warum = True, "Trennblatt"
        return s
    if lesen:
        s.text = ocr(lesbar or s.bild)
    s.woerter = woerter(s.text)
    if s.eigen:
        return s
    if s.hell >= HELL and s.woerter < LEER_WOERTER:
        s.leer, s.warum = True, "hell, %d Wörter" % s.woerter
    elif s.hell >= FAST_HELL and s.woerter == 0 and len(re.findall(r"\w", s.text)) < 5:
        # a face-up stack's fronts at 92-93 %: the print on their backs shows through, Tesseract reads nothing (#808)
        s.leer, s.warum = True, "fast hell, kein Text"
    elif s.woerter == 0 and len(re.findall(r"\w", s.text)) < 5 and streuung(b) < GLEICHMAESSIG:
        # the back of a sheet of grey or coloured paper (dokumente#2): dark, but even and wordless
        s.leer, s.warum = True, "gleichmäßig, kein Text"
    elif s.hell >= HELL and s.woerter < 40:
        spiegel = s.bild + ".spiegel" + os.path.splitext(s.bild)[1]
        schreib_pnm(gespiegelt(b), spiegel)
        s.spiegel = woerter(ocr(spiegel))
        os.unlink(spiegel)
        if s.spiegel >= max(8, 2 * s.woerter):
            s.leer, s.warum = True, "durchscheinende Rückseite (%d Wörter gespiegelt, %d so)" % (s.spiegel, s.woerter)
    return s


# ---- splitting: the model marks the starts, documents are runs ----

@dataclass
class Dokument:
    seiten: list
    art: str = ""
    absender: str = ""
    datum: str = ""
    titel: str = ""
    unklar: bool = False     # no title a person would search for: the closing message asks
    pruefen: str = ""        # why its split is doubtful (dokumente#12): the closing message names it


ANWEISUNG = """Du trennst einen gescannten Papierstapel in einzelne Dokumente. Du bekommst den OCR-Text jeder Seite in der Reihenfolge des Stapels.

Für jede Seite:
- neu: true, wenn auf dieser Seite ein neues Dokument beginnt (ein neuer Brief, eine neue Rechnung, ein neuer Bescheid). Derselbe Absender schreibt oft mehrere Dokumente, im Stapel direkt hintereinander: jede Seite mit eigenem Datum und eigener Rechnungs-, Bescheid-, Beleg- oder Angebotsnummer ist neu, auch wenn der Absender derselbe ist wie davor. Ein Anschreiben, das Anlagen nennt, ist ein eigenes Dokument; jede Anlage mit eigenem Briefkopf, Datum oder eigener Nummer ist wieder neu. Eine Seite „Anlage“ oder „beigelegte …“ ohne eigenen Briefkopf gehört zum Dokument davor. Nicht neu ist nur eine echte Folgeseite ohne neues Datum und ohne neue Nummer („Seite 2 von 3“, AGB, Überweisungsträger, eine Liste, die weiterläuft). Ein anderer Absender ist ein starker Hinweis auf ein neues Dokument, aber kein Beweis.
- leer: true nur für eine Seite ohne Inhalt (Rauschen, durchscheinende Schrift der Rückseite).
- absender: kurz, wer die Seite geschrieben hat; leer, wenn es nicht dasteht, nie „unbekannt“.
- grund: ein kurzer Satz, warum neu oder nicht.

Für jedes Dokument, das du mit neu beginnst:
- erste_seite: die Nummer der Seite, auf der es beginnt
- art: Rechnung, Brief, Bescheid, Vertrag, Kontoauszug, Bescheinigung …
- absender: kurz, z. B. „Stadtwerke“ oder „Finanzamt Osnabrück“; leer, wenn er nicht dasteht, nie „unbekannt“
- datum: das Datum des Schreibens als JJJJ-MM-TT, JJJJ-MM wenn nur Monat und Jahr dastehen („Dezember 2007“), leer wenn keins zu sehen ist
- titel: womit eine Person es später sucht: worum es geht, in Alltagsworten, und was es ist, z. B. „Kfz-Versicherung Antrag“, „Rechnung Schornsteinfeger 2023“ oder „Jährliche Wertmitteilung Fondspolice“; kurz und deutsch, ohne Absender und Datum, nie die Überschrift eines Formulars, nie nur „Dokument“ oder „Verschiedene Daten“; leer, wenn du es nicht erkennst

Die erste Seite des Auszugs ist immer neu. Antworte nur mit JSON in genau dieser Form:
{"seiten":[{"seite":1,"neu":true,"leer":false,"absender":"…","grund":"…"}],"dokumente":[{"erste_seite":1,"art":"…","absender":"…","datum":"JJJJ-MM-TT","titel":"…"}]}"""


BENENNEN = """Du bekommst den OCR-Text eines gescannten Dokuments, Seite für Seite. Es ist genau ein Dokument; wo es beginnt und endet, steht fest.

Bestimme:
- art: Rechnung, Brief, Bescheid, Vertrag, Kontoauszug, Bescheinigung …
- absender: kurz, z. B. „Stadtwerke“ oder „Finanzamt Osnabrück“; leer, wenn er nicht dasteht, nie „unbekannt“
- datum: das Datum des Schreibens als JJJJ-MM-TT, JJJJ-MM wenn nur Monat und Jahr dastehen („Dezember 2007“), leer wenn keins zu sehen ist
- titel: womit eine Person es später sucht: worum es geht, in Alltagsworten, und was es ist, z. B. „Kfz-Versicherung Antrag“, „Rechnung Schornsteinfeger 2023“ oder „Jährliche Wertmitteilung Fondspolice“; kurz und deutsch, ohne Absender und Datum, nie die Überschrift eines Formulars, nie nur „Dokument“ oder „Verschiedene Daten“; leer, wenn du es nicht erkennst

Antworte nur mit JSON in genau dieser Form:
{"art":"…","absender":"…","datum":"JJJJ-MM-TT","titel":"…"}"""


def nachricht(seiten, anweisung=ANWEISUNG, kopf=None):
    """the model's messages for these pages, numbered 1..n as sent, never by their place in the stack: after
    the blanks went those skip, and the model answered 1, 2, 3 (#808); each page's text cut so a big stack fits"""
    limit = max(300, min(1500, 24000 // max(1, len(seiten))))
    teile = ["--- Seite %d ---\n%s" % (i, re.sub(r"\s+\n", "\n", s.text.strip())[:limit] or "(kein Text)") for i, s in enumerate(seiten, 1)]
    kopf = kopf or "%d Seiten, Seite 1 bis %d. Antworte für jede Seite.\n\n" % (len(seiten), len(seiten))
    return [{"role": "system", "content": anweisung}, {"role": "user", "content": kopf + "\n\n".join(teile)}]


# a first page: the recipient's address and a date or a number; a page two says so (#808)
FOLGESEITE = re.compile(r"(?<!siehe )(?<!auf )(?<!vgl\. )\bSeite\s*(?:[2-9]|[1-9]\d)\b|\b(?:Fortsetzung|Übertrag)\b", re.I)
ANSCHRIFT = re.compile(r"(?m)^\W{0,3}(?:\d{5}\s+[A-ZÄÖÜ][a-zäöüß]|(?:Herrn?|Frau|Familie|Firma)\b)")
DATUM = re.compile(r"\b\d{1,2}\s?\.\s?\d{1,2}\s?\.\s?(?:\d{4}|\d{2})\b")
NUMMER = re.compile(r"\b(?:Rech(?:nung)?s?|Beleg|Angebots?|Bescheid|Liefer(?:schein)?|Kunden|Auftrags?|Vertrags?)[\s.-]*(?:Nr|Nummer)\b"
                    r"|\bRechnung\s+\d{3,}", re.I)


# what tells two documents of one sender apart (#808): a document's own number, else its date;
# never a customer, object or district number, which every letter of that sender carries
BELEGNR = re.compile(r"\b(Rech(?:nung)?s?|Beleg|Angebots?|Antrags?|\w*bescheid|Liefer(?:schein)?|Gutschrift|(?:PA\s*/\s*)?LS)[\s.-]*(?:Nr|Nummer)\b\.?\.?"
                     r"(?:\s*[:#]?\s*([A-Z]{0,3}\d[\d/.-]*\d|\d))?|\b(Rechnung)\s+(\d{3,})\b", re.I)
TAG = re.compile(r"\b(\d{1,2})\s?\.\s?(\d{1,2})\s?\.\s?(\d{4}|\d{2})\b")


def kennung(text):
    """a page's dates (day, month, two-digit year), document numbers and kinds (the labels the numbers
    stand by: an OCR that puts a label and its value apart still keeps the label), from its head"""
    kopf = "\n".join((text or "").splitlines()[:40])
    funde = BELEGNR.findall(kopf)
    art = lambda w: "bescheid" if w.lower().endswith("bescheid") else "lief" if w.lower().replace(" ", "").endswith("ls") else w.lower()[:4]
    return ({(int(d), int(m), int(j) % 100) for d, m, j in TAG.findall(kopf)},
            {(n or n2).rstrip(".-/") for _, n, _, n2 in funde if n or n2},
            {art(w or w2) for w, _, w2, _ in funde})


def anders(seite, dok):
    """another document: numbers on both and none shared; else kinds on both and none shared (an
    invoice after a notice); else dates on both and none shared"""
    (t1, n1, a1), (t2, n2, a2) = seite, dok
    if n1 and n2:
        return not n1 & n2
    if a1 and a2 and not a1 & a2:
        return True
    return bool(t1 and t2 and not t1 & t2)


def briefkopf(text):
    """1 when the page reads like a document's first page, -1 like a later one, 0 when it cannot tell"""
    if FOLGESEITE.search(text or ""):
        return -1
    kopf = "\n".join((text or "").splitlines()[:40])
    return 1 if ANSCHRIFT.search(kopf) and (DATUM.search(kopf) or NUMMER.search(kopf)) else 0


ZAEHLUNG = re.compile(r"\b(?:Seite|Blatt)\s*(\d{1,2})\s*(?:von|/)\s*(\d{1,2})\b", re.I)


def zaehlt_weiter(davor, seite):
    """the page counts on from the one right before it: „Seite 3 von 6“ after „Seite 2 von 6“, the same total"""
    a, b = ZAEHLUNG.search(davor or ""), ZAEHLUNG.search(seite or "")
    return bool(a and b) and a.group(2) == b.group(2) and int(b.group(1)) == int(a.group(1)) + 1


def neuer_brief(seite, dok):
    """a letterhead page on a day of its own: a letter that only quotes the document's number"""
    return bool(seite[0] and dok[0] and not seite[0] & dok[0])


def json_aus(text):
    """the JSON object in a model's answer, fences and talk around it ignored"""
    if isinstance(text, dict):
        return text
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("keine JSON-Antwort")
    obj = json.loads(text[a:b + 1])
    if not isinstance(obj, dict) or not isinstance(obj.get("seiten"), list):
        raise ValueError("die Antwort hat keine Seitenliste")
    return obj


def entscheidungen(antwort, teil):
    """per stack page number: (neu, leer, absender); per first page: the document's details. The answer
    counts the pages as sent, 1..n: a number outside is no page"""
    nr = lambda k: teil[k - 1].nr if isinstance(k, int) and 1 <= k <= len(teil) else None
    seiten, dokumente = {}, {}
    for s in antwort.get("seiten") or []:
        if isinstance(s, dict) and nr(s.get("seite")):
            seiten[nr(s["seite"])] = (s.get("neu") is True, s.get("leer") is True, str(s.get("absender") or ""))
    for d in antwort.get("dokumente") or []:
        if isinstance(d, dict) and nr(d.get("erste_seite")):
            dokumente[nr(d["erste_seite"])] = d
    return seiten, dokumente


NIEMAND = re.compile(r"\W*(?:unbekannte?r?(?:\s+absender)?|unknown|unleserlich|nicht\s+\w+|keine?\s+(?:angabe|absender)\w*|n\.?/?a\.?)?\W*", re.I)
# titles that say nothing a person would search for
LEERER_TITEL = re.compile(r"\W*(?:(?:verschiedene|diverse|sonstige|unbekannt)\w*\b.*|(?:dokument|daten|unterlagen|formular|seite|text|schreiben|anlage)[\W\d]*)?", re.I | re.S)
# a page that says it is enclosed: „Anlage 2 zum Antrag“, „Beigelegte Auswertung“ (never „Anlagen: …“ under a letter)
BEIGELEGT = re.compile(r"(?im)\A(?:.*\n){0,5}?\W{0,3}(?:(?:beigelegt|beigefügt|beiliegend)e?[rsn]?\s+\w+|(?:Anlage|Anhang|Beiblatt)\b(?!\s*:))")
SPARTE = re.compile(r"\b(Kfz|Kraftfahrt|Kraftfahrzeug|Auto|Hausrat|Wohngebäude|Privathaftpflicht|Haftpflicht|Rechtsschutz|Unfall|Lebens|Risikolebens|"
                    r"Berufsunfähigkeits|Kranken|Krankenzusatz|Zahnzusatz|Reise|Tierkranken|Pflege)[\s-]*versicherung", re.I)


def bekannt(absender):
    """a sender the model named, "" for „Unbekannt“ and its like: that names nobody, so it is no other sender either"""
    return "" if NIEMAND.fullmatch(absender or "") else absender


def sache(d):
    """the kind of insurance an insurer's paper is about, „Kfz-Versicherung“, when its pages say it and its title does
    not; "" otherwise. The word a person searches for stood on every page and in no title. Only the insurer's own
    papers: a craftsman's invoice names his liability insurance too"""
    if not re.search(r"versicher|assekuranz", d.absender + " " + d.titel, re.I):
        return ""
    zahl = collections.Counter({"kraftfahrt": "kfz", "kraftfahrzeug": "kfz", "auto": "kfz"}.get(w.lower(), w.lower())
                               for s in d.seiten for w in SPARTE.findall(s.text or ""))
    wort, n = (zahl.most_common(1) or [("", 0)])[0]
    if n < 2 or wort in d.titel.lower():
        return ""
    return "Kfz-Versicherung" if wort == "kfz" else wort.capitalize() + "versicherung"


def sprechend(d):
    """the document's sender and title as a person would search for them; unklar when nothing says what it is: then the
    closing message asks, rather than a title being made up"""
    d.absender = bekannt(d.absender)
    if LEERER_TITEL.fullmatch(d.titel):
        d.titel = ""
    d.titel = " ".join(x for x in (sache(d), d.titel or (d.art if sache(d) else "")) if x)
    d.unklar = not d.titel


def wer(absender):
    """a sender as the model wrote it, comparable: lower case, letters and digits only, no legal form"""
    w = re.sub(r"[^a-z0-9äöüß]+", " ", bekannt(absender).casefold())
    w = re.sub(r"\b(gmbh|ag|kg|co|mbh|ug|e ?k|ohg|gbr|se)\b", " ", w)
    return " ".join(w.split())


def anderer(a, b):
    """two senders the model named, both known and not the same (one may be the other's short form)"""
    a, b = wer(a), wer(b)
    return bool(a and b and a not in b and b not in a)


def teilt(text, ken):
    """the current document's own number (five digits and more) is on this page too"""
    return bool(ken) and any(len(re.sub(r"\D", "", n)) >= 5 and n in (text or "") for n in ken[1])


def laeufe(seiten, flags, meta):
    """documents as runs from one start to the next, in reading order; the model's blank only for a
    bright page. A page the model left out continues the document before it: nothing is lost, nothing
    doubled. A page only ever extends the document of the page right before it (dokumente#12: a page
    two that waited for „its“ document landed in one 10 pages on, 14,16,26; and a run of one sender's
    one-page reports was taken by the next start, 27,18,20,…). The letterhead decides beside the model
    (#808): a page that says it is a page two continues the document, unless the model starts one there
    and its dates and numbers are another's, or the model names another sender for it; a letterhead
    page whose dates, numbers or sender are not the document's starts one. The one move left: a
    document that begins with its page two and has its page one right behind (dokumente#2: OS-Solar's
    sheet two lay before sheet one) gets page one first."""
    docs, leer, ken = [], [], None
    for s in seiten:
        neu, ist_leer, absender = flags.get(s.nr, (False, False, ""))
        if ist_leer and not s.eigen and (s.hell >= HELL or s.woerter < LEER_WOERTER):   # dokumente#2: a near-wordless page the model also calls blank
            s.leer, s.warum = True, "das Modell: leer"
            leer.append(s)
            continue
        kopf, k = briefkopf(s.text), kennung(s.text)
        fremd = bool(docs) and anderer(absender, docs[-1].absender)
        if docs and not fremd and zaehlt_weiter(docs[-1].seiten[-1].text, s.text):
            neu = False   # „Seite 3 von 6“ after „Seite 2 von 6“: one form, whatever dates and headings its pages carry
        elif docs and neu and not fremd and kopf <= 0 and BEIGELEGT.match(s.text or "") and not (k[1] and ken[1] and not k[1] & ken[1]):
            neu = False   # „Beigelegte Auswertung“, „Anlage 2“ without a letterhead: of the document it lies behind
        elif docs and kopf < 0:
            # a page two: of this document, unless the model starts one here on other dates and numbers,
            # or names another sender (dokumente#12: the Klinikum's page among the clinic's)
            neu = fremd or (neu and anders(k, ken))
        elif docs and kopf > 0 and (anders(k, ken) or fremd):
            neu = True
        elif docs and neu and not fremd and kopf >= 0 and teilt(s.text, ken) and not (kopf > 0 and "antr" in ken[2] and neuer_brief(k, ken)):
            # one document over several sheets, each with its head and the same number (dokumente#2:
            # Krapp's delivery note, „Blatt“ 1-4, PA/LS-Nr. 251466 on every front)
            neu = False
        if not docs or neu:
            ken = k
            d = meta.get(s.nr) or {}
            docs.append(Dokument(seiten=[s], art=str(d.get("art") or ""), absender=str(d.get("absender") or absender),
                                 datum=str(d.get("datum") or ""), titel=str(d.get("titel") or "")))
        else:
            docs[-1].seiten.append(s)
            ken = tuple(a | b for a, b in zip(ken, k))
    for d in docs:
        if len(d.seiten) >= 2:
            eins, zwei = d.seiten[:2]
            if briefkopf(eins.text) < 0 and briefkopf(zwei.text) > 0 and not anders(kennung(eins.text), kennung(zwei.text)):
                d.seiten[:2] = [zwei, eins]   # its page one lay behind its page two
        if not d.titel:   # the model named a page of it that came in late (dokumente#2): what is still empty
            m = next((meta[p.nr] for p in d.seiten if meta.get(p.nr)), None)
            if m:
                d.art, d.absender, d.datum, d.titel = (getattr(d, k) or str(m.get(k) or "") for k in ("art", "absender", "datum", "titel"))
    return docs, leer


def zweifel(d, geraten=()):
    """why a document's split is doubtful, German for the closing message, or "": pages the model never
    answered for (they went by their letterhead), a first page that says it is a page two (dokumente#12:
    another hospital's page among a clinic's reports), or a long run of pages of which few say they are a
    page two (dokumente#12: 28 one-page reports of a rehab file filed as one „Lungenfunktionsprüfung“)"""
    ohne = [s.nr for s in d.seiten if s.nr in geraten]
    if ohne:
        return "das Modell hat für %s nicht geantwortet" % ("Seite %d" % ohne[0] if len(ohne) == 1 else "%d Seiten" % len(ohne))
    if briefkopf(d.seiten[0].text) < 0:
        return "beginnt mit einer Folgeseite, der Anfang fehlt oder liegt in einem anderen Dokument"
    folge = d.seiten[1:]
    if len(d.seiten) >= LANG and 2 * sum(1 for s in folge if FOLGESEITE.search(s.text or "")) < len(folge):
        return "%d Seiten, kaum eine sagt, dass sie weitergeht" % len(d.seiten)
    return ""


def fenster(n):
    """(start, end) windows over n pages: one up to AB_FENSTER, else FENSTER wide every SCHRITT"""
    if n <= AB_FENSTER:
        return [(0, n)]
    out, a = [], 0
    while True:
        out.append((a, min(n, a + FENSTER)))
        if a + FENSTER >= n:
            return out
        a += SCHRITT


def befragen(teil, frage, roh, fenster_nr):
    """one window's decisions, and the pages the model never answered for. An answer that leaves pages
    out, or starts far fewer documents than the pages' letterheads show, is asked again once; pages
    still missing then are asked in pieces of KLEIN, each with the page before as its context
    (dokumente#12: the box's second window, 25 pages, answered for its first page twice, and the rest
    went by the letterhead into one document); what is missing after that goes by the letterhead
    (#808). Every answer lands in roh as it came."""
    kopf = [briefkopf(s.text) for s in teil]
    text_neu = {teil[0].nr} | {s.nr for s, k in zip(teil, kopf) if k > 0}
    messages, f, m = nachricht(teil), None, None
    for versuch in (1, 2):
        text = frage(messages)
        roh.append({"fenster": fenster_nr, "versuch": versuch, "seiten": [s.nr for s in teil], "antwort": text})
        try:
            f2, m2 = entscheidungen(json_aus(text), teil)
        except ValueError:
            if f is None and versuch == 2:
                raise
            if f is None:
                continue
            break   # the second answer broke: the first stands
        if f is None or len(f2) >= len(f):
            f, m = f2, m2
        fehlt = [i for i, s in enumerate(teil, 1) if s.nr not in f]
        neu = {teil[0].nr} | {nr for nr, (n, _, _) in f.items() if n}
        zu_wenig = len(text_neu) >= 2 and 2 * len(neu) <= len(text_neu)
        if versuch == 2 or not (fehlt or zu_wenig):
            break
        warum = []
        if fehlt:
            warum.append("Seiten %s fehlen in deiner Antwort" % ", ".join(map(str, fehlt)))
        if zu_wenig:
            warum.append("du beginnst %d Dokumente, aber auf den Seiten %s steht ein Briefkopf (Anschrift mit Datum oder Nummer)"
                         % (len(neu), ", ".join(str(i) for i, k in enumerate(kopf, 1) if k > 0)))
        messages = messages + [{"role": "assistant", "content": text},
                               {"role": "user", "content": "Prüfe noch einmal: %s. Antworte für jede Seite 1 bis %d, im selben JSON." % ("; ".join(warum), len(teil))}]
    if len(teil) > KLEIN and any(s.nr not in f for s in teil):
        stueck_fragen(teil, f, m, frage, roh, fenster_nr)
    geraten = set()
    for s, k in zip(teil, kopf):
        if s.nr not in f:
            f[s.nr] = (k > 0, False, "")
            geraten.add(s.nr)
        elif zu_wenig and k > 0:
            f[s.nr] = (True,) + f[s.nr][1:]
    return f, m, geraten


def stueck_fragen(teil, f, m, frage, roh, fenster_nr):
    """the pages of teil the model left out, asked in pieces of at most KLEIN, each after the page before
    it: that one is the piece's first page, always „neu“ to the model, so its answer is not taken. A
    piece whose answer is no JSON stays unanswered; a model that fails fails the split (#831)."""
    versuch, i = 2, 0
    while i < len(teil):
        if teil[i].nr in f:
            i += 1
            continue
        a = max(0, i - 1)
        stueck = teil[a:i + KLEIN]
        versuch += 1
        text = frage(nachricht(stueck))
        roh.append({"fenster": fenster_nr, "versuch": versuch, "seiten": [s.nr for s in stueck], "antwort": text})
        try:
            f2, m2 = entscheidungen(json_aus(text), stueck)
        except ValueError:
            f2, m2 = {}, {}
        for s in stueck[i - a:]:
            if s.nr in f2 and s.nr not in f:
                f[s.nr] = f2[s.nr]
                if s.nr in m2:
                    m[s.nr] = m2[s.nr]
        i += KLEIN


def trennen(seiten, frage, roh=None):
    """the stack's documents from the model's answers (frage: messages → answer text); a window's
    page counts from its fourth page on, the first three are the window before's call"""
    flags, meta, roh, geraten = {}, {}, [] if roh is None else roh, set()
    for i, (a, b) in enumerate(fenster(len(seiten))):
        f, m, g = befragen(seiten[a:b], frage, roh, i + 1)
        for pos, s in enumerate(seiten[a:b]):
            if i == 0 or pos >= 3:
                flags[s.nr] = f.get(s.nr, (False, False, ""))
                geraten.discard(s.nr)
                if s.nr in g:
                    geraten.add(s.nr)
                if s.nr in m:
                    meta[s.nr] = m[s.nr]
                else:
                    meta.pop(s.nr, None)
    docs, leer = laeufe(seiten, flags, meta)
    for d in docs:
        d.pruefen = zweifel(d, geraten)
    return docs, leer


def stuecke(seiten):
    """the runs of content pages between separator sheets (#814); separators and blanks dropped"""
    out = [[]]
    for s in seiten:
        if s.trenner:
            out.append([])
        elif not s.leer:
            out[-1].append(s)
    return [r for r in out if r]


def benennen(stuecke, frage, roh):
    """the separators' documents, as they stand, each named by the model (#814): kind, sender, date, title.
    An answer that is no JSON leaves that one unnamed; a model that fails is not asked again (it may
    have waited half an hour for the card already). (documents, how many unnamed, the first reason)"""
    docs, ohne, grund = [], 0, ""
    for i, teil in enumerate(stuecke, 1):
        d = {}
        if not grund:
            try:
                text = frage(nachricht(teil, BENENNEN, "Ein Dokument, %d Seiten.\n\n" % len(teil)))
                roh.append({"fenster": i, "versuch": 1, "seiten": [s.nr for s in teil], "antwort": text})
                a, b = text.find("{"), text.rfind("}")
                d = json.loads(text[a:b + 1]) if 0 <= a < b else None
                if not isinstance(d, dict):
                    raise ValueError("keine JSON-Antwort")
            except ValueError:
                d = {}
            except Exception as e:
                grund = str(e)[:160] or type(e).__name__
        ohne += not d
        docs.append(Dokument(seiten=teil, art=str(d.get("art") or ""), absender=str(d.get("absender") or ""),
                             datum=str(d.get("datum") or ""), titel=str(d.get("titel") or "")))
    return docs, ohne, grund or "keine JSON-Antwort"


# ---- the model, through the lease's proxy ----

def http_json(url, method="GET", key="", body=None, timeout=30):
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode())
    req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode() or "{}")


def karte_vergeben(cfg):
    """why the household model is not there now, or "": the card lent to another mode"""
    if not cfg.model_lease:
        return ""
    try:
        l = http_json(cfg.model_lease, timeout=10)
    except Exception:
        return ""
    mode = l.get("mode") or ""
    if mode and mode != "haushalt":
        return "%s hält die Grafikkarte im Modus %s" % (l.get("holder") or "jemand", mode)
    return ""


class ModellWeg(Exception):
    """the household model did not answer: the card lent past the wait (#831)"""


def modell_fehlt(e):
    """the split failed because the model failed (connection, timeout, 5xx, the card), not the answer (#831)"""
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500
    return isinstance(e, (ModellWeg, OSError, http.client.HTTPException))


def modell_antwortet(cfg):
    """"" when the household model answers now, else why not: the card lent, or the router behind the
    lease's proxy silent. The proxy lists the household model either way; only the router's own
    fields on it (its status) say the router answered (lease.go catalogue)"""
    if not cfg.model_url:
        return "kein Modell eingerichtet"
    grund = karte_vergeben(cfg)
    if grund:
        return grund
    try:
        liste = http_json(cfg.model_url + "/models", key=cfg.model_key, timeout=10)
    except Exception as e:
        return str(e)[:160] or type(e).__name__
    erstes = (liste.get("data") or [{}])[0]
    return "" if set(erstes) - {"object", "id", "allowed_in_mode"} else "der Router hinter dem Proxy antwortet nicht"


def modell(cfg, warte=None):
    """a function messages → answer text, asking the household model; it waits while the card is lent"""
    def frage(messages):
        if not cfg.model_url:
            raise RuntimeError("kein Modell eingerichtet")
        bis = time.monotonic() + cfg.model_wait_s
        while (grund := karte_vergeben(cfg)):
            if time.monotonic() > bis:
                raise ModellWeg(grund)
            if warte:
                warte(grund)
            time.sleep(30)
        body = {"model": cfg.model_name, "messages": messages, "temperature": 0.1, "max_tokens": 8192,
                "response_format": {"type": "json_object"}, "chat_template_kwargs": {"enable_thinking": False}}
        out = http_json(cfg.model_url + "/chat/completions", "POST", cfg.model_key, body, timeout=600)
        return out["choices"][0]["message"].get("content") or ""
    return frage


# ---- PDFs, names, the consume folder ----

def anzahl(n, eins, viele):
    return "%d %s" % (n, eins if n == 1 else viele)


def sauber(s, n=60):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", s or "")
    return re.sub(r"\s+", " ", s).strip(" .-")[:n].strip()


def dateiname(d):
    """Paperless' title: "JJJJ-MM-TT Absender - Titel", parts it does not know left out"""
    datum = d.datum if re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", d.datum or "") else ""   # a month alone: „Dezember 2007“
    absender, titel = sauber(d.absender, 50), sauber(d.titel) or sauber(d.art) or "Dokument"
    name = (absender + " - " + titel) if absender else titel
    return sauber((datum + " " + name).strip(), 120) or "Dokument"


def frei(ordner, name, vergeben):
    """name.pdf, else name (2).pdf …: never over a file in the folder or one of this stack"""
    n = 1
    while True:
        kandidat = name + (" (%d)" % n if n > 1 else "") + ".pdf"
        if kandidat not in vergeben and not os.path.exists(os.path.join(ordner, kandidat)):
            vergeben.add(kandidat)
            return kandidat
        n += 1


def pdf_aus_bildern(cfg, bilder, ziel):
    from PIL import Image
    import img2pdf, io
    pngs = []
    for p in bilder:
        buf = io.BytesIO()
        Image.open(p).save(buf, format="PNG", dpi=(cfg.dpi, cfg.dpi))
        pngs.append(buf.getvalue())
    with open(ziel, "wb") as f:
        f.write(img2pdf.convert(pngs))


def pdf_aus_original(original, seiten, ziel):
    """the original PDF's pages, as they were (text layer included), turned where OSD said so"""
    r = run(["qpdf", "--empty", "--pages", original, ",".join(str(s.quelle) for s in seiten), "--", ziel])
    if r.returncode not in (0, 3):  # 3: warnings, the file is written
        raise RuntimeError("qpdf: " + (r.stderr or "").strip()[-300:])
    for i, s in enumerate(seiten, 1):
        if s.drehung:
            r = run(["qpdf", ziel, "--replace-input", "--rotate=+%d:%d" % (s.drehung, i)])
            if r.returncode not in (0, 3):
                raise RuntimeError("qpdf: " + (r.stderr or "").strip()[-300:])


def pdf_aus_seiten(cfg, original, seiten, ziel):
    """these pages, in this order, as one PDF: the original's own, or the scanned images"""
    if original.lower().endswith(".pdf"):
        pdf_aus_original(original, seiten, ziel)
    else:
        pdf_aus_bildern(cfg, [s.bild for s in seiten], ziel)


def ablegen(cfg, pdf, name):
    """the PDF into <consume>/<tag>/name, whole or not at all: staged as ._scan-*.part (Paperless
    ignores it), then renamed; Paperless' user owns it, so it can remove it once filed"""
    ordner = os.path.join(cfg.consume, cfg.tag)
    if not os.path.isdir(ordner):
        os.mkdir(ordner, 0o755)
        try:
            os.chown(ordner, *cfg.owner)
        except OSError:
            pass
    stage = os.path.join(ordner, "._scan-%d.part" % time.monotonic_ns())
    shutil.copyfile(pdf, stage)
    with open(stage, "rb+") as f:
        os.fsync(f.fileno())
    os.chmod(stage, 0o644)
    try:
        os.chown(stage, *cfg.owner)
    except OSError:
        pass
    os.rename(stage, os.path.join(ordner, name))


def melde(cfg, person, text):
    """one message to the person through bote-notify; to SCAN_NOTIFY when that person is not reachable"""
    for an in dict.fromkeys(p for p in (person, cfg.notify) if p):
        if not cfg.notify_url or not cfg.notify_token:
            break
        try:
            http_json(cfg.notify_url, "POST", cfg.notify_token, {"an": an, "text": text}, timeout=30)
            return True
        except Exception as e:
            log("meldung an %s: %s" % (an, e))
    log("keine Meldung zugestellt: " + text.splitlines()[0].split(":")[0][:60])
    return False


# ---- a stack „nur für mich“: through Paperless' API, then the person's ----

class PaperlessWeg(Exception):
    """Paperless did not answer, or refused (code): what waits for it is tried again later"""
    def __init__(self, text, code=0):
        super().__init__(text)
        self.code = code


def formular(teile, grenze):
    """multipart/form-data: (name, text) or (name, (file name, bytes))"""
    out = b""
    for name, wert in teile:
        out += b"--" + grenze.encode() + b"\r\n"
        if isinstance(wert, tuple):
            out += ('Content-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: application/pdf\r\n\r\n'
                    % (name, wert[0].replace('"', "'"))).encode() + wert[1]
        else:
            out += ('Content-Disposition: form-data; name="%s"\r\n\r\n%s' % (name, wert)).encode()
        out += b"\r\n"
    return out + b"--" + grenze.encode() + b"--\r\n"


class Paperless:
    """Paperless' API as Dokumente's user (PAPERLESS_TOKEN). The consume folder files without an
    owner, for the whole household; an upload belongs to who uploaded it, so a stack „nur für mich“
    goes in as Dokumente's upload, which no one else in the family sees, is found again by its
    checksum once Paperless filed it, and is then given to the person (only the owner may give a
    document away, or anyone an unowned one). Dokumente keeps view and change, as on every
    document, for the contracts and invoices. Paperless' administrators see every document."""

    def __init__(self, cfg):
        self.cfg = cfg

    def anfrage(self, method, path, body=None, form=None):
        if not self.cfg.paperless_url or not self.cfg.paperless_token:
            raise PaperlessWeg("kein PAPERLESS_URL oder PAPERLESS_TOKEN")
        headers = {"Authorization": "Token " + self.cfg.paperless_token, "Accept": "application/json"}
        data = None
        if form is not None:
            grenze = "dokumente-%d" % time.monotonic_ns()
            data, headers["Content-Type"] = formular(form, grenze), "multipart/form-data; boundary=" + grenze
        elif body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        r = urllib.request.Request(self.cfg.paperless_url + path, method=method, data=data, headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=120) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raise PaperlessWeg("Paperless: %d bei %s %s" % (e.code, method, path.split("?")[0]), e.code) from None
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise PaperlessWeg("Paperless: %s" % (str(e) or type(e).__name__)) from None

    def benutzer(self, login):
        """the Paperless user's id for a login, None when Paperless has none (never logged in)"""
        res = self.anfrage("GET", "/api/users/?username__iexact=" + urllib.parse.quote(login)) or {}
        return next((u["id"] for u in res.get("results") or [] if str(u.get("username", "")).casefold() == login.casefold()), None)

    def tag(self, name):
        res = self.anfrage("GET", "/api/tags/?name__iexact=" + urllib.parse.quote(name)) or {}
        t = next((t for t in res.get("results") or [] if str(t.get("name", "")).casefold() == name.casefold()), None)
        if t is None:   # as the consume folder makes it: for the whole household
            t = self.anfrage("POST", "/api/tags/", {"name": name, "matching_algorithm": 0, "owner": None})
        return t["id"]

    def tags(self):
        """every tag Dokumente sees: name (folded) → id"""
        return {str(t.get("name", "")).casefold(): t["id"] for t in (self.anfrage("GET", "/api/tags/?page_size=10000") or {}).get("results") or []}

    def dokument(self, doc):
        """a document as Paperless has it now, with who may see it; None when it is gone (deleted, in the trash)"""
        try:
            return self.anfrage("GET", "/api/documents/%d/?full_perms=true" % doc)
        except PaperlessWeg as e:
            if e.code in (403, 404):
                return None
            raise

    def hochladen(self, pdf, name, tag, titel=""):
        with open(pdf, "rb") as f:
            inhalt = f.read()
        self.anfrage("POST", "/api/documents/post_document/", form=[("document", (name, inhalt)), ("title", titel or name[:-4]), ("tags", str(tag))])

    def mit_pruefsumme(self, summen):
        """the documents Dokumente sees with this original's checksum: (id, owner). Paperless 3 keeps
        the SHA-256 of the original, Paperless 2 its MD5 (the box's 3.0 answered 0 to every MD5 and
        13 documents stayed Dokumente's, 2026-10-29): asked with each sum the entry has, SHA-256 first."""
        for k in ("sha256", "md5"):
            if summen.get(k):
                res = self.anfrage("GET", "/api/documents/?checksum__iexact=%s&fields=id,owner" % summen[k]) or {}
                docs = [(d["id"], d.get("owner")) for d in res.get("results") or []]
                if docs:
                    return docs
        return []

    def feld(self, name):
        """a custom field's id by its name (laib's paperless template makes „Stapel“, laib#909); None without it"""
        res = self.anfrage("GET", "/api/custom_fields/?name__iexact=" + urllib.parse.quote(name)) or {}
        return next((f["id"] for f in res.get("results") or [] if str(f.get("name", "")).casefold() == name.casefold()), None)

    def stapel_setzen(self, doc, feld, zeit):
        """the document's „Stapel“ is the stack's id; one that names another stack stays (a file filed
        before, by another stack). The list replaces the document's, so its other fields go back as they were."""
        have = {c["field"]: c.get("value") for c in (self.anfrage("GET", "/api/documents/%d/" % doc) or {}).get("custom_fields") or []}
        if have.get(feld) not in (None, "", zeit):
            return False
        if have.get(feld) != zeit:
            have[feld] = zeit
            self.anfrage("PATCH", "/api/documents/%d/" % doc, {"custom_fields": [{"field": f, "value": v} for f, v in have.items()]})
        return True

    def geben(self, doc, besitzer, ich):
        """the person owns it; who could see and change it still can (the workflow gave Gesundheit
        view and change: set_permissions replaces, and a record „nur für mich“ was lost to it), and Dokumente too"""
        alt = (self.anfrage("GET", "/api/documents/%d/?full_perms=true" % doc) or {}).get("permissions") or {}
        rechte = {}
        for k in ("view", "change"):
            users = [u for u in ((alt.get(k) or {}).get("users") or []) if u != besitzer]
            rechte[k] = {"users": sorted(set(users) | {ich}), "groups": list((alt.get(k) or {}).get("groups") or [])}
        self.anfrage("PATCH", "/api/documents/%d/" % doc, {"owner": besitzer, "set_permissions": rechte})


def sichtbar(d, wem):
    """whether the Paperless user wem can open the document: the household's (nobody's), theirs, or shown to them"""
    return wem is not None and (d.get("owner") in (None, wem) or wem in (((d.get("permissions") or {}).get("view") or {}).get("users") or []))


def vorn_zuerst(cfg, bilder):
    """the raw pages in reading order: a feeder that gives each sheet's back first, its front first again"""
    bilder = list(bilder)
    if cfg.duplex and cfg.back_first:
        return [b for i in range(0, len(bilder) - 1, 2) for b in (bilder[i + 1], bilder[i])] + (bilder[-1:] if len(bilder) % 2 else [])
    return bilder


def pruefe_stapel(cfg, zeit):
    """`scan.py pruefe <stapel>`: a kept stack judged again as the next redo would, one line of numbers per page beside
    what was decided then; no text, no title, and nothing changed (the pages are copied into a folder of its own)"""
    ordner = os.path.join(cfg.data, zeit)
    try:
        with open(os.path.join(ordner, "stapel.json")) as f:
            bilder = json.load(f).get("bilder") or rohseiten(os.path.join(ordner, "roh"), cfg.duplex)
    except (OSError, ValueError):
        return "Den Stapel %s gibt es im Archiv nicht (mehr)." % zeit
    if not bilder:
        return "Der Stapel %s kam nicht vom Scanner: hier gibt es keine Rückseiten zu vergleichen." % zeit
    try:
        with open(os.path.join(ordner, "plan.json")) as f:
            plan = json.load(f)
    except (OSError, ValueError):
        plan = {}
    alt = {(len(bilder) + 1 - s["nr"] if plan.get("umgedreht") else s["nr"]): "leer" if s.get("leer") else "Trennblatt" if s.get("trenner") else "da" for s in plan.get("seiten") or []}
    zeilen = ["Seite  hell  Papier  Durchschein  zu Seite  Stärke  Marken  eigene  dichteste  Wörter  damals  jetzt"]
    with tempfile.TemporaryDirectory() as d:
        for i, src in enumerate(vorn_zuerst(cfg, bilder), 1):
            pfad = os.path.join(d, "s-%d%s" % (i, os.path.splitext(src)[1]))
            shutil.copyfile(src, pfad)
            r = bilder.index(src)
            s = pruefe_seite(pfad, i, **seite_vergleichen(cfg, bilder, r, pfad))
            m = Befund(**s.mess)
            zu = m.zu and vorn_zuerst(cfg, bilder).index(bilder[r + m.zu]) + 1
            jetzt_ = "Trennblatt" if s.trenner else "leer" if s.leer else "fraglich" if s.fraglich else "da"
            zeilen.append("%5d  %.3f  %.3f  %11.3f  %8d  %6.3f  %6d  %6d  %9d  %6d  %6s  %s" % (
                s.nr, s.hell, m.grund, m.korr, zu, m.blass, m.marken, m.eigen, m.dicht, s.woerter, alt.get(s.nr, "-"), jetzt_))
    return "\n".join(zeilen)


def platz(stapel, name):
    """a document for the log: its place in the stack, never its name"""
    return stapel.abgelegt.index(name) + 1 if name in stapel.abgelegt else 0


def nein(text):
    return {"ok": False, "text": text}


def kurz(t):
    return t if len(t) <= KURZ else t[:KURZ - 1].rstrip() + "…"


def eine_zeile(s):
    return " ".join(str(s or "").split())


def wann(zeit, now):
    """a stack by when it began: „heute 17:07“, „20.12. 09:30“"""
    t = datetime.datetime.strptime(zeit, "%Y-%m-%dT%H-%M-%S")
    return ("heute " if t.date() == datetime.datetime.fromtimestamp(now).date() else t.strftime("%d.%m. ")) + t.strftime("%H:%M")


def rohseiten(roh, duplex):
    """the readable raw pages of a stack's roh/ in scan order, up to the first broken one; never half a sheet"""
    bilder = []
    for pfad in sorted(glob.glob(os.path.join(roh, "bild-*.pnm"))):
        try:
            lies_pnm(pfad)
        except ValueError:
            break
        bilder.append(pfad)
    if duplex and len(bilder) % 2:
        bilder = bilder[:-1]
    return bilder


def offen(stapel, liste="privat"):
    """a stack's documents „nur für mich“ that are not the person's yet (a Stapel or its stapel.json);
    with "ablage", the household's whose Paperless id is not known yet"""
    privat = stapel.get(liste) if isinstance(stapel, dict) else getattr(stapel, liste)
    return [e for e in privat or [] if not e.get("fertig")]


def pruefsummen(pfad):
    """the original's checksums as Paperless may keep them: {"md5", "sha256"} (one pass over the file)"""
    hs = {"md5": hashlib.md5(), "sha256": hashlib.sha256()}
    with open(pfad, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            for h in hs.values():
                h.update(block)
    return {k: h.hexdigest() for k, h in hs.items()}


# ---- the stack, its archive and the status ----

@dataclass
class Stapel:
    zeit: str
    quelle: str                    # ordner | scanner
    person: str = ""
    datei: str = ""                # the inbox file's name
    bilder: list = field(default_factory=list)   # the scanner's raw pages, in scan order
    blatt: int = 0                 # sheets scanned whole
    grund: str = ""                # why the scanner stopped
    seit: float = 0                # WARTET since (epoch)
    erinnert: bool = False
    abgelegt: list = field(default_factory=list)  # file names in the consume folder
    nachholen: dict = field(default_factory=dict)  # the model failed the split (#831): seit, versuche, naechster, grund
    fuer: str = ""                 # "person": „nur für mich“, its documents become the person's; "": the household's
    privat: list = field(default_factory=list)     # „nur für mich“, per document: name, md5, sha256, hochgeladen, fertig, wie, grund
    ablage: list = field(default_factory=list)     # the household's, per document in the consume folder: name, md5, sha256, seit, fertig, wie, id (dokumente#15)
    spaet: bool = False            # Paperless was away when it closed: the person hears again once all are theirs
    phase: str = ""                # scannt | wartet-auf-rest | gescannt (queued) | trennt; "" once it ended (dokumente#14)
    eingereiht: float = 0          # when it joined the queue: a restart keeps the order
    pruefen: dict = field(default_factory=dict)    # document name → why its split is doubtful (dokumente#12)
    wie: str = ""                  # "eins": the whole stack is one document (chosen at the start), "": the box splits it
    titel: str = ""                # its title, when the person gave one with „eins“
    meldung: str = ""              # the last message about it: a reply that quotes it means this stack
    unklar: list = field(default_factory=list)     # the documents nothing gave a title: the person is asked
    bescheid: dict = field(default_factory=dict)   # „Scan fertig“, held until the person can open the documents: seit, seiten, dazu
    vorher: list = field(default_factory=list)     # a redo: the Paperless ids of the documents it replaces, into the trash once the new ones are there
    ersetzt: str = ""              # what became of them: weg (in the trash) | da
    umlegen: dict = field(default_factory=dict)    # a change under way: wie (eins | getrennt), neu (its new documents), seit
    umgelegt: str = ""             # "eins": put together after the split, plan.json still holds the split


class Dienst:
    def __init__(self, cfg, now=time.time):
        self.cfg, self.now = cfg, now
        self.offen = None          # a scanner stack waiting for the rest
        self.gesehen = {}          # inbox file → (size, mtime, stable since)
        self.letzte = []
        self.status = {}
        self.suche, self.pruefung = {}, {}   # the scanner's setup (#571), kept across every status
        self.aufgeraeumt = 0
        self.geblickt = 0          # the last status written: idle, a look follows blick_s later (#785)
        self.nachholen = {}        # zeit → a stack whose split waits for the model (#831)
        self.gepingt = 0           # when the model was last asked whether it answers
        self.uebergabe = {}        # zeit → a stack „nur für mich“ whose documents are not all the person's yet
        self.umlegen = {}          # zeit → a stack being put together or apart, until Paperless has the new and not the old
        self.ersetzen = {}         # zeit → a stack split again whose earlier documents are still in Paperless
        self.bescheide = {}        # zeit → a stack whose „Scan fertig“ waits until the person can open its documents
        self.markieren = {}        # zeit → a household stack whose documents Paperless has not shown with their id yet (dokumente#15)
        self.letzter_auftrag = {}  # the last order and whether it was taken (dokumente#16): Homes shows a refusal in place
        self.stapel_feld, self.feld_gefragt = 0, -3600   # Paperless' „Stapel“ field id, asked once; while missing, hourly
        self.uebergeben_at = 0
        # dokumente#14: the scanner and the split run side by side. The status shows both: the scanner's
        # stack (scannt, wartet-auf-rest), the one being split (trennt, legt-ab), the queue between them,
        # and what the last one did (bereit, fertig, fehler)
        self.reihe = []            # the stacks scanned and waiting for the split, in order
        self.in_arbeit = None      # the stack the worker splits and files
        self.lage_scan = self.lage_arbeit = self.lage_ruhe = None
        self.lock = threading.RLock()
        self.wach = threading.Event()
        self.faden = None          # the worker thread (schleife); without one, tick() works the queue itself
        self.halt = False
        os.makedirs(os.path.join(cfg.data, "auftrag"), exist_ok=True)
        self.wieder_an()

    # status

    def zustand(self, zustand, detail, stapel=None, **mehr):
        """one part's state: the scanner's (scannt, wartet-auf-rest), the worker's (trennt, legt-ab), or
        the rest's (bereit, fertig, fehler; a stack's end clears its part); then the status as a whole"""
        with self.lock:
            lage = {"zustand": zustand, "detail": detail, "stapel": stapel, "mehr": mehr}
            if zustand in ("scannt", "wartet-auf-rest"):
                self.lage_scan = lage
            elif zustand in ("trennt", "legt-ab"):
                self.lage_arbeit = lage
            else:
                self.lage_ruhe = lage
                if stapel is not None:
                    self.lage_scan = None if gleich(self.lage_scan, stapel) else self.lage_scan
                    self.lage_arbeit = None if gleich(self.lage_arbeit, stapel) else self.lage_arbeit
            self.schreiben()

    def schreiben(self):
        """the status file: `zustand` is the busiest part (scannt, wartet-auf-rest, then trennt or
        legt-ab, a queue alone is trennt too, then the rest), so laib's Operator sees a stack in work
        whichever part has it; beside it `einzug` (the scanner: frei, scannt, wartet-auf-rest), `trennt`
        (the stack the worker has, with its page) and `warten` (the queue), dokumente#14"""
        with self.lock:
            self._schreiben()

    def _schreiben(self):
        ruhe = self.lage_ruhe or {"zustand": "bereit", "detail": "bereit", "stapel": None, "mehr": {}}
        oben = self.lage_scan or self.lage_arbeit or ruhe
        if not self.lage_scan and not self.lage_arbeit and self.reihe:
            n = len(self.reihe)
            oben = {"zustand": "trennt", "detail": "1 Stapel wartet aufs Trennen" if n == 1 else "%d Stapel warten aufs Trennen" % n,
                    "stapel": self.reihe[0], "mehr": {}}
        zustand, detail, stapel, mehr = oben["zustand"], oben["detail"], oben["stapel"], oben["mehr"]
        s = {"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "detail": detail,
             "zustand": zustand, "scanner": bool(self.cfg.scanner), "eingang": "scan-eingang", "kann": ["wie"],
             "stapel": stapel.zeit if stapel else "", "person": stapel.person if stapel else "",
             "fuer": (stapel.fuer or "haushalt") if stapel else "", "letzte": self.letzte,
             "einzug": self.lage_scan["zustand"] if self.lage_scan else "frei",
             "warten": [{"stapel": st.zeit, "person": st.person, "fuer": st.fuer or "haushalt", "quelle": st.quelle,
                         **({"seiten": len(st.bilder)} if st.bilder else {}),
                         "seit": datetime.datetime.fromtimestamp(st.eingereiht or self.now(), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
                        for st in self.reihe],
             "suche": self.suche, "pruefung": self.pruefung,
             "nachholen": [{"stapel": z, "versuche": st.nachholen.get("versuche", 0), "grund": st.nachholen.get("grund", ""),
                            "naechster": datetime.datetime.fromtimestamp(st.nachholen.get("naechster", 0), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
                           for z, st in sorted(self.nachholen.items())],
             "uebergabe": [{"stapel": z, "person": st.person, "offen": len(offen(st)), "grund": next((e.get("grund") for e in offen(st) if e.get("grund")), "")}
                           for z, st in sorted(self.uebergabe.items())]}
        if self.letzter_auftrag:
            s["auftrag"] = self.letzter_auftrag
        if self.lage_arbeit:
            a = self.lage_arbeit
            s["trennt"] = {"stapel": a["stapel"].zeit, "person": a["stapel"].person, "fuer": a["stapel"].fuer or "haushalt",
                           "schritt": a["zustand"], "detail": a["detail"], **{k: v for k, v in a["mehr"].items() if k in ("seite", "seiten")}}
        s.update({k: v for k, v in mehr.items() if not (zustand in ("trennt", "legt-ab") and k in ("seite", "seiten"))})
        if AUSWERTUNG:
            s["auswertung"] = dict(AUSWERTUNG)
        if zustand == "fehler":
            s["findings"] = [{"severity": "gelb", "detail": "Der letzte Stapel ist fehlgeschlagen: " + detail,
                              "fix": "laib scan redo --stapel %s" % s["stapel"] if s["stapel"] else "laib logs scan"}]
        elif zustand == "wartet-auf-rest":
            s["findings"] = [{"severity": "info", "detail": "Ein Stapel wartet auf den Rest: " + detail,
                              "fix": "laib scan weiter | abschliessen | verwerfen"}]
        elif self.nachholen:
            z = min(self.nachholen)
            s["findings"] = [{"severity": "info", "detail": "Das Trennen von Stapel %s wird nachgeholt, sobald das Hausmodell wieder antwortet" % z,
                              "fix": "nichts zu tun; sofort: laib scan redo --stapel %s" % z}]
        if self.uebergabe:
            z = min(self.uebergabe)
            alt = self.now() - min(e.get("hochgeladen") or self.now() for e in offen(self.uebergabe[z])) > EIN_TAG
            s["findings"] = s.get("findings", []) + [{"severity": "gelb" if alt else "info",
                "detail": "Dokumente „nur für %s“ aus Stapel %s sind noch nicht ganz in Paperless%s" % (
                    self.uebergabe[z].person, z, " (seit über einem Tag)" if alt else ""),
                "fix": "laib logs scan; Paperless erreichbar, und darf der Benutzer %s hochladen (add_document)?" % self.cfg.paperless_user}]
        if AUSWERTUNG.get("findings"):   # dokumente#5: the evaluation's own, beside the scan's
            s["findings"] = s.get("findings", []) + list(AUSWERTUNG["findings"])
        self.status, self.geblickt = s, self.now()
        pfad = os.path.join(self.cfg.data, "laib-status.json")
        with open(pfad + ".tmp", "w") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.replace(pfad + ".tmp", pfad)

    def ende(self, stapel, ende, meldung, dokumente=(), melden=True, status="", **zahlen):
        """the stack's closing message, its one line in the status's last stacks; a split to redo
        (#831) says so once, and its outcome replaces that line. The message is the person's; the status, which every
        agent of the box reads, gets `status`, else of a stack that filed something the first line (how many
        documents, never which)"""
        if melden:
            melde(self.cfg, stapel.person, meldung)
        with self.lock:
            stapel.meldung = meldung
            self._ende(stapel, ende, status or (meldung.splitlines()[0] if ende in ("fertig", "wartet") else meldung), dokumente, **zahlen)

    def _ende(self, stapel, ende, meldung, dokumente, **zahlen):
        stapel.phase = ""
        if stapel.nachholen:
            self.nachholen[stapel.zeit] = stapel
        else:
            self.nachholen.pop(stapel.zeit, None)
        if offen(stapel):
            self.uebergabe[stapel.zeit] = stapel
        if offen(stapel, "ablage"):
            self.markieren[stapel.zeit] = stapel
        self.letzte = ([{"stapel": stapel.zeit, "ende": ende, "quelle": stapel.quelle, "fuer": stapel.fuer or "haushalt", "person": stapel.person,
                         "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "dokumente": [self.dokument(stapel, t) for t in dokumente], "meldung": meldung, **zahlen}]
                       + [l for l in self.letzte if l.get("stapel") != stapel.zeit])[:10]
        zu = {"fertig": "fertig", "fehler": "fehler"}.get(ende, "bereit")
        self.zustand(zu, meldung.splitlines()[0], stapel)
        self.speichern(stapel, ende=ende)

    def titel(self, stapel, datei):
        """a document's title as the box filed it, or the person gave it: for the person's messages and Homes' page of
        their stacks, never the status or the log"""
        e = next((e for e in stapel.privat + stapel.ablage if e.get("name") == datei), {})
        return e.get("titel") or datei[:-4]

    def dokument(self, stapel, datei):
        """one document of a stack's line in the status: its Paperless id once known (dokumente#15), when Paperless did
        not take it, and whether its split is doubtful; no title and no file name: every agent of the box reads the
        status, and Homes asks Paperless, or here for the person themselves (`liste`)"""
        d = {}
        e = next((e for e in stapel.privat + stapel.ablage if e.get("name") == datei), {})
        if e.get("id"):
            d["id"] = e["id"]
        if e.get("wie") in ("nicht angenommen", "schon da"):
            d["paperless"] = e["wie"]
        if (stapel.pruefen or {}).get(datei):
            d["pruefen"] = stapel.pruefen[datei]   # dokumente#12: Homes can mark it
        return d

    def ids_zeigen(self, stapel):
        """the ids found since the stack closed, into its line of the last stacks"""
        for l in self.letzte:
            if l.get("stapel") == stapel.zeit:
                l["dokumente"] = [self.dokument(stapel, n) for n in stapel.abgelegt]

    def ordner(self, stapel):
        return os.path.join(self.cfg.data, stapel.zeit)

    def speichern(self, stapel, **mehr):
        """stapel.json, whole or not at all: a queued stack is this file (dokumente#14)"""
        pfad = os.path.join(self.ordner(stapel), "stapel.json")
        with self.lock:
            with open(pfad + ".tmp", "w") as f:
                json.dump({**stapel.__dict__, **mehr}, f, ensure_ascii=False, indent=1)
            os.replace(pfad + ".tmp", pfad)

    def neuer_stapel(self, quelle, person="", datei=""):
        while True:
            zeit = datetime.datetime.fromtimestamp(self.now()).strftime("%Y-%m-%dT%H-%M-%S")
            try:
                os.makedirs(os.path.join(self.cfg.data, zeit))
                break
            except FileExistsError:
                time.sleep(1)
        stapel = Stapel(zeit=zeit, quelle=quelle, person=person or self.cfg.notify, datei=datei)
        self.speichern(stapel)
        return stapel

    def protokoll(self, stapel, zeile):
        with open(os.path.join(self.ordner(stapel), "log.txt"), "a") as f:
            f.write(datetime.datetime.now().strftime("%H:%M:%S ") + zeile + "\n")

    def wieder_an(self):
        """after a restart: a waiting stack waits on; the queue is picked up again, the stack cut off
        mid-split first when nothing of it was filed (dokumente#14); one cut off mid-scan, or mid-filing,
        gets its FEHLER"""
        try:
            with open(os.path.join(self.cfg.data, "laib-status.json")) as f:
                alt = json.load(f)
        except (OSError, ValueError):
            alt = {}
        # what an earlier Dokumente wrote there with titles and file names goes at the first start
        self.letzte = [{**{k: v for k, v in l.items() if k != "datei"}, "meldung": str(l.get("meldung") or "").split("\n")[0].split(": ")[0] if l.get("ende") in ("fertig", "wartet") else
                        l.get("meldung"), "dokumente": [{k: v for k, v in d.items() if k not in ("titel", "datei")} for d in l.get("dokumente") or []]}
                       if any("titel" in d for d in l.get("dokumente") or []) or "datei" in l else l for l in alt.get("letzte") or []]
        self.suche, self.pruefung = alt.get("suche") or {}, alt.get("pruefung") or {}
        self.letzter_auftrag = alt.get("auftrag") or {}
        kaputt = []   # cut off mid-scan or mid-filing, whichever part the status showed
        for pfad in sorted(glob.glob(os.path.join(self.cfg.data, "*", "stapel.json"))):
            st = None
            try:
                with open(pfad) as f:
                    raw = json.load(f)
                if raw.get("nachholen") and not raw.get("abgelegt"):
                    st = Stapel(**{k: v for k, v in raw.items() if k in Stapel.__dataclass_fields__})
                    self.nachholen[st.zeit] = st
                elif raw.get("phase") == "gescannt" or (raw.get("phase") == "trennt" and not raw.get("abgelegt")):
                    st = Stapel(**{k: v for k, v in raw.items() if k in Stapel.__dataclass_fields__})
                    if st.phase == "trennt":
                        st.eingereiht = 0   # it was first: it is first again
                        self.protokoll(st, "nach einem Neustart wieder in der Reihe, das Trennen beginnt neu")
                    st.phase = "gescannt"
                    self.reihe.append(st)
                elif raw.get("phase") in ("scannt", "trennt"):
                    st = Stapel(**{k: v for k, v in raw.items() if k in Stapel.__dataclass_fields__})
                    kaputt.append(st)
                elif offen(raw) or offen(raw, "ablage") or raw.get("umlegen") or raw.get("bescheid") or raw.get("vorher"):
                    st = Stapel(**{k: v for k, v in raw.items() if k in Stapel.__dataclass_fields__})
                    if offen(st):
                        self.uebergabe[st.zeit] = st
                    if offen(st, "ablage"):
                        self.markieren[st.zeit] = st
                    if st.umlegen:
                        self.umlegen[st.zeit] = st
                    if st.bescheid:
                        self.bescheide[st.zeit] = st
                if st and st.vorher:
                    self.ersetzen[st.zeit] = st
            except (OSError, ValueError, TypeError, AttributeError):
                continue
        self.reihe.sort(key=lambda st: (st.eingereiht, st.zeit))
        zeit = alt.get("stapel") or ""
        stapel = None
        if any(st.zeit == zeit for st in self.reihe):
            zeit = ""   # in the queue again, not failed
        if zeit in self.nachholen:
            stapel = self.nachholen[zeit]
        elif ZEIT.match(zeit):
            try:
                with open(os.path.join(self.cfg.data, zeit, "stapel.json")) as f:
                    raw = json.load(f)
                stapel = Stapel(**{k: v for k, v in raw.items() if k in Stapel.__dataclass_fields__})
            except (OSError, ValueError, TypeError):
                stapel = None
        if stapel and stapel.zeit in self.nachholen and alt.get("zustand") == "trennt":
            stapel = None   # cut off in a redo before anything was filed: the next try redoes it (#831)
        if stapel and alt.get("zustand") in ("scannt", "trennt", "legt-ab") and stapel.zeit not in [st.zeit for st in kaputt]:
            kaputt.append(stapel)   # a stack from before the queue kept its phase
        for st in kaputt:
            st.nachholen = {}
            schon = "Schon in Paperless: %d Dokumente." % len(st.abgelegt) if st.abgelegt else "In Paperless liegt noch nichts davon."
            self.ende(st, "fehler", "Scan fehlgeschlagen: Der Dienst wurde mitten im Stapel neu gestartet. %s "
                      "Neu trennen: „laib scan redo --stapel %s“." % (schon, st.zeit))
        if stapel and alt.get("zustand") == "wartet-auf-rest":
            self.offen = stapel
            stapel.phase = "wartet-auf-rest"
            self.zustand("wartet-auf-rest", alt.get("detail") or "", stapel, blatt=stapel.blatt + 1, grund=stapel.grund)
        elif not kaputt:
            self.blick()

    # the loop

    def schleife(self):
        """the orders, the scanner and the inbox here; the queue in a thread of its own (dokumente#14)"""
        self.faden = threading.Thread(target=self.arbeiter, name="trennen", daemon=True)
        self.faden.start()
        while True:
            try:
                self.tick()
            except Exception:
                log(spur())
            time.sleep(self.cfg.poll_s)

    def arbeiter(self):
        while not self.halt:
            try:
                self.arbeiten()
            except Exception:
                log(spur())
            self.wach.wait(self.cfg.poll_s or 1)
            self.wach.clear()

    def arbeiten(self):
        """the queue, one stack after another; with nothing queued, a split to redo (#831)"""
        while True:
            with self.lock:
                if not self.reihe:
                    break
                stapel = self.reihe.pop(0)
            self.verarbeiten(stapel)
        if self.nachholen:
            self.nachholen_pruefen()

    def einreihen(self, stapel):
        """a stack scanned (or taken from the inbox, or to redo) into the queue, saved first: the scanner
        is free for the next (dokumente#14)"""
        with self.lock:
            if any(st.zeit == stapel.zeit for st in self.reihe) or gleich(self.in_arbeit, stapel):
                return
            stapel.phase, stapel.eingereiht = "gescannt", self.now()
            self.speichern(stapel)
            self.reihe.append(stapel)
            if gleich(self.lage_scan, stapel):
                self.lage_scan = None
            vor = len(self.reihe) - 1 + bool(self.in_arbeit)
            self.protokoll(stapel, "gescannt, wartet aufs Trennen" + (" (%d Stapel davor)" % vor if vor else ""))
            self.schreiben()
        self.wach.set()

    def leerlauf(self):
        """nothing scanned, queued or split now"""
        return not self.offen and not self.reihe and not self.in_arbeit

    def tick(self):
        if getattr(self, "neu_zeigen", False):   # dienst.py: the evaluation has news for the status
            self.neu_zeigen = False
            self.zeige()
        if self.leerlauf():
            self.usb_neu()
        if self.cfg.scanner and self.pruefung.get("geraet") != self.cfg.scanner and not self.offen:
            self.pruefen()   # a new SCANNER: does it answer
        for pfad in sorted(glob.glob(os.path.join(self.cfg.data, "auftrag", "*.json"))):
            try:
                with open(pfad) as f:
                    auftrag = json.load(f)
            except (OSError, ValueError):
                auftrag = {}
            os.unlink(pfad)
            self.auftrag(auftrag)
        if self.offen:
            self.warten()
        else:
            datei = self.eingang_fertig()
            if datei:
                self.ordner_stapel(datei)
        if self.faden is None:
            self.arbeiten()
        if (self.uebergabe or self.markieren or self.umlegen or self.bescheide or self.ersetzen) and self.now() - self.uebergeben_at >= self.cfg.uebergabe_s:
            self.uebergeben()
        if self.now() - self.aufgeraeumt > 3600:
            self.aufraeumen()
        if self.leerlauf() and self.status.get("zustand") in ("bereit", "fertig") and self.now() - self.geblickt >= self.cfg.blick_s:
            self.blick()

    def usb_neu(self):
        """a USB device plugged in or switched on after the start has no node here: podman passes the nodes
        there are when the container starts, and libusb opens the node sysfs names (#801). Idle only, the
        orders left where they are, and once per set of missing nodes: one podman cannot pass is no loop."""
        fehlt = usb_fehlt(self.cfg.usb_sys, self.cfg.usb_dev)
        marke = os.path.join(self.cfg.data, "usb-neustart.json")
        try:
            with open(marke) as f:
                schon = json.load(f)
        except (OSError, ValueError):
            schon = []
        if not fehlt or fehlt == schon:
            return
        with open(marke, "w") as f:
            json.dump(fehlt, f)
        log("USB: %s neu, der Container startet neu, damit er es sieht" % ", ".join(fehlt))
        self.zustand("bereit", "Der Scanner wurde neu eingeschaltet oder eingesteckt: der Dienst verbindet ihn neu, einen Moment")
        raise SystemExit(3)   # Restart=always brings it back with the new node

    def blick(self):
        """idle: knock on the scanner's port and say what the last stack did (#785); SANE stays closed"""
        ziel = adresse(self.cfg.scanner)
        if not self.cfg.scanner:
            teile = ["bereit", "nur der Ordner scan-eingang, kein Scanner eingerichtet"]
        elif not ziel:
            teile = ["bereit", "Scanner " + self.cfg.scanner]
        elif tcp(ziel[0], ziel[1], self.cfg.tcp_s):
            teile = ["bereit", "Scanner unter %s aus oder nicht im Netz, der Ordner scan-eingang geht" % ziel[0]]
        else:
            teile = ["bereit", "Scanner unter %s an" % ziel[0]]
        if self.letzte:
            l = self.letzte[0]
            try:
                tag = datetime.datetime.strptime(l.get("at") or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).astimezone().strftime("%d.%m.")
            except ValueError:
                tag = ""
            was = "%d Dokumente abgelegt" % len(l.get("dokumente") or []) if l.get("ende") == "fertig" else (l.get("ende") or "")
            if tag and was:
                teile.append("zuletzt am %s: %s" % (tag, was))
        if self.nachholen:
            teile.append("%d Stapel warten aufs Hausmodell, das Trennen wird nachgeholt" % len(self.nachholen)
                         if len(self.nachholen) > 1 else "1 Stapel wartet aufs Hausmodell, das Trennen wird nachgeholt")
        self.zustand("bereit", " · ".join(teile))

    def auftrag(self, a):
        akt, person = a.get("aktion"), a.get("person") or ""
        person = person if PERSON.match(person) else ""
        log("auftrag %s von %s" % (akt, a.get("von") or "?"))
        fuer = a.get("fuer") or "haushalt"
        if akt == "start":
            grund = "" if fuer == "haushalt" else self.privat_moeglich(fuer, person)
            if not grund and self.offen:
                grund = "Es wartet noch ein Stapel auf den Rest (ab Blatt %d): erst „weiter“, „abschliessen“ oder „verwerfen“." % (self.offen.blatt + 1)
            elif not grund and not self.cfg.scanner:
                grund = "Hier ist kein Scanner eingerichtet: lass den Scanner auf \\\\<box>\\data\\scan-eingang scannen."
            if grund:
                self.abgelehnt(a, person or (self.offen.person if self.offen else "") or self.cfg.notify, grund)
            else:
                stapel = self.neuer_stapel("scanner", person)
                stapel.fuer = "person" if fuer == "person" else ""
                if a.get("wie") == "eins":
                    stapel.wie, stapel.titel = "eins", sauber(str(a.get("titel") or ""), 120)
                self.speichern(stapel)
                self.angenommen(a)   # in the status with the stack's first „scannt“, before scanimage runs
                self.scanner_stapel(stapel)
        elif akt in ("weiter", "abschliessen", "verwerfen") and not self.offen:
            self.abgelehnt(a, person or self.cfg.notify, "Es wartet gerade kein Stapel auf den Rest: „%s“ hat nichts zu tun." % akt, melden=False)
        elif akt in ("weiter", "abschliessen", "verwerfen"):
            self.angenommen(a)
            stapel, self.offen = self.offen, None
            if person and not stapel.fuer:   # „nur für mich“ stays the starter's
                stapel.person = person
            if akt == "weiter":
                self.scanner_stapel(stapel)
            elif akt == "abschliessen":
                self.einreihen(stapel)
            else:
                self.ende(stapel, "abgebrochen", "Scan verworfen: %d Blatt gescannt, nichts abgelegt." % stapel.blatt)
        elif akt == "redo" and ZEIT.match(a.get("stapel") or ""):
            self.neu(a["stapel"], person)
        elif akt == "suchen":
            self.suchen()
        elif akt == "pruefen":
            self.pruefen()
        elif akt == "probe" and not self.offen:
            self.probe()
        else:
            log("auftrag %s: nichts zu tun (offen: %s)" % (akt, bool(self.offen)))

    def angenommen(self, a):
        """the order as the status carries it (dokumente#16): Homes tells a taken one from one not read yet"""
        self.letzter_auftrag = {"aktion": a.get("aktion") or "", "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                "angenommen": True, "fuer": a.get("fuer") or "haushalt", "person": a.get("person") or ""}

    def abgelehnt(self, a, an, grund, melden=True):
        """a refused order: its reason in the status at once, the stack's state as it was (dokumente#16), and to the person"""
        self.angenommen(a)
        self.letzter_auftrag.update(angenommen=False, grund=grund)
        if melden:
            melde(self.cfg, an, grund)
        self.zeige()

    def neu(self, zeit, person):
        """a redo by hand: the stack joins the queue (dokumente#14)"""
        with self.lock:
            schon = any(st.zeit == zeit for st in self.reihe) or (self.in_arbeit and self.in_arbeit.zeit == zeit) or (self.offen and self.offen.zeit == zeit)
        if schon:
            log("redo %s: der Stapel ist schon in Arbeit oder in der Reihe" % zeit)
            return
        try:
            with open(os.path.join(self.cfg.data, zeit, "stapel.json")) as f:
                raw = json.load(f)
            stapel = Stapel(**{k: v for k, v in raw.items() if k in Stapel.__dataclass_fields__})
        except (OSError, ValueError, TypeError):
            melde(self.cfg, person or self.cfg.notify, "Den Stapel %s gibt es im Archiv nicht (mehr)." % zeit)
            return
        if zeit in self.uebergabe:   # its uploads would be left Dokumente's, seen by no one in the family
            melde(self.cfg, person or stapel.person, "Den Stapel %s trenne ich erst neu, wenn seine Dokumente „nur für %s“ in Paperless sind: "
                  "Paperless hat sie noch nicht alle angenommen. Ich versuche es weiter." % (zeit, stapel.person))
            return
        if zeit in self.umlegen:
            melde(self.cfg, person or stapel.person, "Den Stapel %s trenne ich erst neu, wenn die Änderung an seinen Dokumenten fertig ist." % zeit)
            return
        stapel.person = person if person and not stapel.fuer else stapel.person
        if not stapel.bilder and stapel.quelle == "scanner":
            # killed after the scanner was through but before the page list was saved (the box, 2026-10-29
            # 17:54: 80 pages in roh/, "alle 0 Seiten sind leer"): the raw pages are the stack
            stapel.bilder = rohseiten(os.path.join(self.ordner(stapel), "roh"), self.cfg.duplex)
            if stapel.bilder:
                self.protokoll(stapel, "redo mit %d Rohseiten aus dem Archiv" % len(stapel.bilder))
        stapel.vorher = sorted({e["id"] for e in stapel.privat + stapel.ablage if e.get("id")} | set(stapel.vorher))
        stapel.ersetzt = ""
        if stapel.vorher:
            self.ersetzen[zeit] = stapel
        stapel.abgelegt, stapel.privat, stapel.ablage, stapel.spaet, stapel.pruefen, stapel.umgelegt, stapel.unklar, stapel.bescheid = [], [], [], False, {}, "", [], {}
        with self.lock:
            self.markieren.pop(zeit, None)
            self.bescheide.pop(zeit, None)
            self.nachholen.pop(zeit, None)
        self.einreihen(stapel)

    # way in A: the inbox folder

    def eingang_fertig(self):
        """the next inbox file whose size held still for stable_s, or None; (path, person)"""
        now = time.monotonic()
        da = set()
        for wurzel, ordner, dateien in os.walk(self.cfg.eingang):
            ordner[:] = [o for o in ordner if not o.startswith(".")]
            for name in sorted(dateien):
                if name.startswith((".", "~")) or name.lower().endswith(UNFERTIG):
                    continue
                pfad = os.path.join(wurzel, name)
                try:
                    st = os.stat(pfad)
                except OSError:
                    continue
                da.add(pfad)
                alt = self.gesehen.get(pfad)
                if not alt or alt[:2] != (st.st_size, st.st_mtime):
                    self.gesehen[pfad] = (st.st_size, st.st_mtime, now)
                elif st.st_size > 0 and now - alt[2] >= self.cfg.stable_s:
                    rel = os.path.relpath(pfad, self.cfg.eingang).split(os.sep)
                    person = rel[0].lower() if len(rel) > 1 and PERSON.match(rel[0].lower()) else ""
                    del self.gesehen[pfad]
                    return pfad, person
        self.gesehen = {p: v for p, v in self.gesehen.items() if p in da}
        return None

    def ordner_stapel(self, datei):
        pfad, person = datei
        stapel = self.neuer_stapel("ordner", person, os.path.basename(pfad))
        endung = os.path.splitext(pfad)[1].lower()
        # into the archive first: the inbox keeps nothing, a crash loses nothing
        shutil.move(pfad, os.path.join(self.ordner(stapel), "original" + endung))
        self.protokoll(stapel, "aus dem Eingang: %s (%s)" % (stapel.datei, person or "ohne Person"))
        if endung not in ENDUNGEN:
            self.ende(stapel, "fehler", "Scan fehlgeschlagen: %s kann ich nicht lesen (nur PDF, TIFF, JPG, PNG). Die Datei liegt im Archiv %s." % (stapel.datei, stapel.zeit),
                      status="Scan fehlgeschlagen: eine Datei aus dem Eingang kann ich nicht lesen (nur PDF, TIFF, JPG, PNG). Sie liegt im Archiv %s." % stapel.zeit)
            return
        self.einreihen(stapel)

    # way in B: the SANE scanner

    def scanimage(self, stapel, start):
        roh = os.path.join(self.ordner(stapel), "roh")
        os.makedirs(roh, exist_ok=True)
        return ([self.cfg.scanimage, "-d", self.cfg.scanner] + einzug(self.cfg.scanner, self.cfg.duplex, self.cfg.area)
                + ["--resolution", str(self.cfg.dpi), "--mode", self.cfg.mode, "--format=pnm",
                   "--batch=" + os.path.join(roh, "bild-%04d.pnm"), "--batch-start=%d" % start])

    def scanner_stapel(self, stapel):
        """scans until the feeder is empty; a stop mid-stack keeps the pages and waits for the rest"""
        weiter = bool(stapel.bilder)
        if weiter and self.cfg.duplex and len(stapel.bilder) % 2:
            stapel.bilder = stapel.bilder[:-1]   # never half a sheet: it is scanned again
        start = len(stapel.bilder) + 1
        roh = os.path.join(self.ordner(stapel), "roh")
        os.makedirs(roh, exist_ok=True)
        for pfad in glob.glob(os.path.join(roh, "bild-*.pnm")):
            if pfad not in stapel.bilder:
                os.unlink(pfad)   # half a sheet, or what followed a broken page: scanned again
        stapel.phase = "scannt"
        self.speichern(stapel)
        self.zustand("scannt", "scannt Seite %d" % start, stapel, seite=start)
        fehler_log = os.path.join(self.ordner(stapel), "scanimage-%d.log" % start)
        try:
            with open(fehler_log, "w") as err:
                p = subprocess.Popen(self.scanimage(stapel, start), stdout=subprocess.DEVNULL, stderr=err)
                n = 0
                while p.poll() is None:
                    neu = len(glob.glob(os.path.join(roh, "bild-*.pnm")))
                    if neu != n:
                        n = neu
                        self.zustand("scannt", "scannt Seite %d" % (n + 1), stapel, seite=n + 1)
                    time.sleep(0.5)
        except OSError as e:
            self.ende(stapel, "fehler", "Scan fehlgeschlagen: der Scanner lässt sich nicht starten (%s). In Paperless liegt nichts davon." % e)
            return
        with open(fehler_log) as f:
            stderr = f.read()
        self.protokoll(stapel, "scanimage ab Bild %d: %s" % (start, stderr.strip().replace("\n", " | ")[-500:]))
        bilder = []
        for pfad in sorted(glob.glob(os.path.join(roh, "bild-*.pnm"))):
            if pfad in stapel.bilder:
                bilder.append(pfad)
                continue
            try:
                lies_pnm(pfad)
                bilder.append(pfad)
            except ValueError as e:
                self.protokoll(stapel, "verworfen: %s" % e)
                break   # what follows a broken page is not to be trusted either; the next run removes it
        stapel.bilder = bilder
        # a clean end only when the feeder ran out; "Batch terminated" is every run's last line
        if "out of documents" in stderr.lower():
            if not stapel.bilder:
                self.ende(stapel, "abgebrochen", "Scan abgebrochen: kein Blatt im Einzug, nichts abgelegt.")
                return
            # the page list saved, then queued: the scanner is free for the next stack (dokumente#14)
            self.einreihen(stapel)
            return
        grund = scanner_grund(stderr)
        if self.cfg.duplex and len(stapel.bilder) % 2:
            os.unlink(stapel.bilder[-1])
            stapel.bilder = stapel.bilder[:-1]
        stapel.blatt = len(stapel.bilder) // 2 if self.cfg.duplex else len(stapel.bilder)
        if not stapel.bilder:
            ziel = adresse(self.cfg.scanner)
            aus = ziel and tcp(ziel[0], ziel[1], self.cfg.tcp_s)
            warum = aus_text(ziel[0]) if aus else "Der Scanner hat kein Blatt geliefert."
            self.ende(stapel, "fehler", "Scan fehlgeschlagen: %s In Paperless liegt nichts davon." % warum, einzelheiten=grund)
            return
        stapel.grund, stapel.seit, stapel.erinnert = grund, self.now(), False
        stapel.phase = "wartet-auf-rest"
        self.offen = stapel
        self.speichern(stapel)
        text = wartet_text(stapel)
        melde(self.cfg, stapel.person, text)
        self.zustand("wartet-auf-rest", text.splitlines()[0], stapel, blatt=stapel.blatt + 1, grund=grund)

    def warten(self):
        stapel = self.offen
        if not stapel.erinnert and self.now() - stapel.seit >= self.cfg.remind_s:
            stapel.erinnert = True
            self.speichern(stapel)
            melde(self.cfg, stapel.person, "Erinnerung: " + wartet_text(stapel))
        if self.now() - stapel.seit >= self.cfg.drop_s:
            self.offen = None
            self.ende(stapel, "abgebrochen", "Scan verworfen: der Stapel hat einen Tag auf den Rest gewartet (%d Blatt gescannt), nichts abgelegt." % stapel.blatt)

    # setting the scanner up (#571)

    def zeige(self):
        """the status as it stands, with the setup's news"""
        self.schreiben()

    def suchen(self):
        """SANE's own search, and the LAN's neighbours asked directly on the two scanner ports (#589)"""
        self.suche = {"zustand": "läuft", "at": jetzt(), "funde": []}
        self.zeige()
        lan = nachbarn()
        wecken(lan, self.cfg.weck_s)
        lan = list(dict.fromkeys(lan + nachbarn()))
        direkt = direkt_suchen(lan, self.cfg.suche_s, self.cfg.tcp_s)
        try:
            r = run([self.cfg.scanimage, "-L"], timeout=90)
        except (OSError, subprocess.SubprocessError) as e:
            self.suche = {"zustand": "fehler", "at": jetzt(), "funde": [], "gefragt": len(lan),
                          "detail": "Die Suche lief nicht durch – bitte noch einmal versuchen.", "einzelheiten": str(e)}
            return self.zeige()
        funde = [{"geraet": m.group(1), "name": m.group(2).strip()}
                 for m in re.finditer(r"device [`'‘](.+?)['’] is an? (.+)", r.stdout)]
        # a USB device's name carries its bus and device number, which change when it is switched on
        # again: the backend alone opens its first device, and stays right while it is the only one (#801)
        usb = [(f, re.fullmatch(r"([a-z0-9_]+):libusb:\d+:\d+", f["geraet"])) for f in funde]
        for f, m in usb:
            if m and sum(1 for _, n in usb if n and n.group(1) == m.group(1)) == 1:
                f["geraet"] = m.group(1)
        for f in direkt:
            ip = adresse(f["geraet"])[0]
            if f["geraet"] in [g["geraet"] for g in funde]:
                continue
            if f["geraet"].startswith("escl:") and any(g["geraet"].startswith("airscan:") and re.search(r"\bip=%s\b" % re.escape(ip), g["name"]) for g in funde):
                continue   # sane-airscan knows it: its device, not a second find
            funde.append(f)
        self.suche = {"zustand": "fertig", "at": jetzt(), "funde": funde, "gefragt": len(lan),
                      "detail": "%d Scanner gefunden" % len(funde) if funde else "kein Scanner gefunden: das Gerät an, im selben Netz oder am USB der Box? Sonst die Adresse von Hand, epson2:net:<ip>"}
        self.zeige()

    def erreicht(self, probe=False):
        """the device's port first: one that is off is asked about, not shown SANE's words (#589)"""
        ziel = adresse(self.cfg.scanner)
        warum = ziel and tcp(ziel[0], ziel[1], self.cfg.tcp_s)
        if not warum:
            return True
        self.pruefung = {"geraet": self.cfg.scanner, "ok": False, "at": jetzt(), "detail": aus_text(ziel[0]),
                         "einzelheiten": "TCP %s:%d: %s" % (ziel[0], ziel[1], warum), **({"probe": True} if probe else {})}
        self.zeige()
        return False

    def pruefen(self):
        """the device opened without paper: its options read, nothing scanned"""
        geraet = self.cfg.scanner
        if not geraet:
            self.pruefung = {"geraet": "", "ok": False, "at": jetzt(), "detail": "kein Scanner eingerichtet (SCANNER ist leer)"}
        elif not self.erreicht():
            return
        else:
            try:
                r = run([self.cfg.scanimage, "-d", geraet, "-A"], timeout=60)
                ok = r.returncode == 0
                self.pruefung = {"geraet": geraet, "ok": ok, "at": jetzt(), "detail": "Scanner antwortet" if ok else zu_text(geraet)}
                if not ok:
                    self.pruefung["einzelheiten"] = scanner_grund(r.stderr or r.stdout or "")
            except (OSError, subprocess.SubprocessError) as e:
                self.pruefung = {"geraet": geraet, "ok": False, "at": jetzt(), "detail": zu_text(geraet), "einzelheiten": str(e)}
        self.zeige()

    def probe(self):
        """one sheet from the feeder, read and judged, never filed"""
        if not self.cfg.scanner:
            return self.pruefen()
        if not self.erreicht(probe=True):
            return
        ordner = os.path.join(self.cfg.data, "probe")
        shutil.rmtree(ordner, ignore_errors=True)
        os.makedirs(ordner)
        cmd = ([self.cfg.scanimage, "-d", self.cfg.scanner] + einzug(self.cfg.scanner, False, self.cfg.area)
               + ["--resolution", str(self.cfg.dpi), "--mode", self.cfg.mode, "--format=pnm",
                  "--batch=" + os.path.join(ordner, "bild-%04d.pnm"), "--batch-start=1", "--batch-count=1"])
        roh = ""
        try:
            r = run(cmd, timeout=180)
            bilder = sorted(glob.glob(os.path.join(ordner, "bild-*.pnm")))
            if not bilder:
                detail, ok, roh = "Probeseite: keine Seite. Ein Blatt in den Einzug legen.", False, scanner_grund(r.stderr or "")
            else:
                s = pruefe_seite(bilder[0], 1)
                ok = s.trenner or s.woerter >= LEER_WOERTER
                detail = "Probeseite: Trennblatt erkannt (%s)" % TRENNER if s.trenner else "Probeseite: %d Wörter gelesen%s, Helligkeit %d %%%s" % (
                    s.woerter, ", um %d° gedreht" % s.drehung if s.drehung else "", round(s.hell * 100), "" if ok else ": leer oder unlesbar, richtig herum eingelegt?")
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            detail, ok, roh = "Probeseite fehlgeschlagen: der Scanner hat das Blatt nicht geliefert.", False, str(e)
        shutil.rmtree(ordner, ignore_errors=True)
        self.pruefung = {"geraet": self.cfg.scanner, "ok": ok, "at": jetzt(), "detail": detail, "probe": True}
        if roh:
            self.pruefung["einzelheiten"] = roh
        self.zeige()

    # one way through

    def seiten(self, stapel):
        """the stack's pages, checked: from the archived original or the raw scans; and whether the
        scanner's run was turned round"""
        ordner = self.ordner(stapel)
        original = next(iter(glob.glob(os.path.join(ordner, "original.*"))), "")
        seiten_dir = os.path.join(ordner, "seiten")
        shutil.rmtree(seiten_dir, ignore_errors=True)
        os.makedirs(seiten_dir)
        bilder, texte, quellen = [], [], []
        if original.lower().endswith(".pdf"):
            r = run(["pdftoppm", "-r", str(self.cfg.dpi)] + (["-gray"] if self.cfg.mode == "Gray" else []) + [original, os.path.join(seiten_dir, "s")], timeout=900)
            if r.returncode:
                raise RuntimeError("das PDF lässt sich nicht lesen: " + (r.stderr or "").strip()[-200:])
            bilder = sorted(glob.glob(os.path.join(seiten_dir, "s-*.p[gp]m")), key=lambda p: int(re.search(r"-(\d+)\.p[gp]m$", p).group(1)))
            for i in range(1, len(bilder) + 1):
                t = run(["pdftotext", "-f", str(i), "-l", str(i), "-layout", original, "-"], timeout=120)
                texte.append(t.stdout if t.returncode == 0 else None)
            quellen = list(range(1, len(bilder) + 1))
        elif original:
            from PIL import Image, ImageSequence
            for i, frame in enumerate(ImageSequence.Iterator(Image.open(original)), 1):
                p = os.path.join(seiten_dir, "s-%d.%s" % (i, "pgm" if self.cfg.mode == "Gray" else "ppm"))
                frame.convert("L" if self.cfg.mode == "Gray" else "RGB").save(p)
                bilder.append(p)
            texte, quellen = [None] * len(bilder), [0] * len(bilder)
        else:
            roh = vorn_zuerst(self.cfg, stapel.bilder)
            for i, src in enumerate(roh, 1):
                p = os.path.join(seiten_dir, "s-%d%s" % (i, os.path.splitext(src)[1]))
                shutil.copyfile(src, p)
                bilder.append(p)
            texte, quellen = [None] * len(bilder), [0] * len(bilder)
        out = []
        for i, p in enumerate(bilder):
            self.zustand("trennt", "liest Seite %d von %d" % (i + 1, len(bilder)), stapel, seite=i + 1, seiten=len(bilder))
            mess = {} if original else seite_vergleichen(self.cfg, stapel.bilder, stapel.bilder.index(roh[i]), p)
            out.append(pruefe_seite(p, i + 1, texte[i], quellen[i], **mess))
        for p in glob.glob(os.path.join(seiten_dir, "*.lesen.*")):
            os.unlink(p)
        gewendet = not original and self.cfg.duplex and verkehrt(out)
        if gewendet:
            # face up for this feeder: the last sheet came first, each front a blank back, so the whole
            # run backwards reads front to back (#808)
            out = out[::-1]
            for i, s in enumerate(out, 1):
                s.nr = i
        return out, original, gewendet

    def verarbeiten(self, stapel, frage=None):
        with self.lock:
            self.in_arbeit = stapel
            stapel.phase = "trennt"   # cut off now, and nothing filed: a restart queues it again (dokumente#14)
            self.speichern(stapel)
        try:
            self._verarbeiten(stapel, frage or modell(self.cfg, lambda g: self.zustand("trennt", "wartet auf das Modell: " + g, stapel)))
        except Exception as e:
            log(spur())
            stapel.nachholen = {}   # broken otherwise: a redo would end the same way
            schon = ("Schon in Paperless: %s." % ", ".join(stapel.abgelegt)) if stapel.abgelegt else "In Paperless liegt nichts davon."
            text = "Scan fehlgeschlagen: %s. %s Neu versuchen: „laib scan redo --stapel %s“."
            self.ende(stapel, "fehler", text % (str(e).rstrip("."), schon, stapel.zeit), stapel.abgelegt,
                      status=text % (type(e).__name__, "Schon in Paperless: %s." % anzahl(len(stapel.abgelegt), "Dokument", "Dokumente") if stapel.abgelegt else schon, stapel.zeit))
        finally:
            with self.lock:
                self.in_arbeit = None
                if gleich(self.lage_arbeit, stapel):
                    self.lage_arbeit = None
                    self.schreiben()

    def _verarbeiten(self, stapel, frage):
        seiten, original, gewendet = self.seiten(stapel)
        # the turn (#808) came first: the separators cut the stack in reading order (#814)
        trenner = [s for s in seiten if s.trenner]
        inhalt = [s for s in seiten if not s.leer and not s.trenner]
        if not inhalt:
            self.ende(stapel, "abgebrochen", "Scan abgebrochen: alle %d Seiten sind leer%s, nichts abgelegt." % (len(seiten), " oder Trennblätter" if trenner else ""))
            return
        self.zustand("trennt", "trennt %d Seiten" % len(inhalt), stapel)
        hinweis, roh = "", []
        if stapel.wie == "eins" and stapel.titel:   # one document with its title: nothing to ask the model
            docs, leer_modell = [Dokument(seiten=inhalt, titel=stapel.titel)], []
        elif trenner or stapel.wie == "eins":
            docs, ohne, grund = benennen([inhalt] if stapel.wie == "eins" else stuecke(seiten), frage, roh)
            leer_modell = []
            if ohne:
                hinweis = "Das Modell konnte %d von %d Dokumenten nicht benennen (%s): sie heißen „Dokument“." % (ohne, len(docs), grund)
        else:
            try:
                docs, leer_modell = trennen(inhalt, frage, roh)
            except Exception as e:
                n, grund = stapel.nachholen or {"seit": self.now(), "versuche": 0}, str(e)[:160] or type(e).__name__
                if modell_fehlt(e) and n["versuche"] < NACHHOLEN and self.now() - n["seit"] < EIN_TAG:
                    # the model failed, not the stack (#831): nothing filed, the split redone once it answers
                    stapel.nachholen = {**n, "grund": grund, "naechster": self.now() + WARTEN[n["versuche"]]}
                    self.protokoll(stapel, "das Modell antwortet nicht (%s): das Trennen wird nachgeholt, Versuch %d von %d"
                                   % (grund, n["versuche"] + 1, NACHHOLEN))
                    kopf = ("%d Blatt, " % ((len(seiten) + 1) // 2 if self.cfg.duplex else len(seiten))) if stapel.quelle == "scanner" else ""
                    self.ende(stapel, "nachholen", "Scan wartet: Das Trennen wird nachgeholt, sobald das Hausmodell wieder antwortet.\n"
                              "%s%d Seiten gelesen; bis dahin liegt nichts davon in Paperless." % (kopf, len(seiten)),
                              melden=not n["versuche"], seiten=len(seiten), einzelheiten=grund)
                    return
                if not modell_fehlt(e):
                    hinweis = "Das Modell konnte nicht trennen (%s): alles liegt als ein Dokument „Stapel unsortiert“ in Paperless." % grund
                elif n["versuche"] >= NACHHOLEN:
                    hinweis = ("Das Hausmodell konnte auch nach %d Versuchen nicht trennen (%s): alles liegt als ein Dokument „Stapel unsortiert“ "
                               "in Paperless. Neu trennen: „laib scan redo --stapel %s“." % (n["versuche"], grund, stapel.zeit))
                else:
                    hinweis = ("Das Hausmodell hat einen Tag lang nicht geantwortet (%s): alles liegt als ein Dokument „Stapel unsortiert“ "
                               "in Paperless. Neu trennen: „laib scan redo --stapel %s“." % (grund, stapel.zeit))
                for s in inhalt:
                    s.leer, s.warum = False, ""
                docs, leer_modell = [Dokument(seiten=inhalt, titel="Stapel unsortiert")], []
        for d in docs:
            if d.titel not in ("Stapel unsortiert", stapel.titel) or not d.titel:
                sprechend(d)
        for alt in glob.glob(os.path.join(self.ordner(stapel), "modell-*.json")):
            os.unlink(alt)   # a redo's answers, not the last run's
        for r in roh:   # the model's answers as they came, beside the plan: a wrong split can be read (#808)
            with open(os.path.join(self.ordner(stapel), "modell-%d%s.json" % (r["fenster"], "" if r["versuch"] == 1 else "-%d" % r["versuch"])), "w") as f:
                json.dump(r, f, ensure_ascii=False, indent=1)
        with open(os.path.join(self.ordner(stapel), "plan.json"), "w") as f:
            json.dump({"seiten": [{k: v for k, v in s.__dict__.items() if k != "text"} for s in seiten],
                       "dokumente": [{"seiten": [s.nr for s in d.seiten], "art": d.art, "absender": d.absender, "datum": d.datum,
                                      "titel": d.titel, "name": dateiname(d), **({"pruefen": d.pruefen} if d.pruefen else {})} for d in docs],
                       "hinweis": hinweis,
                       "umgedreht": gewendet, "trennblaetter": [s.nr for s in trenner]}, f, ensure_ascii=False, indent=1)
        self.zustand("legt-ab", "legt %d Dokumente ab" % len(docs), stapel)
        vergeben = set()
        ordner = os.path.join(self.cfg.consume, self.cfg.tag)
        if stapel.fuer:   # „nur für mich“: kept in the archive until Paperless has them as the person's
            ordner = os.path.join(self.ordner(stapel), "privat")
            shutil.rmtree(ordner, ignore_errors=True)
            os.makedirs(ordner)
        for i, d in enumerate(docs, 1):
            pdf = os.path.join(self.ordner(stapel), "dokument-%d.pdf" % i)
            pdf_aus_seiten(self.cfg, original, d.seiten, pdf)
            api = self.cfg.paperless_url and self.cfg.paperless_token
            # a title the person gave is set in Paperless once the file is there: a title that is the file's
            # name counts as machine-made, and ordnen would write a date in front of it
            eigen = {"titel": stapel.titel} if stapel.titel and api else {}
            name = frei(ordner, "Stapel " + stapel.zeit if eigen else stapel.titel or dateiname(d), vergeben)
            if stapel.fuer:
                os.rename(pdf, os.path.join(ordner, name))
                stapel.privat.append({"name": name, **eigen, **pruefsummen(os.path.join(ordner, name))})
            else:
                if api:   # found again by its checksum, to carry its stack (dokumente#15)
                    stapel.ablage.append({"name": name, **eigen, "seit": self.now(), **pruefsummen(pdf)})
                ablegen(self.cfg, pdf, name)
                os.unlink(pdf)
            stapel.abgelegt.append(name)
            if d.unklar:
                stapel.unklar.append(name)
            if d.pruefen:
                stapel.pruefen[name] = d.pruefen
            self.speichern(stapel)
            self.protokoll(stapel, "abgelegt: %s (Seiten %s)" % (name, ",".join(str(s.nr) for s in d.seiten)))
        if stapel.fuer:
            self.privat_weiter(stapel)   # every upload now; Paperless files them, the loop gives them to the person
        leer = len(seiten) - len(inhalt) - len(trenner) + len(leer_modell)
        dazu = []
        if trenner:
            dazu.append("1 Trennblatt erkannt." if len(trenner) == 1 else "%d Trennblätter erkannt." % len(trenner))
        if gewendet:
            dazu.append(lage(self.cfg.scanner))
        fraglich = [str(s.nr) for s in inhalt if s.fraglich and not s.leer]
        if fraglich:
            dazu.append("Seite %s zeigt fast nur, was von der Vorderseite durchscheint; weil noch etwas darauf steht, ist sie dabei." % fraglich[0] if len(fraglich) == 1 else
                        "Die Seiten %s zeigen fast nur, was von der Vorderseite durchscheint; weil noch etwas darauf steht, sind sie dabei." % ", ".join(fraglich[:8]))
        if hinweis:
            dazu.append(hinweis)
        elif stapel.nachholen:
            dazu.append("Das Trennen ist nachgeholt.")
        stapel.nachholen = {}
        seiten_text = anzahl(len(seiten), "Seite", "Seiten") + (", %d leer entfernt" % leer if leer else "")
        draussen = [e for e in stapel.privat if not e.get("hochgeladen")]
        stapel.spaet = bool(draussen)
        stapel.bescheid = {"seit": self.now(), "seiten": seiten_text, "dazu": dazu}
        text = self.bescheid_text(stapel)
        if draussen:
            text = text.replace("Scan fertig:", "Scan gelesen:", 1) + (
                "\nPaperless antwortet gerade nicht, %d davon sind noch nicht dort. Sie liegen sicher im Archiv und niemand sonst sieht sie; "
                "ich lege sie ab, sobald Paperless wieder antwortet, und sage dir dann Bescheid." % len(draussen))
        if draussen or not self.cfg.paperless_url or not self.cfg.paperless_token:
            stapel.bescheid = {}
        else:   # said once the person can open the documents, with the way to them
            self.bescheide[stapel.zeit] = stapel
        self.ende(stapel, "wartet" if stapel.spaet else "fertig", text, stapel.abgelegt, melden=not stapel.bescheid, seiten=len(seiten), leer=leer)

    # „Scan fertig“, with the way to each document

    def bescheid_text(self, stapel, lagen=None):
        """the closing message: what was filed, each with its link where the person can open it, what they do not see and
        why, what the box could not decide, and how to answer. lagen: per document (its title now, its link or "",
        da | wartet | fremd | weg); without it, the documents as they were filed. bote-notify cuts at 1000 characters:
        the line how to answer must not be what goes"""
        b, n = stapel.bescheid, len(stapel.abgelegt)
        lagen = lagen or [(self.titel(stapel, x), "", "da") for x in stapel.abgelegt]
        nr = lambda i: "Nr. %d" % i if n > 1 else "Das Dokument"
        zeilen = ["Scan fertig: %s%s in Paperless (%s)." % (anzahl(n, "Dokument", "Dokumente"), " nur für dich" if stapel.fuer else "", b["seiten"])]
        for i, (titel, link, _) in enumerate(lagen[:LISTE], 1):
            zeilen.append(("%d. " % i if n > 1 else "- ") + kurz(titel) + ("\n" + link if link and n <= MIT_LINK else ""))
        if n > LISTE:
            zeilen.append("… und %d weitere" % (n - LISTE))
        if n > MIT_LINK and any(l for _, l, _ in lagen) and self.stapel_feld:
            zeilen.append("Alle öffnen: " + self.stapel_link(stapel))
        for wie, satz in (("wartet", "%s in Paperless noch nicht zu sehen, das Einsortieren dauert noch. Frag mich in ein paar Minuten nach dem letzten Scan."),
                          ("fremd", "%s einer anderen Person, in Paperless siehst du das nicht."),
                          ("weg", "%s nicht mehr in Paperless: gelöscht oder doppelt gescannt.")):
            welche = [i for i, (_, _, w) in enumerate(lagen, 1) if w == wie]
            if welche:
                verb = {"wartet": (" ist", " sind"), "fremd": (" gehört", " gehören"), "weg": (" ist", " sind")}[wie][len(welche) > 1]
                zeilen.append(satz % ((nr(welche[0]) if len(welche) == 1 else "Nr. " + ", ".join(map(str, welche))) + verb))
        if stapel.fuer:
            zeilen.append("Andere in der Familie sehen das nicht; wer in Paperless Administrator ist, sieht alle Dokumente.")
        zweifel_ = ["%s: %s" % (nr(stapel.abgelegt.index(x) + 1), g) for x, g in stapel.pruefen.items() if x in stapel.abgelegt]
        if zweifel_:   # dokumente#12: which ones to look at, rather than the person finding out in Paperless
            zeilen.append("Bitte ansehen, ob richtig getrennt:\n" + "\n".join(zweifel_[:2] + (["… und %d weitere" % (len(zweifel_) - 2)] if len(zweifel_) > 2 else [])))
        zeilen += b["dazu"]
        if stapel.vorher or stapel.ersetzt:
            zeilen.append("Die Dokumente vom Trennen davor " + ("liegen im Papierkorb von Paperless." if stapel.ersetzt == "weg" else "sind noch in Paperless."))
        if self.cfg.paperless_url and self.cfg.paperless_token:
            unklar = [i for i, x in enumerate(stapel.abgelegt, 1) if x in stapel.unklar]
            if unklar and n > 1:
                zeilen.append("Bei Nr. %d erkenne ich nicht, was es ist. Antworte: Dokument %d, Titel …" % (unklar[0], unklar[0]))
            zeilen.append("Gehört alles zusammen? Antworte: ein Dokument, Titel …" if n > 1 else
                          ("Ich erkenne nicht, was es ist." if unklar else "Anderer Titel?") + " Antworte: ein Dokument, Titel …")
        return "\n".join(zeilen)

    def stapel_link(self, stapel):
        """Paperless' own list of the stack's documents, whatever date they carry"""
        frage = json.dumps(["AND", [[self.stapel_feld, "exact", stapel.zeit]]], separators=(",", ":"))
        return "%s/documents?custom_field_query=%s" % (self.cfg.paperless_public_url, urllib.parse.quote(frage, safe="")) if self.cfg.paperless_public_url else ""

    def lagen(self, pl, stapel):
        """each document as its person finds it now: (title, link or "", da | wartet | fremd | weg). The link only when
        they can open it: the household's, theirs, or shown to them; a new one is Dokumente's until it is sorted"""
        wem, ich = pl.benutzer(stapel.person), pl.benutzer(self.cfg.paperless_user)
        eintrag, out = {e["name"]: e for e in stapel.privat + stapel.ablage}, []
        for name in stapel.abgelegt:
            d = pl.dokument(eintrag[name]["id"]) if eintrag.get(name, {}).get("id") else None
            if d:
                wie = "da" if sichtbar(d, wem) else "wartet" if d.get("owner") in (ich, None) else "fremd"
            else:
                wie = "weg" if eintrag.get(name, {}).get("id") else "wartet"
            out.append(((d or {}).get("title") or self.titel(stapel, name), self.link(d["id"]) if wie == "da" else "", wie))
        return out

    def bescheid_weiter(self, stapel):
        """„Scan fertig“ goes out once the person can open what was filed, or BESCHEID_SPAETESTENS after, saying what they
        do not see yet: a link that opens nothing sent the owner looking for his documents"""
        b, pl = stapel.bescheid, Paperless(self.cfg)
        spaet = self.now() - b["seit"] >= BESCHEID_SPAETESTENS
        lagen = [(self.titel(stapel, x), "", "wartet") for x in stapel.abgelegt]
        try:
            if not (offen(stapel) or offen(stapel, "ablage")):
                lagen = self.lagen(pl, stapel)
        except PaperlessWeg as e:
            log("Scan fertig, Stapel %s: %s" % (stapel.zeit, e))
        if any(w == "wartet" for _, _, w in lagen) and not spaet:
            return
        text = self.bescheid_text(stapel, lagen)
        stapel.bescheid, stapel.meldung = {}, text
        self.bescheide.pop(stapel.zeit, None)
        self.speichern(stapel)
        melde(self.cfg, stapel.person, text)

    # a stack „nur für mich“

    def privat_moeglich(self, fuer, person):
        """why a stack for `fuer` cannot start now, German for the person; "" when it can. Checked
        before a sheet is scanned: a stack meant for one person is never filed for the household."""
        if fuer != "person":
            return "Diesen Stapel verstehe ich nicht (für „%s“): nur „haushalt“ oder „person“. Nichts gescannt." % str(fuer)[:40]
        if not person:
            return "„Nur für mich“ braucht die Person, die den Stapel startet. Nichts gescannt."
        if not self.cfg.paperless_url or not self.cfg.paperless_token:
            return "„Nur für mich“ geht hier noch nicht: Dokumente hat keinen Zugang zu Paperless. Nichts gescannt; „für den Haushalt“ geht."
        pl = Paperless(self.cfg)
        try:
            if "add_document" not in ((pl.anfrage("GET", "/api/ui_settings/") or {}).get("permissions") or []):
                log("nur für %s: der Benutzer %s darf in Paperless nicht hochladen (add_document fehlt)" % (person, self.cfg.paperless_user))
                return "„Nur für mich“ geht hier noch nicht: Dokumente darf in Paperless noch nichts hochladen. Nichts gescannt; „für den Haushalt“ geht."
            if pl.benutzer(person) is None:
                wo = " unter " + self.cfg.paperless_public_url if self.cfg.paperless_public_url else ""
                return ("„Nur für mich“ geht noch nicht: Du hast in Paperless noch kein Konto. Melde dich einmal%s bei Paperless an, "
                        "dann starte den Stapel noch einmal. Nichts gescannt." % wo)
            if pl.benutzer(self.cfg.paperless_user) is None:
                log("nur für %s: Paperless nennt den Benutzer %s nicht" % (person, self.cfg.paperless_user))
                return "„Nur für mich“ geht gerade nicht: Dokumente findet sich in Paperless nicht. Nichts gescannt; „für den Haushalt“ geht."
        except PaperlessWeg as e:
            log("nur für %s: %s" % (person, e))
            return "„Nur für mich“ geht gerade nicht: Paperless antwortet nicht. Nichts gescannt; versuche es in ein paar Minuten noch einmal."
        return ""

    def uebergeben(self):
        """under the lock: the worker's closing of a stack adds to these and writes its stapel.json"""
        self.uebergeben_at = self.now()
        with self.lock:
            for zeit in sorted(self.uebergabe):
                if zeit in self.uebergabe:
                    self.privat_weiter(self.uebergabe[zeit])
            for zeit in sorted(self.markieren):
                if zeit in self.markieren:
                    self.haushalt_weiter(self.markieren[zeit])
            for zeit in sorted(self.ersetzen):
                self.ersetzen_weiter(self.ersetzen[zeit])
            for zeit in sorted(self.bescheide):
                self.bescheid_weiter(self.bescheide[zeit])
            for zeit in sorted(self.umlegen):
                self.umlegen_weiter(self.umlegen[zeit])

    def feld(self, pl):
        """„Stapel“'s id, asked until Paperless has it (laib's template makes it); 0: not there"""
        if not self.stapel_feld and self.now() - self.feld_gefragt >= 3600:
            self.stapel_feld, self.feld_gefragt = pl.feld("Stapel") or 0, self.now()
            if not self.stapel_feld:
                log("Paperless hat kein Feld „Stapel“: die Dokumente tragen ihren Stapel nicht (laib apply paperless macht es)")
        return self.stapel_feld

    def markiere(self, pl, stapel, e, doc):
        """the document carries its stack in Paperless; its id goes into the stack and the status"""
        e["id"] = doc
        if e.get("titel") and not stapel.fuer:   # the consume folder names it after its file; an upload brings its title
            pl.anfrage("PATCH", "/api/documents/%d/" % doc, {"title": e["titel"]})
        if self.feld(pl) and not pl.stapel_setzen(doc, self.stapel_feld, stapel.zeit):
            self.protokoll(stapel, "%s (%d) trägt schon einen anderen Stapel, bleibt so" % (e["name"], doc))

    def haushalt_weiter(self, stapel):
        """its documents in the consume folder: once Paperless filed one, found by checksum, it gets
        the field „Stapel“ and its id is kept (dokumente#15). One Paperless did not take within the
        hour (a file it had already) is said so in the status."""
        pl = Paperless(self.cfg)
        for e in offen(stapel, "ablage"):
            try:
                docs = pl.mit_pruefsumme(e)
                if docs:
                    self.markiere(pl, stapel, e, docs[0][0])
                    e.update(fertig=True, wie="abgelegt")
                elif self.now() - e["seit"] > NICHT_ANGENOMMEN:
                    e.update(fertig=True, wie="nicht angenommen")
                    self.protokoll(stapel, "nicht angenommen: %s" % e["name"])
            except PaperlessWeg as ex:
                log("Stapel %s, Dokument %d: %s" % (stapel.zeit, platz(stapel, e["name"]), ex))
                break
            finally:
                self.speichern(stapel)
        if not offen(stapel, "ablage"):
            self.markieren.pop(stapel.zeit, None)
            self.ids_zeigen(stapel)
            self.zeige()

    def privat_weiter(self, stapel):
        """its documents „nur für mich“ one step on: uploaded (Dokumente's then, no one else in the
        family sees them), found by checksum once Paperless filed them, given to the person. Paperless
        away is waited out: nothing goes to the household instead."""
        pl, ordner, ich, wem, tag = Paperless(self.cfg), os.path.join(self.ordner(stapel), "privat"), None, None, None
        for e in offen(stapel):
            try:
                if not e.get("hochgeladen"):
                    if tag is None:
                        tag = pl.tag(self.cfg.tag)
                    pl.hochladen(os.path.join(ordner, e["name"]), e["name"], tag, e.get("titel") or "")
                    e.update(hochgeladen=self.now(), grund="")
                    self.protokoll(stapel, "hochgeladen, nur für %s: %s" % (stapel.person, e["name"]))
                    continue   # Paperless reads it first
                if ich is None:
                    ich, wem = pl.benutzer(self.cfg.paperless_user), pl.benutzer(stapel.person)
                if not e.get("sha256") and os.path.isfile(os.path.join(ordner, e["name"])):   # uploaded before Dokumente kept the SHA-256
                    e.update(pruefsummen(os.path.join(ordner, e["name"])))
                docs = pl.mit_pruefsumme(e)
                eigen = [d for d, o in docs if o is not None and o == ich]
                ihre = [d for d, o in docs if wem is not None and o == wem]   # given by hand meanwhile: nothing left to do
                if eigen and wem is not None:
                    self.markiere(pl, stapel, e, eigen[0])   # while it is still Dokumente's
                    for d in eigen:
                        pl.geben(d, wem, ich)
                    e.update(fertig=True, wie="übergeben", grund="")
                elif ihre:
                    self.markiere(pl, stapel, e, ihre[0])
                    e.update(fertig=True, wie="übergeben", grund="")
                elif docs and not eigen:   # the same file was in Paperless before, not as this upload
                    self.markiere(pl, stapel, e, docs[0][0])
                    e.update(fertig=True, wie="schon da", grund="")
                elif not docs and self.now() - e["hochgeladen"] > NICHT_ANGENOMMEN:
                    e.update(fertig=True, wie="nicht angenommen", grund="")
                elif eigen:
                    e["grund"] = "Paperless kennt %s nicht (mehr)" % stapel.person
                    continue
                else:
                    continue
                self.protokoll(stapel, "%s, nur für %s: %s" % (e["wie"], stapel.person, e["name"]))
            except PaperlessWeg as ex:
                e["grund"] = str(ex)[:160]
                log("Stapel %s, Dokument %d: %s" % (stapel.zeit, platz(stapel, e["name"]), ex))
                break
            finally:
                self.speichern(stapel)
        if stapel.zeit in self.uebergabe and not offen(stapel):
            del self.uebergabe[stapel.zeit]
            self.privat_fertig(stapel)
            self.ids_zeigen(stapel)
            self.zeige()

    def privat_fertig(self, stapel):
        """the one message after the closing one: when Paperless was away then, or a document did not become theirs"""
        anders = [e for e in stapel.privat if e.get("wie") != "übergeben"]
        if not stapel.spaet and not anders:
            return
        zeilen = []
        for e in stapel.privat:
            wie = {"übergeben": "gehört jetzt dir", "schon da": "lag schon in Paperless und bleibt, wie es war (vielleicht für alle sichtbar)",
                   "nicht angenommen": "hat Paperless nicht angenommen, meist weil es die Datei schon hat; sie liegt noch im Archiv"}[e["wie"]]
            zeilen.append("- %s: %s" % (e.get("titel") or e["name"][:-4], wie))
        melde(self.cfg, stapel.person, "Stapel %s, nur für dich, ist jetzt in Paperless:\n%s" % (stapel.zeit, "\n".join(zeilen)))

    # a stack put right afterwards: its person answers „Scan fertig“ (one document, the split again, another title)

    def wunsch(self, a):
        """a person's wish for a stack they started, from Homes (dienst.py's POST /stapel): {"ok", "text", …}. The
        text is the German answer: what is done, what is only under way, or why not. Homes says who the person is,
        never a text; another person's stack does not exist for them. Nothing here deletes for good."""
        person, akt, titel = str(a.get("person") or ""), a.get("aktion"), sauber(str(a.get("titel") or ""), 120)
        if not PERSON.match(person):
            return nein("Ich weiß nicht, wer das möchte. Es ist nichts geändert.")
        if akt == "start":
            return self.bestellen(a, person, titel)
        if not self.cfg.paperless_url or not self.cfg.paperless_token:
            return nein("Das geht hier noch nicht: Scannen hat keinen Zugang zu Paperless. Es ist nichts geändert.")
        with self.lock:
            pl = Paperless(self.cfg)
            if akt == "liste":
                return self.liste(pl, person)
            stapel, grund = self.letzter(person, str(a.get("zitat") or ""))
            if not stapel:
                return nein(grund)
            try:
                if akt == "letzter":
                    return self.zeig_letzten(pl, stapel)
                if stapel.zeit in self.umlegen:
                    return nein("Daran arbeite ich gerade noch; du bekommst eine Nachricht, sobald es fertig ist. Danach geht die nächste Änderung.")
                if akt == "zusammen" and len(stapel.abgelegt) > 1:
                    return self.umlegen_beginnen(pl, stapel, "eins", titel)
                if akt == "trennen":
                    return self.umlegen_beginnen(pl, stapel, "getrennt", "")
                if akt in ("zusammen", "titel"):
                    return self.umbenennen(pl, stapel, titel, a.get("nummer"))
            except PaperlessWeg as e:
                log("Wunsch %s, Stapel %s: %s" % (akt, stapel.zeit, e))
                return nein("Paperless antwortet gerade nicht. Es ist nichts geändert; versuch es in ein paar Minuten noch einmal.")
        return nein("Das kann ich mit einem Scan nicht. Ich kann ihn zu einem Dokument machen, wieder trennen oder umbenennen.")

    def bestellen(self, a, person, titel):
        """a stack to start, as `laib scan start` orders it (a file in auftrag/), with how it is to be split"""
        ziel = os.path.join(self.cfg.data, "auftrag", "%d.json" % time.time_ns())
        with open(ziel + ".tmp", "w") as f:
            json.dump({"aktion": "start", "person": person, "fuer": "person" if a.get("fuer") == "person" else "haushalt",
                       "wie": "eins" if a.get("wie") == "eins" else "", "titel": titel, "von": "homes"}, f)
        os.rename(ziel + ".tmp", ziel)
        return {"ok": True, "text": "Der Scanner startet."}

    def eigene(self, person):
        """the stapel.json of every kept stack this person started, the newest first"""
        out = []
        for pfad in sorted(glob.glob(os.path.join(self.cfg.data, "*", "stapel.json")), reverse=True):
            try:
                with open(pfad) as f:
                    raw = json.load(f)
            except (OSError, ValueError):
                continue
            if raw.get("person") == person and ZEIT.match(raw.get("zeit") or ""):
                out.append(raw)
        return out

    def holen(self, raw):
        """the stack of a stapel.json, the one object the service works on: two would overwrite each other's file"""
        for wo in (self.umlegen, self.bescheide, self.uebergabe, self.markieren):
            if raw["zeit"] in wo:
                return wo[raw["zeit"]]
        return Stapel(**{k: v for k, v in raw.items() if k in Stapel.__dataclass_fields__})

    def liste(self, pl, person):
        """the person's last stacks as they find them in Paperless, for Homes' page; Paperless away: nothing"""
        out = {}
        try:
            for raw in [r for r in self.eigene(person) if r.get("abgelegt") and not r.get("phase")][:5]:
                out[raw["zeit"]] = [{"titel": t, "link": l, "wie": w} for t, l, w in self.lagen(pl, self.holen(raw))]
        except PaperlessWeg as e:
            log("Liste: %s" % e)
            return nein("Paperless antwortet gerade nicht.")
        return {"ok": True, "text": "", "stapel": out}

    def letzter(self, person, zitat=""):
        """(the person's newest stack that filed something, ""), or (None, why not). With a quoted „Scan fertig“ the
        stack it was about; one that is gone is said, never another stack changed instead"""
        eigene = self.eigene(person)
        fertig = [r for r in eigene if r.get("abgelegt") and not r.get("phase")]
        z = eine_zeile(zitat).rstrip("… ")
        if re.match(r"(Scan (fertig|gelesen)|Jetzt ein Dokument|Wieder \d+ Dokumente)\b", z):
            fertig = [r for r in fertig if eine_zeile(r.get("meldung")).startswith(z[:300])]
            if not fertig:
                return None, "Zu dieser Nachricht habe ich den Scan nicht mehr (ich hebe ihn %d Tage auf). Es ist nichts geändert." % self.cfg.keep_days
        if fertig:
            return self.holen(fertig[0]), ""
        if any(r.get("phase") or r.get("nachholen") for r in eigene):
            return None, "Dein Scan ist noch nicht fertig. Schreib mir das noch einmal, sobald „Scan fertig“ kommt."
        return None, "Von dir habe ich keinen Scan aus den letzten %d Tagen. Es ist nichts geändert." % self.cfg.keep_days

    def jetzige(self, pl, stapel):
        """[(its entry, the document as Paperless has it now)] of the stack's documents that are still there and carry
        this stack: a file Paperless had before, by another stack, is not this stack's to change"""
        feld, out = self.feld(pl), []
        for e in stapel.privat + stapel.ablage:
            d = pl.dokument(e["id"]) if e.get("id") else None
            traegt = next((c.get("value") for c in (d or {}).get("custom_fields") or [] if c["field"] == feld), None)
            if d and (traegt == stapel.zeit if feld else e.get("wie") != "schon da"):
                out.append((e, d))
        return out

    def link(self, doc):
        return "%s/documents/%d/details" % (self.cfg.paperless_public_url, doc) if self.cfg.paperless_public_url else ""

    def zeig_letzten(self, pl, stapel):
        """when, how many pages, which documents, as Paperless names them now, each with its link where the person can
        open it; it changes nothing"""
        plan = self.plan(stapel)
        seiten = sum(len(d["seiten"]) for d in plan["dokumente"]) if plan else 0
        nicht = {"wartet": " (in Paperless noch nicht zu sehen, das Einsortieren dauert noch)", "fremd": " (gehört einer anderen Person)",
                 "weg": " (nicht mehr in Paperless)", "da": ""}
        docs = [{"nummer": i, "titel": t, "link": l, "wie": w} for i, (t, l, w) in enumerate(self.lagen(pl, stapel), 1)]
        text = "Letzter Scan: %s%s, %s:\n%s" % (wann(stapel.zeit, self.now()), ", " + anzahl(seiten, "Seite", "Seiten") if seiten else "",
                                                 anzahl(len(docs), "Dokument", "Dokumente"),
                                                 "\n".join("%d. %s%s%s" % (d["nummer"], d["titel"], " " + d["link"] if d["link"] else "", nicht[d["wie"]]) for d in docs))
        if stapel.zeit in self.umlegen:
            text += "\nDaran wird gerade etwas geändert; eine Nachricht kommt, sobald es fertig ist."
        return {"ok": True, "text": text, "stapel": stapel.zeit, "seiten": seiten, "dokumente": docs}

    def umbenennen(self, pl, stapel, titel, nummer=None):
        """another title for the stack's one document, or for the one of several that nummer names"""
        namen = stapel.abgelegt
        if not titel:
            return nein("Dein letzter Scan ist schon ein Dokument: „%s“. Soll es anders heißen, schreib den Titel dazu." % self.titel(stapel, namen[0])
                        if len(namen) == 1 else "Wie soll es heißen? Der Titel fehlt. Es ist nichts geändert.")
        i = int(nummer) if str(nummer or "").isdigit() else 1 if len(namen) == 1 else 0
        if not 1 <= i <= len(namen):
            return nein("Dein letzter Scan hat %d Dokumente. Welches soll so heißen?\n%s" % (
                len(namen), "\n".join("%d. %s" % (k, self.titel(stapel, n)) for k, n in enumerate(namen, 1))))
        if offen(stapel) or offen(stapel, "ablage"):
            return nein("Paperless liest deinen Scan gerade noch ein. Schreib mir das in ein paar Minuten noch einmal.")
        e, d = next(((e, d) for e, d in self.jetzige(pl, stapel) if e["name"] == namen[i - 1]), (None, None))
        if not d:
            return nein("Das Dokument gibt es in Paperless nicht mehr. Es ist nichts geändert.")
        pl.anfrage("PATCH", "/api/documents/%d/" % d["id"], {"title": titel})
        e["titel"], stapel.unklar = titel, [n for n in stapel.unklar if n != e["name"]]
        self.protokoll(stapel, "umbenannt: %s (%d)" % (e["name"], d["id"]))
        self.speichern(stapel)
        self.ids_zeigen(stapel)
        self.zeige()
        return {"ok": True, "text": ("Heißt jetzt „%s“.\n%s" % (titel, self.link(d["id"]) if sichtbar(d, pl.benutzer(stapel.person)) else "")).strip()}

    def plan(self, stapel):
        """plan.json, the split as it was made: a change afterwards leaves it"""
        try:
            with open(os.path.join(self.ordner(stapel), "plan.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def umlegen_beginnen(self, pl, stapel, wie, titel):
        """notes the change and answers that it is under way; umlegen_weiter does it, in steps a restart takes up again"""
        plan = self.plan(stapel)
        if not plan or not plan.get("dokumente"):
            return nein("Die gescannten Seiten sind nicht mehr da. Es ist nichts geändert; in Paperless lassen sich Dokumente von Hand zusammenfügen.")
        if wie == "getrennt" and (stapel.umgelegt != "eins" or len(plan["dokumente"]) < 2):
            return nein("Dein letzter Scan ist nicht aus mehreren Dokumenten zusammengelegt, da gibt es nichts wieder zu trennen. Es ist nichts geändert.")
        if wie == "eins":
            erster = next((d["title"] for _, d in self.jetzige(pl, stapel) if d.get("title")), "") or plan["dokumente"][0]["name"]
            neu = [{"name": "Stapel %s.pdf" % stapel.zeit, "titel": titel or erster, "seiten": [n for d in plan["dokumente"] for n in d["seiten"]]}]
        else:
            vergeben = set()
            neu = [{"name": frei("", d["name"], vergeben), "seiten": d["seiten"]} for d in plan["dokumente"]]
        stapel.umlegen, stapel.bescheid = {"wie": wie, "seit": self.now(), "neu": neu}, {}
        self.bescheide.pop(stapel.zeit, None)
        self.umlegen[stapel.zeit] = stapel
        self.speichern(stapel)
        self.protokoll(stapel, "umlegen: %s, %d → %d Dokumente" % (wie, len(stapel.abgelegt), len(neu)))
        was = "wird ein Dokument mit %s: „%s“" % (anzahl(len(neu[0]["seiten"]), "Seite", "Seiten"), neu[0]["titel"]) if wie == "eins" else "werden wieder %d Dokumente" % len(neu)
        return {"ok": True, "laeuft": True, "text": "Ich fange an, fertig ist es noch nicht: Aus deinem Scan (%s) %s. Du bekommst hier eine Nachricht, sobald "
                                                    "es in Paperless liegt; das dauert ein paar Minuten." % (wann(stapel.zeit, self.now()), was)}

    def umlegen_weiter(self, stapel):
        """one step on: the new documents uploaded, found again by their checksum, given what the old ones had, and only
        then the old ones into Paperless' trash. Paperless away is waited out; nothing is given up half done: until
        every new document is there, the old ones stay as they are"""
        u, pl = stapel.umlegen, Paperless(self.cfg)
        try:
            if not all(e.get("gegeben") for e in u["neu"]) and self.now() - u["seit"] > EIN_TAG:
                return self.umlegen_schief(pl, stapel)
            if offen(stapel) or offen(stapel, "ablage"):
                return   # Paperless is still reading the stack's own documents
            if not self.umlegen_ablegen(pl, stapel):
                return
            alt = self.jetzige(pl, stapel)
            for e in u["neu"]:
                if not e.get("gegeben"):
                    self.erben(pl, stapel, e, [d for _, d in alt], u["wie"] == "eins")
                    e["gegeben"] = True
                    self.speichern(stapel)
            for _, d in alt:
                self.wegwerfen(pl, d)
            u["versuche"] = u.get("versuche", 0) + 1
            rest = [d for _, d in self.jetzige(pl, stapel)]
            if not rest or u["versuche"] >= UMLEGEN_VERSUCHE:
                self.umlegen_fertig(pl, stapel, rest)
        except PaperlessWeg as ex:
            log("umlegen, Stapel %s: %s" % (stapel.zeit, ex))
        except Exception:   # the archive's pages unreadable: said, and the old documents are untouched
            log(spur())
            if not all(e.get("gegeben") for e in u["neu"]):
                self.umlegen_schief(pl, stapel)
        finally:
            self.speichern(stapel)

    def ersetzen_weiter(self, stapel):
        """a stack split again: once Paperless has every new document, the ones from before go to its trash; while one
        is missing, or nothing was filed, they stay. Only documents that carry this stack"""
        eintraege = stapel.privat + stapel.ablage
        spaet = self.now() - stapel.eingereiht >= EIN_TAG   # no longer: until then no new document is evaluated
        if stapel.phase or stapel.nachholen or (offen(stapel) or offen(stapel, "ablage")) and not spaet:
            return
        pl, rest = Paperless(self.cfg), []
        try:
            feld = self.feld(pl)
            alle = bool(feld and eintraege) and all(e.get("id") and e.get("wie") != "schon da" for e in eintraege)
            if alle:
                neu = {e["id"] for e in eintraege}
                for i in stapel.vorher:
                    d = pl.dokument(i) if i not in neu else None
                    if d and any(c["field"] == feld and c.get("value") == stapel.zeit for c in d.get("custom_fields") or []):
                        self.wegwerfen(pl, d)
                        rest += [i] if pl.dokument(i) else []
            if rest and not spaet:
                return   # laib's workflow is at it, or Paperless refused: again at the next look
        except PaperlessWeg as e:
            log("ersetzen, Stapel %s: %s" % (stapel.zeit, e))
            return
        stapel.ersetzt = "weg" if alle and not rest else "da"
        self.protokoll(stapel, "die %d Dokumente vom Trennen davor: %s" % (len(stapel.vorher), "im Papierkorb" if stapel.ersetzt == "weg" else "bleiben"))
        stapel.vorher = []
        self.ersetzen.pop(stapel.zeit, None)
        self.speichern(stapel)

    def umlegen_ablegen(self, pl, stapel):
        """the new documents into Paperless; True once it has every one"""
        u, plan, tag = stapel.umlegen, None, None
        alt = {e.get("id") for e in stapel.privat + stapel.ablage}
        for e in u["neu"]:
            if not e.get("hochgeladen"):
                plan = plan or self.plan(stapel)
                seiten = {s["nr"]: Seite(**s) for s in plan["seiten"]}
                original = next(iter(glob.glob(os.path.join(self.ordner(stapel), "original.*"))), "")
                pdf = os.path.join(self.ordner(stapel), "umlegen.pdf")
                pdf_aus_seiten(self.cfg, original, [seiten[n] for n in e["seiten"]], pdf)
                tag = tag or pl.tag(self.cfg.tag)
                e.update(pruefsummen(pdf))
                pl.hochladen(pdf, e["name"], tag, e.get("titel") or "")
                os.unlink(pdf)
                e["hochgeladen"] = self.now()
                self.speichern(stapel)
            elif not e.get("id"):
                e["id"] = next((d for d, _ in pl.mit_pruefsumme(e) if d not in alt), None)
                if not e["id"] and self.now() - e["hochgeladen"] > NICHT_ANGENOMMEN:
                    self.umlegen_schief(pl, stapel)
                    return False
        return all(e.get("id") for e in u["neu"])

    def erben(self, pl, stapel, e, alt, eins):
        """a new document takes over from the ones it replaces whose it is, never wider than the narrowest of them:
        the household's only when all were; one person's when one of them was; of two persons the starter's, else
        Dokumente's own, for its sorting to decide. One document of all also takes the tags, the first date,
        sender and type and each field's first value; several are read again as after a scan."""
        ich, wem, tags = pl.benutzer(self.cfg.paperless_user), pl.benutzer(stapel.person), pl.tags()
        doc = pl.dokument(e["id"])
        if not doc:
            raise PaperlessWeg("das neue Dokument %d ist nicht zu sehen" % e["id"])
        if doc.get("owner") not in (None, ich):
            return   # given just before a restart
        besitzer = {d.get("owner") for d in alt}
        personen = besitzer - {None, ich}
        ziel = (wem if stapel.fuer and wem else next(iter(personen)) if len(personen) == 1 else wem if wem in personen
                else None if besitzer == {None} else ich)
        haushalt, eingang = tags.get("haushalt"), tags.get("eingang")
        nicht = {tags.get(n) for n in ("prüfen", "doppelt", PAPIERKORB.casefold())} | ({eingang} if ziel != ich else set()) | ({haushalt} if ziel is not None else set())
        behalten = set(doc.get("tags") or []) | ({eingang} - {None} if ziel == ich else set())
        rechte = {}
        for k in ("view", "change"):
            wer_ = [((d.get("permissions") or {}).get(k) or {}) for d in alt]
            je = {x: set.intersection(*[set(w.get(x) or []) for w in wer_]) if wer_ else set() for x in ("users", "groups")}
            rechte[k] = {"users": sorted((je["users"] | {ich}) - {ziel}), "groups": sorted(je["groups"])} if ziel is not None else {"users": [], "groups": []}
        body, felder = {"owner": ziel, "set_permissions": rechte}, {}
        if eins:
            behalten |= {t for d in alt for t in d.get("tags") or []}
            for k in ("created", "correspondent", "document_type"):
                wert = next((d[k] for d in alt if d.get(k)), None)
                if wert:
                    body[k] = wert
            for d in alt:
                for c in d.get("custom_fields") or []:
                    if felder.get(c["field"]) in (None, "", []):
                        felder[c["field"]] = c.get("value")
        if self.feld(pl):
            felder[self.feld(pl)] = stapel.zeit
        body.update(tags=sorted(behalten - nicht), custom_fields=[{"field": f, "value": v} for f, v in felder.items()])
        pl.anfrage("PATCH", "/api/documents/%d/" % e["id"], body)

    def wegwerfen(self, pl, d):
        """one replaced document into Paperless' trash, where it can be fetched back: Dokumente deletes only what is
        its own or nobody's; for a person's own laib's workflow does it, on the tag PAPIERKORB"""
        try:
            if d.get("owner") in (None, pl.benutzer(self.cfg.paperless_user)):
                pl.anfrage("DELETE", "/api/documents/%d/" % d["id"])
            elif pl.tags().get(PAPIERKORB.casefold()):
                pl.anfrage("PATCH", "/api/documents/%d/" % d["id"], {"tags": sorted(set(d.get("tags") or []) | {pl.tags()[PAPIERKORB.casefold()]})})
        except PaperlessWeg as e:
            if e.code not in (403, 404):
                raise

    def umlegen_fertig(self, pl, stapel, rest):
        """the stack is its new documents now; the one message with what was really done"""
        u, zahl = stapel.umlegen, len(stapel.abgelegt)
        for d in rest:   # they stayed: marked as doppelt.py marks a person's duplicate, for them to delete
            if pl.dokument(d["id"]):
                pl.anfrage("PATCH", "/api/documents/%d/" % d["id"], {"tags": sorted(set(d.get("tags") or []) | {pl.tag("Doppelt")})})
        neu = [{k: v for k, v in e.items() if k not in ("gegeben", "seiten")} | {"fertig": True, "wie": "abgelegt"} for e in u["neu"]]
        stapel.privat, stapel.ablage = (neu, []) if stapel.fuer else ([], neu)
        stapel.abgelegt, stapel.pruefen, stapel.unklar, stapel.umgelegt = [e["name"] for e in neu], {}, [], "eins" if u["wie"] == "eins" else ""
        lagen = self.lagen(pl, stapel)
        if u["wie"] == "eins":
            text = "Jetzt ein Dokument mit %s: „%s“" % (anzahl(len(u["neu"][0]["seiten"]), "Seite", "Seiten"), neu[0]["titel"])
            text += "\n" + lagen[0][1] if lagen[0][1] else ""
        else:
            text = "Wieder %d Dokumente in Paperless:\n%s" % (len(neu), "\n".join("%d. %s%s" % (i, kurz(t), "\n" + l if l and len(neu) <= MIT_LINK else "")
                                                                                  for i, (t, l, _) in enumerate(lagen[:LISTE], 1)))
        if any(w == "wartet" for _, _, w in lagen):
            text += "\nIn Paperless siehst du es, sobald es einsortiert ist; das dauert noch ein paar Minuten."
        if rest:
            text += "\n%s noch da: in Paperless den Tag „Doppelt“ öffnen und löschen." % ("Ein altes ist" if len(rest) == 1 else "%d alte sind" % len(rest))
        else:
            text += "\nWas vorher da war, liegt im Papierkorb von Paperless."
        if u["wie"] == "eins" and zahl > 1:
            text += " Doch nicht? Antworte: wieder trennen"
        self.umlegen_ende(stapel, text)

    def umlegen_schief(self, pl, stapel):
        """it did not work out: what is new goes again, what was there stays"""
        for e in stapel.umlegen["neu"]:
            d = pl.dokument(e["id"]) if e.get("id") else None
            if d:
                self.wegwerfen(pl, d)
        self.umlegen_ende(stapel, "Das hat nicht geklappt. Deine Dokumente vom Scan (%s) sind da, wie sie waren. "
                                  "Versuch es später noch einmal." % wann(stapel.zeit, self.now()))

    def umlegen_ende(self, stapel, text):
        stapel.umlegen, stapel.meldung = {}, text
        self.umlegen.pop(stapel.zeit, None)
        self.speichern(stapel)
        self.protokoll(stapel, text.splitlines()[0])
        for l in self.letzte:
            if l.get("stapel") == stapel.zeit:
                l["dokumente"] = [self.dokument(stapel, n) for n in stapel.abgelegt]
        self.zeige()
        melde(self.cfg, stapel.person, text)

    def nachholen_pruefen(self):
        """the next split to redo (#831): after its wait, once the model answers; after a day, unsorted"""
        with self.lock:
            if not self.nachholen:
                return
            stapel = min(self.nachholen.values(), key=lambda s: s.nachholen.get("naechster", 0))
        n, jetzt_ = stapel.nachholen, self.now()
        if jetzt_ - n.get("seit", 0) >= EIN_TAG:
            def tag_um(messages):
                raise ModellWeg(n.get("grund") or "keine Antwort")
            return self.verarbeiten(stapel, tag_um)
        if jetzt_ < n.get("naechster", 0) or jetzt_ - self.gepingt < self.cfg.ping_s:
            return
        self.gepingt = jetzt_
        grund = modell_antwortet(self.cfg)
        if grund:
            log("nachholen %s: das Modell antwortet noch nicht (%s)" % (stapel.zeit, grund))
            return
        n["versuche"] = n.get("versuche", 0) + 1
        self.protokoll(stapel, "das Modell antwortet wieder: Trennen nachholen, Versuch %d von %d" % (n["versuche"], NACHHOLEN))
        self.verarbeiten(stapel)

    def aufraeumen(self):
        self.aufgeraeumt = self.now()
        grenze = self.now() - self.cfg.keep_days * 86400
        for pfad in glob.glob(os.path.join(self.cfg.data, "*")):
            zeit = os.path.basename(pfad)
            if (not ZEIT.match(zeit) or (self.offen and self.offen.zeit == zeit) or self.status.get("stapel") == zeit
                    or zeit in self.nachholen or zeit in self.uebergabe or zeit in self.markieren or zeit in self.umlegen or zeit in self.bescheide or zeit in self.ersetzen
                    or any(st.zeit == zeit for st in self.reihe) or (self.in_arbeit and self.in_arbeit.zeit == zeit)):
                continue
            try:
                alt = os.path.getmtime(os.path.join(pfad, "stapel.json")) < grenze
            except OSError:
                alt = os.path.getmtime(pfad) < grenze
            if alt:
                shutil.rmtree(pfad, ignore_errors=True)


def gleich(lage_oder_stapel, stapel):
    """the same stack: a Stapel, or a part's state holding one"""
    st = lage_oder_stapel.get("stapel") if isinstance(lage_oder_stapel, dict) else lage_oder_stapel
    return st is not None and stapel is not None and st.zeit == stapel.zeit


def verkehrt(seiten):
    """a duplex run, front first per sheet, whose stack lay the wrong way up (#808): (nearly) every sheet
    with print carries it on the back only. A stack laid right has print on its fronts; one with
    print on both sides cannot tell and stays as it came."""
    blaetter = [seiten[i:i + 2] for i in range(0, len(seiten) - 1, 2)]
    hinten = sum(1 for v, r in blaetter if v.leer and not r.leer)
    vorne = sum(1 for v, r in blaetter if not v.leer and r.leer)
    return hinten >= 2 and 5 * vorne <= hinten


def lage(geraet):
    """the finished message's line on a stack turned round: how it lay, so it lies right next time"""
    if geraet.split(":", 1)[0] == "fujitsu":
        return "Der Stapel lag mit der Schrift nach oben; die Reihenfolge ist umgedreht. Beim nächsten Mal mit der Schrift nach unten einlegen."
    if geraet.startswith("epson2"):
        return "Der Stapel lag mit der Schrift nach unten; die Reihenfolge ist umgedreht. Beim nächsten Mal mit der Schrift nach oben einlegen."
    return "Der Stapel lag andersherum im Einzug; die Reihenfolge ist umgedreht."


def jetzt():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def scanner_grund(stderr):
    """the scanner's own reason, the last error line that is not the closing "Batch terminated" """
    zeilen = [z.strip() for z in stderr.splitlines() if z.strip() and "batch terminated" not in z.lower()
              and re.search(r"error|jam|fail|sane_|invalid|cover|refused", z, re.I)]
    grund = zeilen[-1] if zeilen else "ohne Angabe"
    return re.sub(r"^scanimage:\s*", "", grund)[:200]


def aus_text(host):
    return "Der Scanner unter %s antwortet nicht – ist er an?" % host


def zu_text(geraet):
    if am_usb(geraet):
        return "Der Scanner am USB der Box meldet sich nicht – ist er an und eingesteckt?"
    ziel = adresse(geraet)
    return ("Der Scanner%s antwortet, lässt sich aber nicht öffnen – scannt gerade jemand anders? Sonst ihn aus- und "
            "wieder einschalten." % (" unter " + ziel[0] if ziel else ""))


def am_usb(geraet):
    """a scanner on the box's USB: a backend SANE does not reach over the network (#801)"""
    return bool(geraet) and ":net:" not in geraet and not re.match(r"(airscan|escl|net):", geraet)


def einzug(geraet, duplex, area):
    """the feeder's options as the device's backend names them (#801); the area after the page size,
    which bounds it. fujitsu: ADF Duplex/Front, a page that defaults to Letter, no --adf-mode, no
    --auto-eject (it fails on both); epson2 and the rest as the WF-3540 took them."""
    w, h = ("%g" % area[0], "%g" % area[1])
    if geraet.split(":", 1)[0] == "fujitsu":
        return ["--source", "ADF Duplex" if duplex else "ADF Front", "--page-width", w, "--page-height", h, "-x", w, "-y", h]
    return ["--source", "Automatic Document Feeder", "--adf-mode", "Duplex" if duplex else "Simplex", "-x", w, "-y", h, "--auto-eject=yes"]


def usb_fehlt(sys_usb, dev):
    """the nodes of the host's USB devices this container lacks; none when it was given no USB at all"""
    if not os.path.isdir(dev):
        return []
    fehlt = []
    for d in glob.glob(os.path.join(sys_usb, "*")):
        try:
            bus, num = (int(open(os.path.join(d, n)).read()) for n in ("busnum", "devnum"))
        except (OSError, ValueError):
            continue   # an interface, no device of its own
        knoten = os.path.join(dev, "%03d" % bus, "%03d" % num)
        if not os.path.exists(knoten):
            fehlt.append(knoten)
    return sorted(fehlt)


def adresse(geraet):
    """where a SANE device listens: epson2:net:<host> on 1865, escl:<url> on its URL's port; None when its name does not say"""
    m = re.fullmatch(r"epson2:net:([\w.-]+)", geraet or "")
    if m:
        return m.group(1), EPSON2
    m = re.match(r"escl:(https?)://([\w.-]+)(?::(\d+))?", geraet or "")
    if m:
        return m.group(2), int(m.group(3) or (443 if m.group(1) == "https" else 80))
    return None


def tcp(host, port, timeout):
    """"" when the port takes a connection, else why not"""
    try:
        socket.create_connection((host, port), timeout).close()
        return ""
    except OSError as e:
        return str(e) or type(e).__name__


def hole(url, timeout):
    """an eSCL answer, at most 64 KiB; a printer's certificate is its own, never one a CA signed"""
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "laib-scan"}), timeout=timeout, context=ctx) as r:
        return r.read(65536)


def nachbarn(arp="/proc/net/arp", route="/proc/net/route"):
    """the LAN's neighbours: the host's table (the service runs on the host network, so this is the host's,
    as `laib net geraete` reads it, #577), complete IPv4 entries on the default route's interface"""
    try:
        with open(arp) as f:
            zeilen = f.read().splitlines()[1:]
    except OSError:
        return []
    lan = set()
    try:
        with open(route) as f:
            lan = {z.split()[0] for z in f.read().splitlines()[1:] if len(z.split()) > 1 and z.split()[1] == "00000000"}
    except OSError:
        pass
    out = []
    for z in zeilen:
        f = z.split()
        try:
            ok = len(f) >= 6 and int(f[2], 0) & 2 and len(f[3]) == 17 and f[3] != "00:00:00:00:00:00"
            ip = ipaddress.IPv4Address(f[0]) if ok else None
        except ValueError:
            continue
        if ip and ip.is_private and not ip.is_link_local and (not lan or f[5] in lan) and f[0] not in out:
            out.append(f[0])
    return out[:254]


def wecken(ips, warte):
    """one UDP datagram to the discard port of each address of the neighbours' /24s, as `laib net geraete
    --wecken` knocks (#577): a sleeping scanner answers the kernel's ARP and lands in the table"""
    netze = {ipaddress.IPv4Network(ip + "/24", strict=False) for ip in ips}
    if not netze:
        return
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for netz in list(netze)[:4]:
            for a in netz.hosts():
                try:
                    s.sendto(b"\0", (str(a), 9))
                except OSError:
                    pass
    time.sleep(warte)


def escl_name(ip, timeout):
    """an eSCL scanner's base URL and its MakeAndModel, from ScannerCapabilities on 80, else 443"""
    for schema, port in (("http", 80), ("https", 443)):
        try:
            body = hole("%s://%s/eSCL/ScannerCapabilities" % (schema, ip), timeout)
        except (OSError, ValueError):
            continue
        if b"ScannerCapabilities" in body:
            m = re.search(rb"<(?:\w+:)?MakeAndModel>([^<]{1,80})<", body)
            return "escl:%s://%s:%d" % (schema, ip, port), m.group(1).decode("utf-8", "replace").strip() if m else ""
    return None


def direkt_suchen(ips, frist, timeout):
    """the neighbours asked in parallel on 1865 (epson2) and eSCL, within frist seconds all told: two known
    scanner ports, no port scan; what has not answered by then is not a find"""
    if not ips:
        return []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(64, 2 * len(ips)))
    epson = {pool.submit(tcp, ip, EPSON2, timeout): ip for ip in ips}
    escl = {pool.submit(escl_name, ip, timeout): ip for ip in ips}
    fertig, _ = concurrent.futures.wait(list(epson) + list(escl), timeout=frist)
    pool.shutdown(wait=False, cancel_futures=True)
    namen = {escl[f]: f.result() for f in escl if f in fertig and f.result()}
    out = []
    for f, ip in epson.items():
        if f in fertig and f.result() == "":
            name = namen.get(ip, ("", ""))[1]
            out.append({"geraet": "epson2:net:" + ip, "name": name or "Epson-Scanner unter " + ip})
    out += [{"geraet": url, "name": name or "eSCL-Scanner unter " + ip} for ip, (url, name) in namen.items()]
    return out


def wartet_text(stapel):
    n = stapel.blatt + 1
    return ("Der Scanner hat bei Blatt %d abgebrochen (Scanner: %s). %d Blatt sind gescannt. Stau lösen, den Rest ab Blatt %d "
            "einlegen, dann „weiter“ – oder „abschliessen“ (nur die %d Blatt) bzw. „verwerfen“." % (n, stapel.grund, stapel.blatt, n, stapel.blatt))


def sane_netz(scanner, etc="/etc/sane.d"):
    """a network scanner named backend:net:host is in its backend's config, as SANE finds it"""
    m = re.fullmatch(r"([a-z0-9_]+):net:([\w.:-]+)", scanner or "")
    conf = m and os.path.join(etc, m.group(1) + ".conf")
    if not conf or not os.path.exists(conf):
        return
    with open(conf) as f:
        if re.search(r"(?m)^net\s+%s\s*$" % re.escape(m.group(2)), f.read()):
            return
    with open(conf, "a") as f:
        f.write("\nnet %s\n" % m.group(2))


def sane_suche(etc="/etc/sane.d"):
    """epson2 searches the network itself only when told: net autodiscovery (#571)"""
    conf = os.path.join(etc, "epson2.conf")
    if not os.path.exists(conf):
        return
    with open(conf) as f:
        if re.search(r"(?m)^net\s+autodiscovery\s*$", f.read()):
            return
    with open(conf, "a") as f:
        f.write("\nnet autodiscovery\n")


def main(argv):
    cfg = Config.from_env(os.environ)
    if argv[1:2] == ["redo"] and len(argv) == 3 and ZEIT.match(argv[2]):
        # the CLI in the container: the same order laib scan writes
        ziel = os.path.join(cfg.data, "auftrag", "%d.json" % time.time_ns())
        with open(ziel + ".tmp", "w") as f:
            json.dump({"aktion": "redo", "stapel": argv[2], "von": "cli"}, f)
        os.rename(ziel + ".tmp", ziel)
        return 0
    if argv[1:2] == ["pruefe"] and len(argv) == 3 and ZEIT.match(argv[2]):
        print(pruefe_stapel(cfg, argv[2]))
        return 0
    if argv[1:]:
        print("usage: scan.py [redo <JJJJ-MM-TTThh-mm-ss> | pruefe <JJJJ-MM-TTThh-mm-ss>]", file=sys.stderr)
        return 1
    for d in (cfg.data, cfg.eingang):
        os.makedirs(d, exist_ok=True)
    sane_netz(cfg.scanner)
    sane_suche()
    log("bereit: Eingang %s, Scanner %s, Modell %s, Trennblätter %s" % (cfg.eingang, cfg.scanner or "keiner", cfg.model_name or "keins",
                                                                     "ja" if zbar() else "nein (libzbar.so.0 fehlt)"))
    Dienst(cfg).schleife()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
