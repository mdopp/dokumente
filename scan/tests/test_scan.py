"""scan (laib #568) without a scanner, Tesseract or a GPU: pages are tiny
synthetic PGMs whose bytes the fake OCR maps to text, the model is a
function, scanimage a script that stops where it is told."""
import glob, importlib.util, json, os, tempfile, textwrap, threading, time, unittest

# by its path: run from the repo root, "scan" is the folder, not the program
_spec = importlib.util.spec_from_file_location("scan", os.path.join(os.path.dirname(__file__), "..", "scan.py"))
scan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scan)

TEXTE, DREHUNG = {}, {}


def seite(wert, marke, w=20, h=10):
    data = bytearray([wert]) * (w * h)
    data[0], data[3] = marke, (marke * 7) % 256
    return scan.Bild(w, h, 1, bytes(data))


def vorne(marke, text):
    b = seite(120, marke)
    TEXTE[b.data] = text
    return b


def leer(marke):
    return seite(252, marke)


def durchscheinend(marke):
    b = seite(250, marke)
    TEXTE[b.data] = "Kehr ngeb ssuM ldeB reiF"   # read as it lies: noise, too many words for blank alone
    TEXTE[scan.gespiegelt(b).data] = " ".join(["Schornsteinfeger", "Rechnung", "Kehrbezirk", "Messung"] * 4)
    return b


def fake_ocr(pfad):
    return TEXTE.get(scan.lies_pnm(pfad).data, "")


def fake_osd(pfad):
    return DREHUNG.get(scan.lies_pnm(pfad).data, (0, 0.0))


BRIEF_A1 = "Bezirksschornsteinfeger Mosel Rechnung Nr 4711 vom 01.05.2023 Kehrung Messung Abgaswege Betrag Euro Seite eins von zwei"
BRIEF_A2 = "Fortsetzung Seite zwei von zwei Zahlbar innerhalb vierzehn Tagen ohne Abzug Bankverbindung Sparkasse Osnabrueck"
BRIEF_B = "Abfallwirtschaft ASV Bescheid ueber Abfallgebuehren vom 03.02.2021 Grundstueck Restmuell Biotonne Gebuehr Jahr"


def antwort(seiten, zweite=3):
    """the model's answer; its page numbers are places in what it was sent, from 1 (#808)"""
    return json.dumps({"seiten": seiten, "dokumente": [
        {"erste_seite": 1, "art": "Rechnung", "absender": "Mosel", "datum": "2023-05-01", "titel": "Rechnung Schornsteinfeger"},
        {"erste_seite": zweite, "art": "Bescheid", "absender": "ASV", "datum": "2021-02-03", "titel": "Abfallgebühren"}]})


def gesendet(messages):
    """what the model was sent: (the number it saw, the page's text) per page"""
    return __import__("re").findall(r"--- Seite (\d+) ---\n([^\n]*)", messages[1]["content"])


class Bilder(unittest.TestCase):
    def test_turns_and_mirrors_like_the_page_lies(self):
        # 3 wide, 2 high: a b c / d e f
        b = scan.Bild(3, 2, 1, b"abcdef")
        self.assertEqual(scan.gedreht(b, 90), scan.Bild(2, 3, 1, b"daebfc"))
        self.assertEqual(scan.gedreht(b, 270), scan.Bild(2, 3, 1, b"cfbead"))
        self.assertEqual(scan.gedreht(b, 180).data, b"fedcba")
        self.assertEqual(scan.gespiegelt(b).data, b"cbafed")
        farbe = scan.Bild(2, 1, 3, b"RGBrgb")
        self.assertEqual(scan.gespiegelt(farbe).data, b"rgbRGB")
        self.assertEqual(scan.gedreht(farbe, 180).data, b"rgbRGB")

    def test_a_cut_off_scan_is_no_page(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.pnm")
            scan.schreib_pnm(seite(120, 1), p)
            self.assertEqual(scan.lies_pnm(p).w, 20)
            with open(p, "r+b") as f:
                f.truncate(os.path.getsize(p) - 7)
            with self.assertRaises(ValueError):
                scan.lies_pnm(p)


class Trennblatt(unittest.TestCase):
    """#814: the reader is the box's own libzbar, so this runs where libzbar0 is installed (CI, the image)"""
    def test_libzbar_is_there(self):
        self.assertIsNotNone(scan.zbar(), "libzbar.so.0 fehlt: apt-get install libzbar0")

    def test_patch_t_reads_as_code128_and_as_qr_turned_or_not(self):
        self.assertEqual(scan.strichcodes(strichcode(CODE128_PATCH_T)), ["PATCH T"])
        self.assertEqual(scan.strichcodes(strichcode(QR_PATCH_T, modul=4, w=200, h=200)), ["PATCH T"])
        self.assertEqual(scan.strichcodes(scan.gedreht(strichcode(CODE128_PATCH_T), 90)), ["PATCH T"])
        self.assertEqual(scan.strichcodes(scan.gedreht(strichcode(CODE128_PATCH_T), 180)), ["PATCH T"])
        farbe = strichcode(CODE128_PATCH_T)
        farbe = scan.Bild(farbe.w, farbe.h, 3, bytes(v for v in farbe.data for _ in range(3)))
        self.assertEqual(scan.strichcodes(farbe), ["PATCH T"])

    def test_only_the_exact_payload_separates(self):
        self.assertEqual(scan.strichcodes(strichcode(CODE128_ASN)), ["ASN00012"])
        self.assertFalse(scan.ist_trenner(strichcode(CODE128_ASN)))
        self.assertFalse(scan.ist_trenner(leer(1)))
        self.assertTrue(scan.ist_trenner(strichcode(CODE128_PATCH_T)))


class Seiten(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.alt = scan.ocr, scan.osd
        scan.ocr, scan.osd = fake_ocr, fake_osd

    def tearDown(self):
        scan.ocr, scan.osd = self.alt

    def pruefe(self, b, nr=1, text=None):
        p = os.path.join(self.d, "s-%d.pgm" % nr)
        scan.schreib_pnm(b, p)
        return scan.pruefe_seite(p, nr, text)

    def test_the_blank_back_of_grey_paper_goes_a_wordless_photo_stays(self):
        # dokumente#2: OS-Solar's grey sheets, backs at 74 % with a spread of 8-9, were kept as content
        grau = seite(190, 1, w=60, h=60)
        s = self.pruefe(grau, 1)
        self.assertTrue(s.leer, s)
        self.assertEqual(s.warum, "gleichmäßig, kein Text")
        foto = scan.Bild(60, 60, 1, bytes((i * 37) % 256 for i in range(3600)))   # dark and uneven, no words
        self.assertFalse(self.pruefe(foto, 2).leer, "a photo is no blank page")

    def test_blank_and_show_through_go_a_printed_front_stays(self):
        self.assertTrue(self.pruefe(leer(1)).leer)
        s = self.pruefe(durchscheinend(2))
        self.assertTrue(s.leer, s)
        self.assertIn("durchscheinend", s.warum)
        self.assertFalse(self.pruefe(vorne(3, BRIEF_A1)).leer)
        # bright but read: a short letter on white paper is no blank page
        kurz = seite(250, 4)
        TEXTE[kurz.data] = "Kündigung zum Monatsende Mit freundlichen Grüßen Musterfrau"
        self.assertFalse(self.pruefe(kurz).leer)

    def test_a_separator_is_no_blank_page_however_bright(self):
        s = self.pruefe(strichcode(CODE128_PATCH_T, w=600, h=800))
        self.assertTrue(s.hell >= scan.HELL, s.hell)
        self.assertEqual((s.trenner, s.leer, s.warum), (True, False, "Trennblatt"))
        self.assertFalse(self.pruefe(vorne(7, BRIEF_A1), 2).trenner)

    def test_a_page_upside_down_is_turned_only_when_osd_is_sure(self):
        b = vorne(5, "")
        DREHUNG[b.data] = (180, 9.5)
        TEXTE[scan.gedreht(b, 180).data] = BRIEF_B
        s = self.pruefe(b)
        self.assertEqual((s.drehung, s.text), (180, BRIEF_B))
        unsicher = vorne(6, BRIEF_A2)
        DREHUNG[unsicher.data] = (90, 1.2)
        self.assertEqual(self.pruefe(unsicher, 2).drehung, 0)

    def test_a_page_without_any_text_just_under_bright_is_blank_a_photo_or_handwriting_stays(self):
        # #808: the fronts of a face-up stack, 0 words at 92-93 %, show-through of the print on their backs
        fast = seite(238, 8)
        self.assertLess(scan.helligkeit(fast), scan.HELL)
        s = self.pruefe(fast)
        self.assertTrue(s.leer, s)
        self.assertIn("kein Text", s.warum)
        self.assertFalse(self.pruefe(seite(110, 9), 2).leer, "a photo: dark, no words")
        hand = seite(238, 10)
        TEXTE[hand.data] = "Mi ll 2 a5 0k"   # handwriting: Tesseract reads marks, no words
        s = self.pruefe(hand, 3)
        self.assertEqual(s.woerter, 0)
        self.assertFalse(s.leer, "handwriting: marks are read")

    def test_a_pdfs_text_layer_is_read_as_it_is(self):
        b = seite(130, 7)
        s = self.pruefe(b, 1, BRIEF_A1 + " " + BRIEF_A2)
        self.assertEqual(s.text, BRIEF_A1 + " " + BRIEF_A2)


def inhalt(nrs, hell=0.5):
    return [scan.Seite(nr=n, bild="", hell=hell, text="Text %d" % n, woerter=10) for n in nrs]


# invented letters (#808): a first page has the recipient's address and a date or a number
BRIEF_1 = "Stadtwerke Musterhausen\nFamilie Beispiel\nMusterweg 1\n12345 Musterstadt\nDatum: 14.03.2024\nAbschlag Strom"
BRIEF_2 = "Tischlerei Holzwurm\nHerrn Erika Beispiel\nMusterweg 1\n12345 Musterstadt\nAngebot Nr. 2024-17\nTreppe"
BRIEF_3 = "Bezirksschornsteinfeger Rauch\nFrau Erika Beispiel\nRech.-Nr.: 77/24/1\nDatum: 02.07.2024\nKehrung"
FOLGE = "Fortsetzung der Leistungen\nSeite 2 von 2\nZwischensumme Gesamtbetrag"


RECHNUNG = "Bezirksschornsteinfeger Rauch\nFamilie Beispiel\nMusterweg 1\n12345 Musterstadt\nDatum: 02.07.%d\nRech.-Nr.: 77/%02d/1\nRechnung Kehrarbeiten %d"
BESCHEID = "Bezirksschornsteinfeger Rauch\nFamilie Beispiel\n12345 Musterstadt\nFeuerstättenbescheid Nr.: 4711-3-1\nDatum: 11.08.2020"
ANGEBOT_1 = "Tischlerei Holzwurm\nFamilie Beispiel\nMusterweg 1\n12345 Musterstadt\nAngebot Nr.: 2024-17\nDatum: 08.09.2024\nTreppe"
ANGEBOT_2 = "Tischlerei Holzwurm\nFamilie Beispiel\n12345 Musterstadt\nDatum: 08.09.2024\nSeite 2 von 3\nMaterial Eiche"


# dokumente#12: the shape of the box's stack 2026-10-29T18-03-48, invented texts. One clinic's reports of
# one day, each one sheet or two, then another hospital's page with its page number, a pension insurer's
# form over five sheets and its discharge report on the stack's one sheet printed on both sides
KLINIK = "Klinik Seeblick\nHerrn Max Beispiel\nMusterweg 1\n12345 Musterstadt\nDatum: 14.02.2024\n%s"
REHA_18_03 = [
    (2, KLINIK % "Kapillarblutgas Patientenbericht", True, "Klinik Seeblick"),
    (4, KLINIK % "Ruhe-EKG Befund\nSeite 1 von 2", True, "Klinik Seeblick"),
    (6, "Klinik Seeblick\nRuhe-EKG Befund\nSeite 2 von 2\nMessung vom 13.02.2024 Sinusrhythmus", False, "Klinik Seeblick"),
    (8, KLINIK % "Untersuchungsprotokoll Ruhe-EKG", True, "Klinik Seeblick"),
    (10, KLINIK % "Lungenfunktion Bodyplethysmographie\nSeite 1 von 2", True, "Klinik Seeblick"),
    (12, "Klinik Seeblick\nLungenfunktion\nSeite 2 von 2\nDiffusionskapazität", False, "Klinik Seeblick"),
    (14, "Klinik Seeblick\nHerrn Max Beispiel\nMusterweg 1\n12345 Musterstadt\nDatum: 19.11.2023\nRöntgen Thorax Befund", True, "Klinik Seeblick"),
    (16, "Klinikum Nord Notaufnahme\nBehandlungsbericht vom 19.11.2023\nSeite 2 von 3\nVerlauf in der Notaufnahme", True, "Klinikum Nord"),
    (18, "Deutsche Rentenversicherung\nReha-Nachsorge Formular G4802\nSeite 1 von 5\nAngaben zur Person", True, "Deutsche Rentenversicherung"),
] + [(n, "Deutsche Rentenversicherung\nReha-Nachsorge G4802\nSeite %d von 5\nEmpfehlungen am 05.03.2024" % (n // 2 - 8), False, "Deutsche Rentenversicherung")
     for n in (20, 22, 24, 26)] + [
    (27, "Deutsche Rentenversicherung\nHerrn Max Beispiel\nMusterweg 1\n12345 Musterstadt\nDatum: 01.03.2024\nÄrztlicher Entlassungsbericht", True, "Deutsche Rentenversicherung"),
    (28, "Ärztlicher Entlassungsbericht\nSeite 2\nDiagnosen und Verlauf", False, "Deutsche Rentenversicherung")]


def wie_das_modell(wahr, nur_erste=lambda gesendet: False):
    """a model that answers each page sent as wahr says (text → (neu, sender)); for the windows nur_erste
    picks, only the first page (the box's second window of 2026-10-29T17-07-46, twice)"""
    def frage(messages):
        sent = __import__("re").findall(r"--- Seite (\d+) ---\n(.*?)(?=\n\n--- Seite |\Z)", messages[1]["content"], __import__("re").S)
        seiten = [{"seite": int(n), "neu": int(n) == 1 or wahr[t.strip()][0], "absender": wahr[t.strip()][1]} for n, t in sent]
        if nur_erste(sent) and len(messages) <= 4:
            seiten = seiten[:1]
        return json.dumps({"seiten": seiten})
    return frage


# separator sheets (#814): Paperless-ngx' default CONSUMER_BARCODE_STRING, as Homes prints it; the
# modules as python-barcode and qrcode lay them out, drawn here into a page
CODE128_PATCH_T = "1101001000011101110110101000110001101110001010001000110110001010001101100110011011100010111011101101100011101011"
CODE128_ASN = "110100100001010001100011011101000101110001101011101111011011001100110011011001011110111011001110010110000101001100011101011"
QR_PATCH_T = """111111100110001111111 100000101101101000001 101110100111001011101 101110100000001011101 101110101010101011101
100000100100101000001 111111101010101111111 000000000011100000000 101010100001000010010 101000011100001001101 000110110000100010010
011011011010001000011 110111101010101010111 000000001011010101110 111111100111011100010 100000100101110110101 101110101101011100101
101110100110001101110 101110101010100010101 100000100110001000011 111111101110101101101""".split()


def strichcode(zeilen, modul=3, rand=40, hoehe=None, w=480, h=200):
    """a bright page with the modules drawn dark, each `modul` pixels; a 1D code is one row drawn `hoehe` high"""
    if isinstance(zeilen, str):
        zeilen = [zeilen] * ((hoehe or 80) // modul)
    data = bytearray([252]) * (w * h)
    for r, zeile in enumerate(zeilen):
        for c, bit in enumerate(zeile):
            if bit == "1":
                for y in range(rand + r * modul, rand + (r + 1) * modul):
                    a = y * w + rand + c * modul
                    data[a:a + modul] = bytes(modul)
    return scan.Bild(w, h, 1, bytes(data))


def briefe(*texte):
    return [scan.Seite(nr=n, bild="", hell=0.5, text=t, woerter=10) for n, t in enumerate(texte, 1)]


class Trennen(unittest.TestCase):
    def test_documents_are_runs_from_each_start_never_the_models_page_groups(self):
        seiten = [{"seite": 1, "neu": True}, {"seite": 2, "neu": False}, {"seite": 3, "neu": True}, {"seite": 4}]
        docs, _ = scan.trennen(inhalt([1, 2, 3, 4]), lambda m: "```json\n" + json.dumps({"seiten": seiten, "dokumente": [
            {"erste_seite": 3, "absender": "ASV", "titel": "Bescheid"}, {"erste_seite": 3, "seiten": [1, 3]}]}) + "\n```")
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2], [3, 4]])

    def test_the_first_page_starts_a_document_even_unmarked(self):
        docs, _ = scan.trennen(inhalt([2, 5]), lambda m: json.dumps({"seiten": [{"seite": 1}, {"seite": 2, "neu": True}]}))
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[2], [5]])

    def test_the_model_sees_the_pages_numbered_as_sent_and_its_answer_maps_back(self):
        # #808: after the blanks went, the stack's numbers were 2, 4, 6, 8 and the model answered 1, 2, 3, 4
        gesehen = []

        def frage(messages):
            gesehen.append(gesendet(messages))
            n = len(gesehen[-1])   # by place, whatever the labels say
            return json.dumps({"seiten": [{"seite": i, "neu": i in (1, 3)} for i in range(1, n + 1)],
                               "dokumente": [{"erste_seite": 3, "absender": "Stadtwerke", "titel": "Abschlag"}]})
        docs, _ = scan.trennen(inhalt([2, 4, 6, 8]), frage)
        self.assertEqual(gesehen, [[("1", "Text 2"), ("2", "Text 4"), ("3", "Text 6"), ("4", "Text 8")]])
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[2, 4], [6, 8]])
        self.assertEqual((docs[1].absender, docs[1].titel), ("Stadtwerke", "Abschlag"))

    def test_every_answer_is_kept_as_it_came(self):
        roh = []
        scan.trennen(inhalt([3, 7]), lambda m: '```json {"seiten": [{"seite": 1, "neu": true}, {"seite": 2}]} ```', roh)
        self.assertEqual(roh, [{"fenster": 1, "versuch": 1, "seiten": [3, 7],
                                "antwort": '```json {"seiten": [{"seite": 1, "neu": true}, {"seite": 2}]} ```'}])

    def test_the_models_blank_counts_only_on_a_bright_page(self):
        answer = lambda m: json.dumps({"seiten": [{"seite": 1, "neu": True}, {"seite": 2, "leer": True}]})
        docs, weg = scan.trennen(inhalt([1, 2], hell=0.96), answer)
        self.assertEqual(([s.nr for s in weg], [[s.nr for s in d.seiten] for d in docs]), ([2], [[1]]))
        docs, weg = scan.trennen(inhalt([1, 2], hell=0.92), answer)
        self.assertEqual((weg, [[s.nr for s in d.seiten] for d in docs]), ([], [[1, 2]]))

    def test_broken_or_shapeless_answers_are_errors(self):
        for a in ("Ich kann das nicht.", '{"seiten": [', '{"dokumente": []}'):
            with self.assertRaises(ValueError):
                scan.trennen(inhalt([1, 2]), lambda m, a=a: a)

    def test_a_big_stack_goes_in_overlapping_windows_and_each_page_counts_once(self):
        self.assertEqual(scan.fenster(40), [(0, 40)])
        self.assertEqual(scan.fenster(60), [(0, 30), (25, 55), (50, 60)])
        calls = []

        def frage(messages):
            seiten = gesendet(messages)
            calls.append(seiten)
            self.assertEqual([int(n) for n, _ in seiten], list(range(1, len(seiten) + 1)), "each window counts from 1")
            # every window marks its own first page new, and every tenth page of the stack
            return json.dumps({"seiten": [{"seite": int(n), "neu": n == "1" or int(t.split()[1]) % 10 == 1} for n, t in seiten]})
        docs, _ = scan.trennen(inhalt(range(1, 61)), frage)
        self.assertEqual(len(calls), 3)
        self.assertEqual([d.seiten[0].nr for d in docs], [1, 11, 21, 31, 41, 51])
        self.assertEqual(sum(len(d.seiten) for d in docs), 60)

    def test_an_answer_that_leaves_pages_out_is_asked_again_once(self):
        calls = []

        def frage(messages):
            calls.append(messages)
            n = 2 if len(calls) == 1 else 4
            return json.dumps({"seiten": [{"seite": i, "neu": i in (1, 3)} for i in range(1, n + 1)]})
        docs, _ = scan.trennen(inhalt([1, 2, 3, 4]), frage)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][:3], calls[0] + [{"role": "assistant", "content": calls[1][2]["content"]}])
        self.assertIn("Seiten 3, 4 fehlen", calls[1][3]["content"])
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2], [3, 4]])

    def test_pages_still_unanswered_go_by_their_letterhead(self):
        seiten = briefe(BRIEF_1, FOLGE, BRIEF_2, "Kleingedrucktes Allgemeine Geschaeftsbedingungen")
        calls = []
        docs, _ = scan.trennen(seiten, lambda m: calls.append(m) or json.dumps({"seiten": [{"seite": 1, "neu": True}]}))
        self.assertEqual(len(calls), 2, "asked again once, then the text decides")
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2], [3, 4]])

    def test_far_fewer_starts_than_letterheads_is_asked_again_then_the_letterheads_count_too(self):
        seiten = briefe(BRIEF_1, FOLGE, BRIEF_2, BRIEF_3)
        calls = []

        def frage(messages):
            calls.append(messages)
            return json.dumps({"seiten": [{"seite": i, "neu": i == 1} for i in range(1, 5)],
                               "dokumente": [{"erste_seite": 1, "absender": "Stadtwerke Musterhausen", "titel": "Abschlag"}]})
        docs, _ = scan.trennen(seiten, frage)
        self.assertEqual(len(calls), 2)
        self.assertIn("Briefkopf", calls[1][3]["content"])
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2], [3], [4]])
        self.assertEqual(docs[0].titel, "Abschlag", "the model's details stay")

    def test_a_plausible_answer_is_asked_once_and_the_model_decides(self):
        # letterheads on 1 and 3, the model starts 1 and 2: a judgment, not an incomplete answer; page 3
        # names no date or number to tell it from page 2, so the model's run stands
        seiten = briefe(BRIEF_1, "Allgemeine Geschaeftsbedingungen", BRIEF_2, "Material Eiche")
        calls = []
        docs, _ = scan.trennen(seiten, lambda m: calls.append(m) or json.dumps(
            {"seiten": [{"seite": i, "neu": i in (1, 2)} for i in range(1, 5)]}))
        self.assertEqual(len(calls), 1)
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1], [2, 3, 4]])

    def test_a_letterhead_is_an_address_with_a_date_or_a_number_a_page_two_never(self):
        self.assertEqual(scan.briefkopf(BRIEF_1), 1)
        self.assertEqual(scan.briefkopf(BRIEF_2), 1)
        self.assertEqual(scan.briefkopf(BRIEF_3), 1)
        self.assertEqual(scan.briefkopf(FOLGE), -1)
        self.assertEqual(scan.briefkopf(BRIEF_1 + "\nSeite 2 von 3"), -1)
        self.assertEqual(scan.briefkopf("Familie Beispiel\nMusterweg 1\n12345 Musterstadt\nViele Gruesse"), 0, "an address alone is no letterhead")
        self.assertEqual(scan.briefkopf("Rechnung Nr. 4711 vom 01.02.2024 Betrag"), 0, "nor a number without an address")
        self.assertEqual(scan.briefkopf(""), 0)

    def test_one_sender_with_four_invoices_is_four_documents_whatever_the_model_says(self):
        # #808 redo: the model named each page's own invoice in its grund, and still called it Fortsetzung
        seiten = briefe(*[RECHNUNG % (jahr, jahr % 100, jahr) for jahr in (2018, 2020, 2021, 2023)])
        alles_eins = lambda m: json.dumps({"seiten": [{"seite": i, "neu": i == 1} for i in range(1, 5)]})
        docs, _ = scan.trennen(seiten, alles_eins)
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1], [2], [3], [4]])
        # the letterhead decides, not only the second ask's fallback
        docs, _ = scan.laeufe(seiten, {s.nr: (s.nr == 1, False, "") for s in seiten}, {})
        self.assertEqual(len(docs), 4)

    def test_a_page_two_before_its_page_one_goes_to_its_own_document(self):
        # dokumente#2, the box 2026-10-27: OS-Solar's sheet two lay before sheet one, behind Beckers'
        # invoice; its „Seite 2“ joined Beckers, and the real first page then shared its date and
        # did not start a document either. The page two waits for its document and goes after page one.
        beckers = ("Christian Beckers Gartengestaltung\nFamilie Beispiel\nMusterweg 1\n12345 Musterstadt\n"
                   "Rechnung Nr. 20220922 vom 02.11.2022\nPflasterarbeiten")
        beckers_2 = "[Rechnung 20220922]\nPos Menge Einh. Leistung\nNettosumme EUR 2.553,82\nRechnungsbetrag EUR 3.039,05"
        solar_2 = ("Seite 2 OS - Solar GmbH * Wiesenstr. 1 * 49191 Belm\nRechnung - Nr. RE - 2023 -2390 13.01.2023\n"
                   "Rechnungsbetrag 16.590,00 €\nabzgl. Anzahlungs- RG 2022-2355")
        solar_1 = ("OS - Solar GmbH * Wiesenstr. 1 * 49191 Belm\nHerr Michael Beispiel\nMusterweg 1\n12345 Musterstadt\n"
                   "Rechnung-Nr: RE-2023-2390 Datum 13.01.2023\nPhotovoltaikanlage")
        seiten = briefe(beckers, beckers_2, solar_2, solar_1)
        flags = {1: (True, False, ""), 2: (False, False, ""), 3: (True, False, ""), 4: (False, False, "")}
        docs, _ = scan.laeufe(seiten, flags, {})
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2], [4, 3]])

    def test_the_redo_on_the_box_beckers_then_os_solar_named(self):
        # dokumente#2, the redo 2026-10-27 23:27: page 32 (one word, 93 %) the model called blank but
        # it was kept and started a document; OS-Solar's page two followed it, its page one too, and the
        # model's name for OS-Solar (on its page two) was lost: „Dokument“ with [32, 33, 35]
        beckers = ("Christian Beckers Gartengestaltung\nFamilie Beispiel\nMusterweg 1\n12345 Musterstadt\n"
                   "Rechnung Nr. 20220922 vom 02.11.2022\nPflasterarbeiten")
        beckers_2 = "[Rechnung 20220922]\nPos Menge Einh. Leistung\nNettosumme EUR 2.553,82\nRechnungsbetrag EUR 3.039,05"
        stempel = "NER 6.70."
        solar_2 = ("Seite 2 OS - Solar GmbH * Wiesenstr. 1 * 49191 Belm\nRechnung - Nr. RE - 2023 -2390 13.01.2023\n"
                   "Rechnungsbetrag 16.590,00 €\nabzgl. Anzahlungs- RG 2022-2355")
        solar_1 = ("OS - Solar GmbH * Wiesenstr. 1 * 49191 Belm\nHerr Michael Beispiel\nMusterweg 1\n12345 Musterstadt\n"
                   "Rechnung-Nr: RE-2023-2390 Datum 13.01.2023\nPhotovoltaikanlage")
        seiten = briefe(beckers, beckers_2, stempel, solar_2, solar_1)
        seiten[2].hell, seiten[2].woerter = 0.93, 1
        flags = {1: (True, False, "Beckers"), 2: (False, False, "Beckers"), 3: (True, True, ""), 4: (True, False, "OS - Solar GmbH"), 5: (False, False, "OS - Solar GmbH")}
        meta = {1: {"art": "Rechnung", "absender": "Christian Beckers Gartengestaltung", "titel": "Rechnung Pflasterarbeiten"},
                4: {"art": "Rechnung", "absender": "OS - Solar GmbH", "datum": "2023-01-13", "titel": "Abschlussrechnung PV-Anlage"}}
        docs, leer = scan.laeufe(seiten, flags, meta)
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2], [5, 4]])
        self.assertEqual([s.nr for s in leer], [3])
        self.assertEqual((docs[1].absender, docs[1].titel), ("OS - Solar GmbH", "Abschlussrechnung PV-Anlage"))

    def test_the_stack_of_2026_10_27_splits_the_same_whatever_the_model_answered(self):
        # dokumente#2: stack 2026-10-27T19-32-41 on the box, split three times with three different
        # model answers (2, 1 and 4 Krapp documents; OS-Solar into Beckers twice). The fixture is the
        # pages as the rules read them, the household's data replaced (same rules, same outcome, checked
        # when it was made), and the three answers as they came. The owner's split: Krapp's delivery
        # note is one document over four sheets, OS-Solar its own with page one first.
        with open(os.path.join(os.path.dirname(__file__), "fixtures", "stapel-2026-10-27.json"), encoding="utf-8") as f:
            fx = json.load(f)
        erwartet = [[1, 2, 3, 4, 5, 6], [7], [9], [11], [13, 14, 15, 16], [17, 18, 19, 20, 21, 22, 23, 24], [25], [27], [29, 31], [35, 33]]
        for i, lauf in enumerate(fx["laeufe"], 1):
            seiten = [scan.Seite(nr=n, bild="", hell=fx["seiten"][str(n)]["hell"], woerter=fx["seiten"][str(n)]["woerter"],
                                 text=fx["seiten"][str(n)]["text"]) for n in lauf["seiten"]]
            docs, _ = scan.trennen(seiten, lambda m, a=lauf["antwort"]: a)
            self.assertEqual([[s.nr for s in d.seiten] for d in docs], erwartet, "run %d" % i)
            self.assertTrue(docs[-1].titel and docs[-1].absender, "OS-Solar named, run %d" % i)

    def test_a_page_two_nobody_claims_goes_back_where_it_came(self):
        fremd = "Seite 2\nAufstellung vom 05.05.2019\nPosten"
        seiten = briefe(RECHNUNG % (2021, 21, 2021), fremd, "Anlage\nweitere Posten")
        docs, _ = scan.laeufe(seiten, {1: (True, False, ""), 2: (False, False, ""), 3: (False, False, "")}, {})
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2, 3]], "nothing lost, nothing moved")

    def test_a_three_page_offer_stays_one_even_where_the_model_starts_its_page_two(self):
        seiten = briefe(ANGEBOT_1, ANGEBOT_2, "Arbeitszeiten\nNach Aufwand\nZwischensumme\nGesamtbetrag")
        calls = []
        docs, _ = scan.trennen(seiten, lambda m: calls.append(m) or json.dumps(
            {"seiten": [{"seite": 1, "neu": True}, {"seite": 2, "neu": True}, {"seite": 3}]}))
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2, 3]])
        self.assertEqual(len(calls), 1)

    def test_a_page_two_with_its_letterhead_and_the_same_number_continues(self):
        zwei = RECHNUNG % (2021, 21, 2021) + "\nZwischensumme Gesamtbetrag"
        seiten = briefe(RECHNUNG % (2021, 21, 2021), zwei)
        docs, _ = scan.laeufe(seiten, {1: (True, False, ""), 2: (False, False, "")}, {})
        self.assertEqual(len(docs), 1)

    def test_a_cover_letter_naming_its_attachments_stays_its_own_document(self):
        anschreiben = ("Bezirksschornsteinfeger Rauch\nFamilie Beispiel\nMusterweg 1\n12345 Musterstadt\n"
                       "Datum: 20.06.2024\nSehr geehrte Familie Beispiel, anbei die Unterlagen.\nAnlagen: Rechnung, Bescheid")
        seiten = briefe(anschreiben, RECHNUNG % (2023, 23, 2023), BESCHEID)
        docs, _ = scan.trennen(seiten, lambda m: json.dumps({"seiten": [{"seite": i, "neu": i == 1, "grund": "Anlage"} for i in range(1, 4)]}))
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1], [2], [3]])

    def test_the_prompt_says_one_sender_writes_many_documents(self):
        self.assertIn("Derselbe Absender", scan.ANWEISUNG)
        self.assertIn("eigenem Datum", scan.ANWEISUNG)
        self.assertNotIn("Anlage, AGB", scan.ANWEISUNG, "an attachment with its own letterhead is no page of the letter")

    def test_a_document_is_known_by_its_numbers_then_its_dates(self):
        self.assertEqual(scan.kennung(RECHNUNG % (2021, 21, 2021)), ({(2, 7, 21)}, {"77/21/1"}, {"rech"}))
        self.assertEqual(scan.kennung(BESCHEID)[1:], ({"4711-3-1"}, {"bescheid"}))
        self.assertEqual(scan.kennung("Kunden-Nr.: 10886 Objektnummer 5"), (set(), set(), set()), "a customer number is on every invoice")
        # an invoice whose number the OCR set apart from its label, after a notice of the same day
        rechnung = "Familie Beispiel\n12345 Musterstadt\nDatum:\nRech.-Nr.:\n11.08.2020\n77/20/5"
        self.assertTrue(scan.anders(scan.kennung(rechnung), scan.kennung(BESCHEID)))
        self.assertFalse(scan.anders(scan.kennung(rechnung), scan.kennung(rechnung)))
        self.assertEqual(scan.briefkopf("Familie Beispiel\n12345 Musterstadt\nDatum: 01.02.2024\nsiehe Seite 2"), 1, "a reference is no page two")

    ANTRAG = [
        "Muster Versicherung AG\nAntrag Kfz-Versicherung\nHerrn Max Beispiel\nMusterweg 1\n12345 Musterstadt\nAntragsnummer: 70012345\nDatum: 02.03.2024\nSeite 1 von 4",
        "Muster Versicherung AG\nFahrzeugdaten\nErstzulassung 11.05.2019\nSeite 2 von 4",
        "Muster Versicherung AG\nHerrn Max Beispiel\n12345 Musterstadt\nSEPA-Lastschriftmandat\nDatum: 05.03.2024\nSeite 3 von 4",
        "Muster Versicherung AG\nEinwilligung und Unterschrift\nOrt, Datum 06.03.2024\nSeite 4 von 4"]

    def test_a_form_whose_pages_count_on_stays_one_though_the_model_starts_each_and_their_dates_differ(self):
        jede = lambda m: json.dumps({"seiten": [{"seite": int(n), "neu": True, "absender": "Muster Versicherung AG"} for n, _ in gesendet(m)]})
        docs, _ = scan.trennen(briefe(*self.ANTRAG, RECHNUNG % (2021, 21, 2021)), jede)
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2, 3, 4], [5]])

    def test_counting_on_needs_the_same_total_the_next_number_and_the_page_right_before(self):
        for davor, seite in (("Seite 1 von 4", "Seite 2 von 5"), ("Seite 1 von 4", "Seite 3 von 4"), ("Seite 1 von 4", "Seite 1 von 4"), ("", "Seite 2 von 4")):
            self.assertFalse(scan.zaehlt_weiter(davor, seite), (davor, seite))
        self.assertTrue(scan.zaehlt_weiter("Blatt 1/2", "Blatt 2/2"))
        # another sender's page two right behind a page one: two documents that lost a page each, not one
        docs, _ = scan.laeufe(briefe("Klinik Seeblick\nBefund\nSeite 1 von 2", "Klinikum Nord\nBericht\nSeite 2 von 2"),
                              {1: (True, False, "Klinik Seeblick"), 2: (True, False, "Klinikum Nord")}, {})
        self.assertEqual(len(docs), 2)

    def test_an_application_s_number_holds_its_pages_but_not_the_insurer_s_later_letter(self):
        antrag = "Muster Versicherung AG\nHerrn Max Beispiel\n12345 Musterstadt\nAntragsnummer: 70012345\nDatum: 02.03.2024\nAntrag"
        beratung = "Beratungsprotokoll\nzur Antragsnummer 70012345\nWunsch: Vollkasko"
        antwort_ = "Muster Versicherung AG\nHerrn Max Beispiel\n12345 Musterstadt\nDatum: 20.03.2024\nIhr Antrag Nr. 70012345\nVielen Dank"
        docs, _ = scan.laeufe(briefe(antrag, beratung, antwort_), {n: (True, False, "Muster Versicherung AG") for n in (1, 2, 3)}, {})
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2], [3]])

    def test_unknown_is_no_other_sender_and_an_enclosed_page_stays_with_its_document(self):
        antrag = "Muster Versicherung AG\nHerrn Max Beispiel\n12345 Musterstadt\nDatum: 02.03.2024\nAntrag auf Kfz-Versicherung"
        auswertung = "Beigelegte Auswertung\nFahrleistung 12000\nerstellt am 28.02.2024"
        anlage = "Anlage 2\nVerschiedene Daten\nTypklasse 17"
        flags = {1: (True, False, "Muster Versicherung AG"), 2: (True, False, "Unbekannt"), 3: (True, False, "")}
        docs, _ = scan.laeufe(briefe(antrag, auswertung, anlage), flags, {})
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1, 2, 3]])
        # not: an enclosed letter of its own, another sender's page, a letter that lists its enclosures
        for zwei, wer in ((RECHNUNG % (2023, 23, 2023), "Bezirksschornsteinfeger Rauch"), ("Anlage 1\nTabelle", "Klinikum Nord"), ("Guten Tag\nAnlagen: Rechnung", "")):
            docs, _ = scan.laeufe(briefe(antrag, zwei), {1: flags[1], 2: (True, False, wer)}, {})
            self.assertEqual(len(docs), 2, zwei)

    def test_a_title_a_person_would_search_for(self):
        def titel(absender, titel_, *seiten, art=""):
            d = scan.Dokument(seiten=briefe(*seiten), absender=absender, titel=titel_, art=art)
            scan.sprechend(d)
            return scan.dateiname(d), d.unklar
        kfz = "Antrag zur Kfz-Versicherung\nIhre Kfz-Versicherung im Überblick"
        self.assertEqual(titel("Muster Versicherung", "Erklärung VN 4711", kfz), ("Muster Versicherung - Kfz-Versicherung Erklärung VN 4711", False))
        self.assertEqual(titel("Muster Versicherung", "Kfz-Versicherung Antrag", kfz), ("Muster Versicherung - Kfz-Versicherung Antrag", False))
        self.assertEqual(titel("Muster Versicherung", "Verschiedene Daten zum Vertrag", "Kraftfahrtversicherung", "Kraftfahrt-Versicherung", art="Antrag"),
                         ("Muster Versicherung - Kfz-Versicherung Antrag", False))
        self.assertEqual(titel("Unbekannt", "Verschiedene Daten 03/2024", "Text"), ("Dokument", True))
        self.assertEqual(titel("Tischlerei Holzwurm", "Rechnung Treppe", "Haftpflichtversicherung: Muster\nHaftpflichtversicherung Nr. 5"),
                         ("Tischlerei Holzwurm - Rechnung Treppe", False), "a craftsman's own insurance is not what his invoice is about")
        for gut in ("Rechnung Schornsteinfeger 2023", "Dokumentenmappe Hauskauf", "Anlage KAP 2023 zur Steuer"):
            self.assertIn(gut, titel("Rauch", gut, "Text")[0])
        for nichts in ("unbekannt", "Unbekannter Absender", "nicht erkennbar", "n/a", "keine Angabe", "-"):
            self.assertEqual(scan.bekannt(nichts), "", nichts)
        self.assertEqual(scan.bekannt("Nichtraucherbund"), "Nichtraucherbund")

    def test_a_page_never_joins_a_document_whose_pages_it_does_not_follow(self):
        # dokumente#12, the box 2026-10-29T18-03-48: the model's answer was right, the page-two rule made it
        # wrong: the EKG's page two went to the next report (8,6), the other hospital's page two waited and
        # landed in the X-ray report with the form's last page (14,16,26), the form went into the discharge
        # report behind its first page (27,18,20,22,24,28), two documents were lost
        seiten = [scan.Seite(nr=n, bild="", hell=0.8, text=t, woerter=40) for n, t, _, _ in REHA_18_03]
        wahr = {t: (neu, wer) for _, t, neu, wer in REHA_18_03}
        docs, _ = scan.trennen(seiten, wie_das_modell(wahr))
        self.assertEqual([[s.nr for s in d.seiten] for d in docs],
                         [[2], [4, 6], [8], [10, 12], [14], [16], [18, 20, 22, 24, 26], [27, 28]])
        for d in docs:   # reading order, one run each
            self.assertEqual([s.nr for s in d.seiten], sorted(s.nr for s in d.seiten))
        self.assertEqual([bool(d.pruefen) for d in docs], [False] * 5 + [True, False, False], "the page two alone is named to check")
        self.assertIn("Folgeseite", docs[5].pruefen)

    def test_a_page_two_of_another_sender_that_the_model_continues_starts_its_own(self):
        # a page from another document inside a report: the model names its sender, the page says it is a page two
        seiten = briefe(KLINIK % "Röntgen Thorax", "Klinikum Nord\nSeite 2 von 3\nVerlauf", "Klinik Seeblick\nAnlage Messwerte")
        flags = {1: (True, False, "Klinik Seeblick"), 2: (False, False, "Klinikum Nord"), 3: (False, False, "Klinik Seeblick")}
        docs, _ = scan.laeufe(seiten, flags, {})
        self.assertEqual([[s.nr for s in d.seiten] for d in docs], [[1], [2, 3]])

    def test_a_long_window_the_model_answers_for_one_page_only_is_asked_again_in_pieces(self):
        # dokumente#12, the box 2026-10-29T17-07-46: 47 pages of a rehab file, the second window (25 pages)
        # answered for its first page twice; the rest went by the letterhead and 28 sheets became one
        # document. Here: one-page lab reports of one sender, a three-page report among them.
        texte = ["Gemeinschaftslabor Befund %d\nMesswerte Tabelle" % i for i in range(1, 48)]
        texte[30], texte[31] = "Gemeinschaftslabor Bericht\nSeite 2 von 3", "Gemeinschaftslabor Bericht\nSeite 3 von 3"
        wahr = {t: (not t.endswith("von 3"), "Gemeinschaftslabor") for t in texte}
        seiten = [scan.Seite(nr=n, bild="", hell=0.8, text=t, woerter=40) for n, t in enumerate(texte, 1)]
        gefragt = []

        def frage(messages):
            gefragt.append(len(gesendet(messages)))
            return wie_das_modell(wahr, lambda sent: len(sent) == 22)(messages)
        roh = []
        docs, _ = scan.trennen(seiten, frage, roh)
        self.assertEqual(gefragt[:3], [30, 22, 22], "the window, then the second window and its second ask")
        self.assertTrue(all(n <= scan.KLEIN + 1 for n in gefragt[3:]) and len(gefragt) > 3, gefragt)
        self.assertEqual(len(docs), 45)
        self.assertEqual([s.nr for s in docs[29].seiten], [30, 31, 32])
        self.assertEqual([d.pruefen for d in docs], [""] * 45, "every page answered: nothing to check")
        self.assertTrue(any(r["versuch"] >= 3 for r in roh), "the pieces' answers are kept too")

    def test_pages_the_model_never_answers_for_are_named_for_the_person_to_check(self):
        texte = ["Gemeinschaftslabor Befund %d\nMesswerte Tabelle" % i for i in range(1, 48)]
        seiten = [scan.Seite(nr=n, bild="", hell=0.8, text=t, woerter=40) for n, t in enumerate(texte, 1)]
        wahr = {t: (True, "Gemeinschaftslabor") for t in texte}
        docs, _ = scan.trennen(seiten, wie_das_modell(wahr, lambda sent: len(sent) != 30))
        # the first window decides pages 1-28, the second from its fourth page (29) on: unanswered, page 28's
        self.assertEqual([s.nr for s in docs[-1].seiten], list(range(28, 48)))
        self.assertEqual([d.pruefen for d in docs[:27]], [""] * 27)
        self.assertEqual(docs[-1].pruefen, "das Modell hat für 19 Seiten nicht geantwortet")

    def test_a_long_document_whose_pages_hardly_say_they_go_on_is_doubtful(self):
        lang = scan.Dokument(seiten=briefe(*["Befund %d" % i for i in range(6)]))
        self.assertIn("6 Seiten", scan.zweifel(lang))
        folge = scan.Dokument(seiten=briefe("Befund", *["Seite %d von 6" % i for i in range(2, 7)]))
        self.assertEqual(scan.zweifel(folge), "")
        self.assertEqual(scan.zweifel(scan.Dokument(seiten=briefe(*["Befund"] * 5))), "", "five pages are not long")

    def test_names_are_paperless_titles_and_never_collide(self):
        self.assertEqual(scan.dateiname(scan.Dokument([], absender="Mosel", datum="2023-05-01", titel="Rechnung")), "2023-05-01 Mosel - Rechnung")
        self.assertEqual(scan.dateiname(scan.Dokument([], absender="A/B: C", datum="1.5.23", titel="")), "A B C - Dokument")
        self.assertEqual(scan.dateiname(scan.Dokument([], absender="Skandia", datum="2007-12", titel="Wertmitteilung")),
                         "2007-12 Skandia - Wertmitteilung", "only „Dezember 2007“: the month")
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "X.pdf"), "w").close()
            vergeben = set()
            self.assertEqual([scan.frei(d, "X", vergeben) for _ in range(2)], ["X (2).pdf", "X (3).pdf"])

    def test_filing_is_whole_or_not_at_all(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = scan.Config(consume=d, tag="Stapel", owner=(os.getuid(), os.getgid()))
            pdf = os.path.join(d, "quelle.pdf")
            with open(pdf, "wb") as f:
                f.write(b"%PDF-1.4 x")
            scan.ablegen(cfg, pdf, "2023-05-01 Mosel - Rechnung.pdf")
            self.assertEqual(os.listdir(os.path.join(d, "Stapel")), ["2023-05-01 Mosel - Rechnung.pdf"])


FAKE_SCANIMAGE = textwrap.dedent("""\
    #!/usr/bin/env python3
    # scanimage as the WF-3540 behaves: the runs in $FAKE_RUNS, one per call
    import json, os, sys
    if os.environ.get("FAKE_ARGV"):   # every call's options, one JSON line each
        open(os.environ["FAKE_ARGV"], "a").write(json.dumps(sys.argv[1:]) + "\\n")
    if "-L" in sys.argv:   # the search: what $FAKE_LIST says is on the network
        print(os.environ.get("FAKE_LIST", ""))
        sys.exit(0)
    if "-A" in sys.argv:   # the device opened, its options read
        if os.environ.get("FAKE_A_FAILS"):
            print("scanimage: open of device %s failed: Error during device I/O" % sys.argv[sys.argv.index("-d") + 1], file=sys.stderr)
            sys.exit(1)
        print("Options specific to device ...")
        sys.exit(0)
    runs = json.load(open(os.environ["FAKE_RUNS"]))
    run, rest = runs[0], runs[1:]
    json.dump(rest, open(os.environ["FAKE_RUNS"], "w"))
    args = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
    n = int(args["batch-start"])
    for page in run["pages"]:
        open(args["batch"] % n, "wb").write(bytes.fromhex(page))
        print("Scanned page %d. (scanner status = 5)" % n, file=sys.stderr)
        n += 1
    print(run["end"], file=sys.stderr)
    print("scanimage: Batch terminated, %d pages scanned" % len(run["pages"]), file=sys.stderr)
    sys.exit(0 if "out of documents" in run["end"] else 7)
""")


def schreib(pfad, data):
    with open(pfad, "wb") as f:
        f.write(data)


def pnm(b):
    return (b"P5\n%d %d\n255\n" % (b.w, b.h) + b.data).hex()


class Dienst(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cfg = scan.Config(data=os.path.join(self.d, "data"), eingang=os.path.join(self.d, "eingang"),
                               consume=os.path.join(self.d, "consume"), scanner="epson2:net:192.0.2.7", notify="papa",
                               scanimage=os.path.join(self.d, "scanimage"), stable_s=0.2, poll_s=0, owner=(os.getuid(), os.getgid()),
                               usb_sys=os.path.join(self.d, "sys"), usb_dev=os.path.join(self.d, "dev"))
        for k in ("data", "eingang", "consume"):
            os.makedirs(os.path.join(self.d, k))
        with open(self.cfg.scanimage, "w") as f:
            f.write(FAKE_SCANIMAGE)
        os.chmod(self.cfg.scanimage, 0o755)
        self.meldungen = []
        self.alt = scan.ocr, scan.osd, scan.melde, scan.pdf_aus_bildern, scan.run, scan.tcp, scan.hole, scan.nachbarn, scan.wecken
        scan.ocr, scan.osd = fake_ocr, fake_osd
        # the LAN as the tests set it: every port answers, no neighbour, no wake
        self.zu, self.escl, self.lan, self.geweckt = {}, {}, [], []
        scan.tcp = lambda host, port, timeout: self.zu.get((host, port), "")
        scan.hole = self.hole
        scan.nachbarn = lambda: list(self.lan)
        scan.wecken = lambda ips, warte: self.geweckt.append(list(ips))
        scan.melde = lambda cfg, person, text: self.meldungen.append((person, text)) or True
        scan.pdf_aus_bildern = lambda cfg, bilder, ziel: schreib(ziel, b"%%PDF %d" % len(bilder))

    def tearDown(self):
        scan.ocr, scan.osd, scan.melde, scan.pdf_aus_bildern, scan.run, scan.tcp, scan.hole, scan.nachbarn, scan.wecken = self.alt
        for k in ("FAKE_RUNS", "FAKE_LIST", "FAKE_A_FAILS", "FAKE_ARGV"):
            os.environ.pop(k, None)

    def hole(self, url, timeout):
        if url not in self.escl:
            raise OSError("[Errno 111] Connection refused")
        return self.escl[url]

    def runs(self, *runs):
        p = os.path.join(self.d, "runs.json")
        with open(p, "w") as f:
            json.dump([{"pages": [pnm(b) for b in r[0]], "end": r[1]} for r in runs], f)
        os.environ["FAKE_RUNS"] = p

    def auftrag(self, dienst, aktion, **mehr):
        with open(os.path.join(self.cfg.data, "auftrag", "%d.json" % time.time_ns()), "w") as f:
            json.dump({"aktion": aktion, "von": "haus", **mehr}, f)
        dienst.tick()

    def status(self):
        with open(os.path.join(self.cfg.data, "laib-status.json")) as f:
            return json.load(f)

    def abgelegt(self):
        return sorted(os.listdir(os.path.join(self.cfg.consume, "Stapel")))

    def test_a_jam_mid_stack_waits_for_the_rest_and_weiter_finishes_it(self):
        # duplex, back first: sheet 1 blank back + A1, sheet 2 show-through + A2, sheet 3 blank + B
        b1, a1, st2, a2, b3, b = leer(11), vorne(12, BRIEF_A1), durchscheinend(13), vorne(14, BRIEF_A2), leer(15), vorne(16, BRIEF_B)
        self.runs(([b1, a1, st2, a2, b3], "scanimage: sane_start: Error during device I/O"), ([b3, b], "scanimage: sane_start: Document feeder out of documents"))
        gefragt = []

        def frage(messages):
            gefragt.append(messages[1]["content"])
            return antwort([{"seite": 1, "neu": True}, {"seite": 2, "neu": False}, {"seite": 3, "neu": True}])
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, frage)
        self.auftrag(dienst, "start", person="mama")
        s = self.status()
        self.assertEqual((s["zustand"], s["blatt"]), ("wartet-auf-rest", 3), s)
        self.assertEqual(len(self.meldungen), 1)
        self.assertEqual(self.meldungen[0][0], "mama")
        self.assertIn("bei Blatt 3 abgebrochen (Scanner: sane_start: Error during device I/O)", self.meldungen[0][1])
        self.assertFalse(os.path.exists(os.path.join(self.cfg.consume, "Stapel")), "nothing filed while the stack waits")

        self.auftrag(dienst, "weiter")
        s = self.status()
        self.assertEqual(s["zustand"], "fertig", s)
        self.assertEqual(self.abgelegt(), ["2021-02-03 ASV - Abfallgebühren.pdf", "2023-05-01 Mosel - Rechnung Schornsteinfeger.pdf"])
        self.assertEqual(len(self.meldungen), 2)
        self.assertTrue(self.meldungen[1][1].startswith("Scan fertig: 2 Dokumente in Paperless (6 Seiten, 3 leer entfernt)."), self.meldungen[1][1])
        # the model saw the content pages, front first, the blanks never, numbered as sent (#808)
        self.assertEqual(__import__("re").findall(r"--- Seite (\d+) ---\n(\w+)", gefragt[0]), [("1", "Bezirksschornsteinfeger"), ("2", "Fortsetzung"), ("3", "Abfallwirtschaft")])
        self.assertNotIn("umgedreht", self.meldungen[1][1], "a stack laid as it should is not turned")
        self.assertEqual(len(s["letzte"][0]["dokumente"]), 2)
        with open(os.path.join(self.cfg.data, s["stapel"], "plan.json")) as f:
            self.assertEqual([d["seiten"] for d in json.load(f)["dokumente"]], [[1, 3], [5]])

    def test_a_face_up_stack_is_turned_so_its_documents_read_front_to_back(self):
        # #808: the fi-6130 takes paper face down; face up, every front it scans is a blank back and the
        # last sheet comes first. Stack in reading order: BRIEF_1, FOLGE (one letter), BRIEF_2.
        self.cfg.scanner, self.cfg.back_first = "fujitsu", False
        self.runs(([leer(94), vorne(95, BRIEF_2), leer(96), vorne(97, FOLGE), leer(98), vorne(99, BRIEF_1)],
                   "scanimage: sane_start: Document feeder out of documents"))
        gefragt = []

        def frage(messages):
            gefragt.append(gesendet(messages))
            return antwort([{"seite": 1, "neu": True}, {"seite": 2}, {"seite": 3, "neu": True}])
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, frage)
        self.auftrag(dienst, "start")
        self.assertEqual([t.split()[0] for _, t in gefragt[0]], ["Stadtwerke", "Fortsetzung", "Tischlerei"])
        text = self.meldungen[-1][1]
        self.assertTrue(text.startswith("Scan fertig: 2 Dokumente in Paperless (6 Seiten, 3 leer entfernt)."), text)
        self.assertIn("Der Stapel lag mit der Schrift nach oben; die Reihenfolge ist umgedreht.", text)
        ordner = os.path.join(self.cfg.data, self.status()["stapel"])
        with open(os.path.join(ordner, "plan.json")) as f:
            plan = json.load(f)
        self.assertEqual([d["seiten"] for d in plan["dokumente"]], [[1, 3], [5]])
        self.assertTrue(plan["umgedreht"])
        # the model's answer kept beside the plan (#808)
        with open(os.path.join(ordner, "modell-1.json")) as f:
            roh = json.load(f)
        self.assertEqual((roh["seiten"], roh["antwort"]), ([1, 3, 5], antwort([{"seite": 1, "neu": True}, {"seite": 2}, {"seite": 3, "neu": True}])))

    def test_a_face_up_stack_of_one_page_reports_keeps_each_in_reading_order(self):
        # dokumente#12: face up on the fi-6130, single-sided sheets and the last one printed on both sides;
        # after the turn every document is a run of pages in reading order, the other hospital's page two
        # its own, never inside the report before it
        self.cfg.scanner, self.cfg.back_first = "fujitsu", False
        a1, b1 = KLINIK % "Kapillarblutgas Patientenbericht", KLINIK % "Ruhe-EKG Befund\nSeite 1 von 2"
        b2 = "Klinik Seeblick\nRuhe-EKG Befund\nSeite 2 von 2\nMessung vom 13.02.2024 Sinusrhythmus"
        c = "Klinikum Nord Notaufnahme\nBehandlungsbericht vom 19.11.2023\nSeite 2 von 3\nVerlauf in der Notaufnahme"
        d1 = "Deutsche Rentenversicherung\nReha-Nachsorge Formular G4802\nSeite 1 von 2\nAngaben zur Person"
        d2 = "Deutsche Rentenversicherung\nReha-Nachsorge G4802\nSeite 2 von 2\nEmpfehlungen am 05.03.2024"
        e1 = "Deutsche Rentenversicherung\nHerrn Max Beispiel\nMusterweg 1\n12345 Musterstadt\nDatum: 01.03.2024\nÄrztlicher Entlassungsbericht"
        e2 = "Ärztlicher Entlassungsbericht\nSeite 2\nDiagnosen und Verlauf"
        # the last sheet first, each sheet's down side first: the double-sided one's back, then its front
        self.runs(([vorne(201, e2), vorne(202, e1), leer(203), vorne(204, d2), leer(205), vorne(206, d1), leer(207), vorne(208, c),
                    leer(209), vorne(210, b2), leer(211), vorne(212, b1), leer(213), vorne(214, a1)],
                   "scanimage: sane_start: Document feeder out of documents"))
        wahr = {a1: (True, "Klinik Seeblick"), b1: (True, "Klinik Seeblick"), b2: (False, "Klinik Seeblick"), c: (True, "Klinikum Nord"),
                d1: (True, "Deutsche Rentenversicherung"), d2: (False, "Deutsche Rentenversicherung"),
                e1: (True, "Deutsche Rentenversicherung"), e2: (False, "Deutsche Rentenversicherung")}
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, wie_das_modell(wahr))
        self.auftrag(dienst, "start")
        self.assertIn("die Reihenfolge ist umgedreht", self.meldungen[-1][1])
        with open(os.path.join(self.cfg.data, self.status()["letzte"][0]["stapel"], "plan.json")) as f:
            plan = json.load(f)
        self.assertEqual([d["seiten"] for d in plan["dokumente"]], [[1], [3, 5], [7], [9, 11], [13, 14]])

    def test_a_split_the_model_left_pages_out_of_says_which_documents_to_check(self):
        # dokumente#12: the person is told which documents to look at rather than finding out in Paperless
        self.runs(([leer(221), vorne(222, BRIEF_1), leer(223), vorne(224, "Anlage Messwerte Tabelle"), leer(225), vorne(226, "Anlage weitere Werte")],
                   "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, lambda m: json.dumps(
            {"seiten": [{"seite": 1, "neu": True}], "dokumente": [{"erste_seite": 1, "absender": "Stadtwerke", "titel": "Abschlag"}]}))
        self.auftrag(dienst, "start")
        text = self.meldungen[-1][1]
        self.assertIn("Bitte ansehen, ob richtig getrennt", text)
        self.assertIn("Das Dokument: das Modell hat für 2 Seiten nicht geantwortet", text)
        self.assertEqual(self.status()["letzte"][0]["dokumente"][0]["pruefen"], "das Modell hat für 2 Seiten nicht geantwortet")
        with open(os.path.join(self.cfg.data, self.status()["letzte"][0]["stapel"], "plan.json")) as f:
            self.assertEqual(json.load(f)["dokumente"][0]["pruefen"], "das Modell hat für 2 Seiten nicht geantwortet")

    def test_verwerfen_files_nothing_and_says_so_once(self):
        self.runs(([leer(21), vorne(22, BRIEF_A1), leer(23)], "scanimage: sane_start: Document feeder jammed"))
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "start")
        self.assertEqual(self.status()["blatt"], 2)
        self.auftrag(dienst, "verwerfen")
        self.assertEqual(self.status()["zustand"], "bereit")
        self.assertEqual([p for p, _ in self.meldungen], ["papa", "papa"])
        self.assertIn("nichts abgelegt", self.meldungen[1][1])
        self.assertFalse(os.path.exists(os.path.join(self.cfg.consume, "Stapel")))

    def test_a_model_that_fails_files_the_stack_unsorted(self):
        self.runs(([leer(31), vorne(32, BRIEF_A1), leer(33), vorne(34, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage=None, v=dienst.verarbeiten: v(stapel, lambda m: "kaputt {")
        self.auftrag(dienst, "start")
        self.assertEqual(self.abgelegt(), ["Stapel unsortiert.pdf"])
        self.assertIn("Stapel unsortiert", self.meldungen[-1][1])
        self.assertEqual(len(self.meldungen), 1)

    def test_a_pdf_in_the_inbox_is_filed_once_it_stops_growing(self):
        TEXTE_PDF = {1: BRIEF_A1 + " " + BRIEF_A1, 2: "", 3: BRIEF_B + " " + BRIEF_B}
        seiten_bilder = {1: seite(140, 41), 2: leer(42), 3: seite(140, 43)}
        calls = []

        def fake_run(cmd, timeout=600):
            calls.append(cmd[0])
            out = ""
            if cmd[0] == "pdftoppm":
                for n, b in seiten_bilder.items():
                    scan.schreib_pnm(b, "%s-%d.pgm" % (cmd[-1], n))
            elif cmd[0] == "pdftotext":
                out = TEXTE_PDF[int(cmd[2])]
            elif cmd[0] == "qpdf" and "--empty" in cmd:
                schreib(cmd[-1], ("%PDF pages " + cmd[4]).encode())
            return scan.subprocess.CompletedProcess(cmd, 0, out, "")
        scan.run = fake_run
        os.makedirs(os.path.join(self.cfg.eingang, "mama"))
        pdf = os.path.join(self.cfg.eingang, "mama", "Scan_0001.pdf")
        with open(pdf, "wb") as f:
            f.write(b"%PDF-1.7 half")
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage=None, v=dienst.verarbeiten: v(stapel, lambda m: antwort([{"seite": 1, "neu": True}, {"seite": 2, "neu": True}], zweite=2))
        dienst.tick()
        time.sleep(0.1)
        with open(pdf, "ab") as f:
            f.write(b" grows")   # the scanner still writing
        dienst.tick()
        time.sleep(0.1)
        dienst.tick()
        self.assertTrue(os.path.exists(pdf), "a file still growing was taken")
        time.sleep(0.25)
        dienst.tick()
        self.assertFalse(os.path.exists(pdf), "the inbox keeps the file")
        self.assertEqual(self.abgelegt(), ["2021-02-03 ASV - Abfallgebühren.pdf", "2023-05-01 Mosel - Rechnung Schornsteinfeger.pdf"])
        with open(os.path.join(self.cfg.consume, "Stapel", "2021-02-03 ASV - Abfallgebühren.pdf")) as f:
            self.assertEqual(f.read(), "%PDF pages 3", "the original's own page, not a re-render")
        self.assertNotIn("tesseract", calls)
        self.assertEqual(len(self.meldungen), 1)
        self.assertEqual(self.meldungen[0][0], "mama")
        self.assertTrue(self.meldungen[0][1].startswith("Scan fertig: 2 Dokumente in Paperless (3 Seiten, 1 leer entfernt)."), self.meldungen[0][1])
        st = self.status()
        self.assertTrue(os.path.exists(os.path.join(self.cfg.data, st["stapel"], "original.pdf")))

    def test_a_restart_mid_stack_ends_it_with_fehler_and_what_is_filed(self):
        dienst = scan.Dienst(self.cfg)
        stapel = dienst.neuer_stapel("scanner", "mama")
        stapel.abgelegt = ["2023-05-01 Mosel - Rechnung.pdf"]
        dienst.speichern(stapel)
        dienst.zustand("legt-ab", "legt 2 Dokumente ab", stapel)
        scan.Dienst(self.cfg)
        s = self.status()
        self.assertEqual(s["zustand"], "fehler")
        self.assertEqual(s["findings"][0]["fix"], "laib scan redo --stapel " + stapel.zeit)
        self.assertEqual(len(self.meldungen), 1)
        self.assertIn("Schon in Paperless: 1 Dokumente", self.meldungen[0][1])

    def test_a_waiting_stack_waits_on_after_a_restart_and_is_dropped_after_a_day(self):
        self.runs(([leer(51), vorne(52, BRIEF_A1)], "scanimage: sane_start: Error during device I/O"))
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "start")
        jetzt = [time.time()]
        wieder = scan.Dienst(self.cfg, now=lambda: jetzt[0])
        self.assertEqual(self.status()["zustand"], "wartet-auf-rest")
        jetzt[0] += 1801
        wieder.tick()
        self.assertTrue(self.meldungen[-1][1].startswith("Erinnerung:"))
        jetzt[0] += 86400
        wieder.tick()
        self.assertEqual(self.status()["zustand"], "bereit")
        self.assertIn("einen Tag", self.meldungen[-1][1])
        self.assertEqual(len(self.meldungen), 3)


    def test_the_search_lists_the_networks_scanners_and_keeps_them_through_a_stack(self):
        os.environ["FAKE_LIST"] = ("device `epson2:net:192.0.2.7' is a Epson PID 0899 flatbed scanner\n"
                                   "device `airscan:e0:Brother ADS-4300N' is a eSCL Brother ADS-4300N ip=192.0.2.9\n"
                                   "No scanners were identified. If you were expecting something different,")
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "suchen")
        s = self.status()
        self.assertEqual(s["zustand"], "bereit")
        self.assertEqual(s["suche"]["zustand"], "fertig")
        self.assertEqual(s["suche"]["funde"], [{"geraet": "epson2:net:192.0.2.7", "name": "Epson PID 0899 flatbed scanner"},
                                               {"geraet": "airscan:e0:Brother ADS-4300N", "name": "eSCL Brother ADS-4300N ip=192.0.2.9"}])
        self.runs(([leer(61), vorne(62, BRIEF_A1)], "scanimage: sane_start: Document feeder out of documents"))
        dienst.verarbeiten = lambda stapel, frage=None, v=dienst.verarbeiten: v(stapel, lambda m: antwort([{"seite": 1, "neu": True}]))
        self.auftrag(dienst, "start")
        self.assertEqual(self.status()["zustand"], "fertig")
        self.assertEqual(len(self.status()["suche"]["funde"]), 2, "a stack wiped the search")
        self.assertEqual(len(scan.Dienst(self.cfg).suche["funde"]), 2, "a restart wiped the search")

    def test_nothing_found_says_what_to_do(self):
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "suchen")
        self.assertIn("von Hand", self.status()["suche"]["detail"])
        self.assertIn("USB", self.status()["suche"]["detail"], "a scanner on the box's USB is found too (#801)")

    def test_a_usb_scanner_is_found_under_its_backend_which_a_replug_does_not_change(self):
        # #801: SANE names the fi-6130 by its bus and device number, which change when it is switched on again
        os.environ["FAKE_LIST"] = "device `fujitsu:libusb:001:005' is a FUJITSU fi-6130dj scanner\n"
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "suchen")
        self.assertEqual(self.status()["suche"]["funde"], [{"geraet": "fujitsu", "name": "FUJITSU fi-6130dj scanner"}])
        # two of one backend: only the numbered names tell them apart
        os.environ["FAKE_LIST"] += "device `fujitsu:libusb:001:007' is a FUJITSU fi-7160 scanner\n"
        self.auftrag(dienst, "suchen")
        self.assertEqual([f["geraet"] for f in self.status()["suche"]["funde"]], ["fujitsu:libusb:001:005", "fujitsu:libusb:001:007"])

    def argv(self):
        with open(os.environ["FAKE_ARGV"]) as f:
            return [json.loads(z) for z in f]

    def test_a_fujitsu_scans_with_its_own_feeder_options(self):
        # #801: the fujitsu backend has neither --adf-mode nor --auto-eject, and fails on them
        os.environ["FAKE_ARGV"] = os.path.join(self.d, "argv")
        self.cfg.scanner, self.cfg.back_first = "fujitsu", False
        self.runs(([vorne(81, BRIEF_A1), leer(82)], "scanimage: sane_start: Document feeder out of documents"),
                  ([vorne(83, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage=None, v=dienst.verarbeiten: v(stapel, lambda m: antwort([{"seite": 1, "neu": True}]))
        self.auftrag(dienst, "start")
        self.auftrag(dienst, "probe")
        stapel, probe = [a for a in self.argv() if "--batch-start=1" in a]
        for a in (stapel, probe):
            self.assertEqual(a[:2], ["-d", "fujitsu"])
            self.assertNotIn("--adf-mode", a)
            self.assertFalse([o for o in a if o.startswith("--auto-eject")], a)
            # A4 on a backend whose page defaults to Letter: the page size before the area, or -y is cut to 279 mm
            self.assertLess(a.index("--page-height"), a.index("-y"))
            self.assertEqual(a[a.index("--page-height") + 1], "297")
        self.assertEqual(stapel[stapel.index("--source") + 1], "ADF Duplex")
        self.assertEqual(probe[probe.index("--source") + 1], "ADF Front")
        self.assertIn("--batch-count=1", probe)

    def test_an_epson_keeps_its_feeder_options(self):
        os.environ["FAKE_ARGV"] = os.path.join(self.d, "argv")
        self.runs(([vorne(84, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "probe")
        a, = [a for a in self.argv() if "--batch-start=1" in a]
        for o in (["--source", "Automatic Document Feeder"], ["--adf-mode", "Simplex"]):
            self.assertEqual(a[a.index(o[0]):a.index(o[0]) + 2], o)
        self.assertIn("--auto-eject=yes", a)
        self.assertNotIn("--page-height", a)

    def usb(self, *geraete, knoten=()):
        """the host's USB tree as sysfs shows it, and the nodes this container was given at its start"""
        for i, (bus, num) in enumerate(geraete):
            d = os.path.join(self.cfg.usb_sys, "%d-%d" % (bus, i))
            os.makedirs(d, exist_ok=True)
            schreib(os.path.join(d, "busnum"), b"%d\n" % bus)
            schreib(os.path.join(d, "devnum"), b"%d\n" % num)
        os.makedirs(os.path.join(self.cfg.usb_sys, "1-0:1.0"), exist_ok=True)   # an interface: no node of its own
        for bus, num in knoten:
            os.makedirs(os.path.join(self.cfg.usb_dev, "%03d" % bus), exist_ok=True)
            schreib(os.path.join(self.cfg.usb_dev, "%03d" % bus, "%03d" % num), b"")

    def test_a_scanner_switched_on_after_the_start_restarts_the_service_once(self):
        # #801: podman passes the USB nodes there are at the start; the fi-6130 switched on later is a new node
        self.cfg.scanner = "fujitsu"
        self.usb((1, 1), (1, 5), knoten=[(1, 1), (1, 5)])
        dienst = scan.Dienst(self.cfg)
        dienst.tick()
        self.usb((1, 1), (1, 6), knoten=[])
        auftrag = os.path.join(self.cfg.data, "auftrag", "1.json")
        schreib(auftrag, b'{"aktion": "start", "von": "haus"}')
        with self.assertRaises(SystemExit):
            dienst.tick()
        self.assertTrue(os.path.exists(auftrag), "the order waits for the restart, it is not lost")
        self.assertIn("neu eingeschaltet", self.status()["detail"])
        # after the restart the node is there still not (podman could not pass it): no restart loop
        os.unlink(auftrag)
        dienst = scan.Dienst(self.cfg)
        dienst.tick()
        dienst.tick()

    def test_without_usb_in_the_container_nothing_restarts(self):
        self.usb((1, 1), (1, 5))   # the host's tree, but no /dev/bus/usb passed in: an old unit
        scan.Dienst(self.cfg).tick()

    def test_a_usb_scanner_that_does_not_open_asks_whether_it_is_on(self):
        self.cfg.scanner = "fujitsu"
        os.environ["FAKE_A_FAILS"] = "1"
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "pruefen")
        p = self.status()["pruefung"]
        self.assertFalse(p["ok"])
        self.assertEqual(p["detail"], "Der Scanner am USB der Box meldet sich nicht – ist er an und eingesteckt?")

    def test_a_new_scanner_is_checked_at_once_and_a_dead_one_says_why(self):
        dienst = scan.Dienst(self.cfg)
        dienst.tick()
        p = self.status()["pruefung"]
        self.assertEqual((p["geraet"], p["ok"], p["detail"]), ("epson2:net:192.0.2.7", True, "Scanner antwortet"))
        os.environ["FAKE_A_FAILS"] = "1"
        dienst.tick()
        self.assertTrue(self.status()["pruefung"]["ok"], "checked once per device, not on every tick")
        self.auftrag(dienst, "pruefen")
        p = self.status()["pruefung"]
        self.assertFalse(p["ok"])
        self.assertNotIn("Error during device I/O", p["detail"], "SANE's words only in einzelheiten (#589)")
        self.assertIn("lässt sich aber nicht öffnen", p["detail"])
        self.assertIn("Error during device I/O", p["einzelheiten"])
        self.assertEqual(self.meldungen, [], "a check is no stack: no message")

    def test_a_scanner_that_is_off_is_asked_whether_it_is_on_not_shown_sanes_error(self):
        # the WF-3540 off: no answer on 1865, and SANE would say "Invalid argument" (#589)
        os.environ["FAKE_A_FAILS"] = "1"
        self.zu[("192.0.2.7", 1865)] = "timed out"
        dienst = scan.Dienst(self.cfg)
        for aktion in ("pruefen", "probe"):
            self.auftrag(dienst, aktion)
            p = self.status()["pruefung"]
            self.assertFalse(p["ok"])
            self.assertEqual(p["detail"], "Der Scanner unter 192.0.2.7 antwortet nicht – ist er an?")
            self.assertIn("192.0.2.7:1865", p["einzelheiten"])
            self.assertIn("timed out", p["einzelheiten"])
        self.assertTrue(p["probe"])
        self.assertEqual(self.meldungen, [])

    def test_a_stack_on_a_scanner_that_is_off_asks_whether_it_is_on(self):
        self.runs(([], "scanimage: open of device epson2:net:192.0.2.7 failed: Invalid argument"))
        self.zu[("192.0.2.7", 1865)] = "[Errno 113] No route to host"
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "start")
        (person, text), = self.meldungen
        self.assertIn("Der Scanner unter 192.0.2.7 antwortet nicht – ist er an?", text)
        self.assertNotIn("Invalid argument", text)
        self.assertIn("Invalid argument", self.status()["letzte"][0]["einzelheiten"])

    def test_the_search_asks_the_lans_neighbours_on_the_two_scanner_ports(self):
        # sane's own search misses the WF-3540; it answers on 1865 (#589)
        self.lan = ["192.0.2.87", "192.0.2.9", "192.0.2.50"]
        self.zu = {(ip, 1865): "Connection refused" for ip in ("192.0.2.9", "192.0.2.50")}
        self.escl["http://192.0.2.9/eSCL/ScannerCapabilities"] = (
            b'<?xml version="1.0"?><scan:ScannerCapabilities xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm">'
            b'<pwg:Version>2.6</pwg:Version><pwg:MakeAndModel>Brother ADS-4300N</pwg:MakeAndModel></scan:ScannerCapabilities>')
        self.escl["http://192.0.2.50/eSCL/ScannerCapabilities"] = b"<html>router</html>"
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "suchen")
        s = self.status()["suche"]
        self.assertEqual(self.geweckt, [["192.0.2.87", "192.0.2.9", "192.0.2.50"]], "one gentle wake first")
        self.assertEqual(s["funde"], [{"geraet": "epson2:net:192.0.2.87", "name": "Epson-Scanner unter 192.0.2.87"},
                                      {"geraet": "escl:http://192.0.2.9:80", "name": "Brother ADS-4300N"}])
        self.assertEqual(s["gefragt"], 3)
        self.assertIn("2 Scanner gefunden", s["detail"])
        # sane-airscan knows the eSCL one: its device, not a second find
        os.environ["FAKE_LIST"] = "device `airscan:e0:Brother ADS-4300N' is a eSCL Brother ADS-4300N ip=192.0.2.9\n"
        self.auftrag(dienst, "suchen")
        self.assertEqual([f["geraet"] for f in self.status()["suche"]["funde"]], ["airscan:e0:Brother ADS-4300N", "epson2:net:192.0.2.87"])

    def test_the_direct_search_stays_within_its_seconds(self):
        self.cfg.suche_s, self.cfg.scanner = 0.3, ""   # no first-tick check of a device
        self.lan = ["192.0.2.%d" % i for i in range(1, 60)]
        scan.tcp = lambda host, port, timeout: time.sleep(1) or ""
        dienst = scan.Dienst(self.cfg)
        t = time.monotonic()
        self.auftrag(dienst, "suchen")
        self.assertLess(time.monotonic() - t, 0.9, "the search waited for the slow knocks")
        self.assertEqual((self.status()["suche"]["zustand"], self.status()["suche"]["funde"]), ("fertig", []), "late is no find")

    def test_an_idle_service_looks_again_every_15_minutes_and_says_what_it_saw(self):
        # #785: the Box page read "bereit · geprüft vor 2 Tagen": the status was written on a change only
        jetzt = [1000.0]
        dienst = scan.Dienst(self.cfg, now=lambda: jetzt[0])
        dienst.tick()
        s = self.status()
        self.assertEqual(s["detail"], "bereit · Scanner unter 192.0.2.7 an")
        os.utime(os.path.join(self.cfg.data, "laib-status.json"), (0, 0))
        alt = s["at"]
        self.zu[("192.0.2.7", 1865)] = "timed out"
        jetzt[0] += 60
        dienst.tick()
        self.assertEqual(self.status()["detail"], "bereit · Scanner unter 192.0.2.7 an", "not before 15 minutes")
        jetzt[0] += 900
        dienst.letzte = [{"stapel": "x", "ende": "fertig", "at": "2026-10-23T09:05:00Z", "dokumente": [{"titel": "a"}, {"titel": "b"}]}]
        dienst.tick()
        s = self.status()
        self.assertEqual(s["detail"], "bereit · Scanner unter 192.0.2.7 aus oder nicht im Netz, der Ordner scan-eingang geht · zuletzt am 23.10.: 2 Dokumente abgelegt")
        self.assertGreaterEqual(s["at"], alt)
        self.assertEqual(self.meldungen, [], "a look is no stack: no message")

    def test_without_a_scanner_the_look_says_only_the_folder(self):
        self.cfg.scanner = ""
        dienst = scan.Dienst(self.cfg)
        dienst.tick()
        self.assertEqual(self.status()["detail"], "bereit · nur der Ordner scan-eingang, kein Scanner eingerichtet")

    def test_separators_cut_the_stack_and_the_model_only_names_the_runs(self):
        # #814, duplex, back first; reading order: A1 | separator | B, BRIEF_1 | separator (QR) | BRIEF_2.
        # B and BRIEF_1 are two letterheads, but no separator between them: one document
        sep, qr = strichcode(CODE128_PATCH_T), strichcode(QR_PATCH_T, modul=4, w=200, h=200)
        self.runs(([leer(41), vorne(42, BRIEF_A1), leer(43), sep, leer(44), vorne(45, BRIEF_B),
                    leer(46), vorne(47, BRIEF_1), leer(48), qr, leer(49), vorne(50, BRIEF_2)],
                   "scanimage: sane_start: Document feeder out of documents"))
        gefragt = []

        def frage(messages):
            gefragt.append((messages[0]["content"], gesendet(messages)))
            erste = gesendet(messages)[0][1].split()[0]
            return json.dumps({"art": "Brief", "absender": erste, "datum": "2024-01-0%d" % len(gefragt), "titel": "Titel %d" % len(gefragt)})
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, frage)
        self.auftrag(dienst, "start")
        # one question per run, never where to split, never a separator page
        self.assertEqual([[t.split()[0] for _, t in g] for _, g in gefragt],
                         [["Bezirksschornsteinfeger"], ["Abfallwirtschaft", "Stadtwerke"], ["Tischlerei"]])
        self.assertNotIn("neu", gefragt[0][0])
        self.assertEqual(self.abgelegt(), ["2024-01-01 Bezirksschornsteinfeger - Titel 1.pdf",
                                           "2024-01-02 Abfallwirtschaft - Titel 2.pdf", "2024-01-03 Tischlerei - Titel 3.pdf"])
        text = self.meldungen[-1][1]
        self.assertTrue(text.startswith("Scan fertig: 3 Dokumente in Paperless (12 Seiten, 6 leer entfernt)."), text)
        self.assertIn("\n2 Trennblätter erkannt.", text)
        ordner = os.path.join(self.cfg.data, self.status()["stapel"])
        with open(os.path.join(ordner, "plan.json")) as f:
            plan = json.load(f)
        self.assertEqual([d["seiten"] for d in plan["dokumente"]], [[1], [5, 7], [11]])
        self.assertEqual(plan["trennblaetter"], [3, 9])
        self.assertTrue(os.path.exists(os.path.join(ordner, "modell-3.json")))

    def test_a_face_up_stack_is_turned_before_its_separators_cut_it(self):
        # #808 + #814: face up on the fi-6130, the last sheet first, each print on the scanned back
        self.cfg.scanner, self.cfg.back_first = "fujitsu", False
        self.runs(([leer(51), vorne(52, BRIEF_2), leer(53), strichcode(CODE128_PATCH_T), leer(54), vorne(55, BRIEF_1)],
                   "scanimage: sane_start: Document feeder out of documents"))
        gefragt = []

        def frage(messages):
            gefragt.append(gesendet(messages)[0][1].split()[0])
            return json.dumps({"art": "Brief", "absender": gefragt[-1], "datum": "", "titel": "Brief"})
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, frage)
        self.auftrag(dienst, "start")
        self.assertEqual(gefragt, ["Stadtwerke", "Tischlerei"])
        text = self.meldungen[-1][1]
        self.assertIn("1 Trennblatt erkannt.", text)
        self.assertIn("die Reihenfolge ist umgedreht", text)
        with open(os.path.join(self.cfg.data, self.status()["stapel"], "plan.json")) as f:
            plan = json.load(f)
        self.assertEqual(([d["seiten"] for d in plan["dokumente"]], plan["trennblaetter"]), ([[1], [5]], [3]))

    def test_a_model_that_fails_keeps_the_separators_split(self):
        self.runs(([leer(61), vorne(62, BRIEF_A1), leer(63), strichcode(CODE128_PATCH_T), leer(64), vorne(65, BRIEF_B)],
                   "scanimage: sane_start: Document feeder out of documents"))
        gefragt = []

        def frage(messages):
            gefragt.append(1)
            raise RuntimeError("kein Modell eingerichtet")
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, frage)
        self.auftrag(dienst, "start")
        self.assertEqual(self.abgelegt(), ["Dokument (2).pdf", "Dokument.pdf"])
        self.assertEqual(gefragt, [1], "a model that is not there is asked once, not once per document")
        self.assertIn("kein Modell eingerichtet", self.meldungen[-1][1])
        self.assertEqual(len(self.meldungen), 1)

    # #831: the household model failing mid-split (llama restarted) is no nonsense stack

    def bis_nachholen(self, frage, antwortet):
        """a face-up stack whose split meets frage; the model's probe answers what antwortet[0] says"""
        self.cfg.scanner, self.cfg.back_first = "fujitsu", False
        self.runs(([leer(94), vorne(95, BRIEF_2), leer(96), vorne(97, FOLGE), leer(98), vorne(99, BRIEF_1)],
                   "scanimage: sane_start: Document feeder out of documents"))
        alt = scan.modell_antwortet
        scan.modell_antwortet = lambda cfg: antwortet[0]
        self.addCleanup(setattr, scan, "modell_antwortet", alt)
        jetzt = [1_000_000.0]
        dienst = scan.Dienst(self.cfg, now=lambda: jetzt[0])
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, frage_ or frage)
        self.auftrag(dienst, "start")
        return dienst, jetzt

    def test_a_model_that_drops_the_connection_files_nothing_and_splits_again_once_it_answers(self):
        import http.client
        gefragt = []

        def frage(messages):
            gefragt.append(gesendet(messages))
            if len(gefragt) == 1:
                raise http.client.RemoteDisconnected("Remote end closed connection without response")
            return antwort([{"seite": 1, "neu": True}, {"seite": 2}, {"seite": 3, "neu": True}])
        antwortet = ["Connection refused"]
        dienst, jetzt = self.bis_nachholen(frage, antwortet)
        self.assertFalse(os.path.exists(os.path.join(self.cfg.consume, "Stapel")), "nothing filed until the split is redone")
        self.assertEqual(len(self.meldungen), 1)
        text = self.meldungen[0][1]
        self.assertIn("Das Trennen wird nachgeholt, sobald das Hausmodell wieder antwortet", text)
        self.assertNotIn("Stapel unsortiert", text)
        self.assertNotIn("laib scan redo", text, "nobody has to act")
        s = self.status()
        zeit = s["stapel"]
        self.assertEqual((s["zustand"], s["letzte"][0]["ende"]), ("bereit", "nachholen"), s)
        self.assertIn("Das Trennen wird nachgeholt", s["detail"])
        self.assertEqual(s["letzte"][0]["einzelheiten"], "Remote end closed connection without response", "the raw words beside, not in the message")
        self.assertEqual([n["stapel"] for n in s["nachholen"]], [zeit])

        jetzt[0] += 3600
        dienst.tick()
        self.assertEqual(len(gefragt), 1, "the probe fails: no try spent")
        antwortet[0] = ""
        dienst.tick()
        self.assertEqual(len(gefragt), 1, "the model is asked whether it answers once a minute, not every tick")
        jetzt[0] += 60
        dienst.tick()
        self.assertEqual(len(gefragt), 2, "the model answers again: the split is redone by itself")
        self.assertEqual(self.abgelegt(), ["2021-02-03 ASV - Abfallgebühren.pdf", "2023-05-01 Mosel - Rechnung Schornsteinfeger.pdf"],
                         "the split documents, never „Stapel unsortiert“ beside them")
        self.assertEqual(len(self.meldungen), 2)
        text = self.meldungen[1][1]
        self.assertTrue(text.startswith("Scan fertig: 2 Dokumente in Paperless (6 Seiten, 3 leer entfernt)."), text)
        self.assertIn("Das Trennen ist nachgeholt.", text)
        self.assertIn("die Reihenfolge ist umgedreht", text, "the face-up turn holds on the redo")
        self.assertEqual([t.split()[0] for _, t in gefragt[1]], ["Stadtwerke", "Fortsetzung", "Tischlerei"])
        s = self.status()
        self.assertEqual([l["stapel"] for l in s["letzte"]], [zeit], "one line per stack under Letzte Stapel")
        self.assertEqual((s["letzte"][0]["ende"], s["nachholen"]), ("fertig", []))
        jetzt[0] += 86400
        dienst.tick()
        self.assertEqual(len(gefragt), 2, "done is done")

    def test_not_before_its_wait_and_three_failed_tries_file_it_unsorted_and_say_so(self):
        gefragt = []

        def frage(messages):
            gefragt.append(1)
            raise TimeoutError("timed out")
        dienst, jetzt = self.bis_nachholen(frage, [""])
        dienst.tick()
        self.assertEqual(len(gefragt), 1, "a model that answers the probe at once still waits out the back-off")
        for warte in (600, 3600, 4 * 3600):
            jetzt[0] += warte - 1
            dienst.tick()
            self.assertFalse(os.path.exists(os.path.join(self.cfg.consume, "Stapel")), "nothing filed while tries are left")
            n = len(gefragt)
            jetzt[0] += 1
            dienst.tick()
            self.assertEqual(len(gefragt), n + 1)
        self.assertEqual(len(gefragt), 4, "the first split and 3 tries")
        self.assertEqual(self.abgelegt(), ["Stapel unsortiert.pdf"])
        self.assertEqual(len(self.meldungen), 2, "the tries in between are silent")
        text = self.meldungen[-1][1]
        self.assertIn("auch nach 3 Versuchen", text)
        self.assertIn("Stapel unsortiert", text)
        self.assertIn("laib scan redo --stapel", text)
        s = self.status()
        self.assertEqual((s["nachholen"], len(s["letzte"])), ([], 1))
        jetzt[0] += 86400
        dienst.tick()
        self.assertEqual(len(gefragt), 4)

    def test_a_day_without_the_model_files_it_unsorted(self):
        dienst, jetzt = self.bis_nachholen(lambda m: (_ for _ in ()).throw(ConnectionRefusedError(111, "Connection refused")), ["Verbindung abgelehnt"])
        jetzt[0] += 86399
        dienst.tick()
        self.assertFalse(os.path.exists(os.path.join(self.cfg.consume, "Stapel")))
        jetzt[0] += 1
        dienst.tick()
        self.assertEqual(self.abgelegt(), ["Stapel unsortiert.pdf"])
        self.assertIn("einen Tag", self.meldungen[-1][1])
        self.assertEqual(len(self.meldungen), 2)

    def test_a_split_to_redo_waits_on_through_a_restart_and_a_redo_by_hand_settles_it(self):
        gefragt = []

        def frage(messages):
            gefragt.append(1)
            if len(gefragt) == 1:
                raise scan.ModellWeg("Mira hält die Grafikkarte im Modus spiel")
            return antwort([{"seite": 1, "neu": True}, {"seite": 2}, {"seite": 3, "neu": True}])
        dienst, jetzt = self.bis_nachholen(frage, ["weg"])
        zeit = self.status()["stapel"]
        wieder = scan.Dienst(self.cfg, now=lambda: jetzt[0])
        self.assertEqual([n["stapel"] for n in self.status()["nachholen"]], [zeit], "a restart keeps the stack waiting")
        wieder.verarbeiten = lambda stapel, frage_=None, v=wieder.verarbeiten: v(stapel, frage_ or frage)
        self.auftrag(wieder, "redo", stapel=zeit)
        self.assertEqual(len(self.abgelegt()), 2)
        self.assertEqual(self.status()["nachholen"], [])
        jetzt[0] += 86400
        wieder.tick()
        self.assertEqual(len(gefragt), 2, "a redo by hand ends the wait: no second filing")

    def test_a_restart_mid_redo_waits_on_instead_of_failing(self):
        dienst, jetzt = self.bis_nachholen(lambda m: (_ for _ in ()).throw(TimeoutError("timed out")), ["weg"])
        zeit = self.status()["stapel"]
        dienst.zustand("trennt", "trennt 3 Seiten", dienst.nachholen[zeit])
        scan.Dienst(self.cfg, now=lambda: jetzt[0])
        s = self.status()
        self.assertEqual((s["zustand"], [n["stapel"] for n in s["nachholen"]]), ("bereit", [zeit]), s)
        self.assertEqual(len(self.meldungen), 1, "no FEHLER for a stack that is redone anyway")

    def test_a_probe_sheet_that_is_a_separator_says_so(self):
        self.runs(([strichcode(CODE128_PATCH_T)], "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "probe")
        p = self.status()["pruefung"]
        self.assertTrue(p["ok"], p)
        self.assertEqual(p["detail"], "Probeseite: Trennblatt erkannt (PATCH T)")

    def test_a_probe_sheet_is_read_and_never_filed(self):
        self.runs(([vorne(71, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        self.auftrag(dienst, "probe")
        p = self.status()["pruefung"]
        self.assertTrue(p["ok"] and p["probe"], p)
        self.assertTrue(p["detail"].startswith("Probeseite: %d Wörter gelesen" % scan.woerter(BRIEF_B)), p["detail"])
        self.assertFalse(os.path.exists(os.path.join(self.cfg.consume, "Stapel")))
        self.assertFalse(os.path.exists(os.path.join(self.cfg.data, "probe")))
        self.assertEqual(self.meldungen, [])


class FakePaperless:
    """Paperless as far as a stack „nur für mich“ needs it: users, tags, uploads that wait to be
    consumed, documents with an owner, and its rule that only the owner (or anyone, on an unowned
    document) may give a document to someone else"""
    ICH = 7

    def __init__(self):
        self.users = {"dokumente": self.ICH, "mama": 3, "papa": 4}
        self.perms = ["view_document", "change_document", "add_document"]
        self.tags, self.docs, self.wartet, self.anfragen = {}, [], [], []
        self.papierkorb, self.ablauf = [], False   # ablauf: laib's workflow on the tag scan.PAPIERKORB
        self.weg, self.summe = False, "sha256"
        self.felder = {"Anbieter": 1, "Stapel": 2}   # laib#909 makes „Stapel“

    def anfrage(self, method, path, body=None, form=None):
        self.anfragen.append((method, path))
        if self.weg:
            raise scan.PaperlessWeg("Paperless: [Errno 111] Connection refused")
        url = __import__("urllib.parse").parse
        q = dict(url.parse_qsl(url.urlsplit(path).query))
        pfad = url.urlsplit(path).path
        if pfad == "/api/ui_settings/":
            return {"permissions": list(self.perms)}
        if pfad == "/api/users/":
            return {"results": [{"id": i, "username": n} for n, i in self.users.items() if n == q["username__iexact"].lower()]}
        if pfad == "/api/tags/" and method == "GET" and "name__iexact" not in q:
            return {"results": [{"id": i, "name": n} for n, i in self.tags.items()]}
        if pfad == "/api/tags/" and method == "GET":
            return {"results": [{"id": i, "name": n} for n, i in self.tags.items() if n.lower() == q["name__iexact"].lower()]}
        if pfad == "/api/tags/":
            self.tags[body["name"]] = 100 + len(self.tags)
            return {"id": self.tags[body["name"]], "name": body["name"]}
        if pfad == "/api/documents/post_document/":
            if "add_document" not in self.perms:
                raise scan.PaperlessWeg("Paperless: 403 bei POST /api/documents/post_document/", 403)
            teile = dict(form)
            name, inhalt = teile["document"]
            hashlib = __import__("hashlib")
            self.wartet.append({"name": name, "title": teile["title"], "tags": [int(teile["tags"])], "md5": hashlib.md5(inhalt).hexdigest(),
                                "sha256": hashlib.sha256(inhalt).hexdigest(), "owner": self.ICH, "view": []})
            return "task-%d" % len(self.wartet)
        if pfad == "/api/custom_fields/":
            return {"results": [{"id": i, "name": n} for n, i in self.felder.items() if n.lower() == q["name__iexact"].lower()]}
        if pfad.startswith("/api/documents/") and pfad != "/api/documents/":
            d = next((d for d in self.docs if d["id"] == int(pfad.split("/")[3])), None)
            if d is None:
                raise scan.PaperlessWeg("Paperless: 404 bei %s %s" % (method, pfad), 404)
            return self.eins(method, pfad, d, body)
        if pfad == "/api/documents/" and method == "GET":
            # Paperless 3 keeps the SHA-256 as `checksum`, Paperless 2 the MD5: the fake is one or the other
            return {"results": [{"id": d["id"], "owner": d["owner"]} for d in self.docs
                                if d[self.summe] == q["checksum__iexact"] and (d["owner"] in (None, self.ICH) or self.ICH in d["view"])]}
        raise AssertionError("unerwartet: %s %s" % (method, path))

    def eins(self, method, pfad, d, body):
        """one document: read, changed (its owner and rights only by its owner, or anyone while nobody's), deleted (the same)"""
        if method == "GET":
            return {**{k: d.get(k) for k in ("id", "title", "owner", "created", "correspondent", "document_type")}, "tags": list(d.get("tags") or []),
                    "custom_fields": list(d.get("custom_fields") or []),
                    "permissions": {"view": {"users": list(d.get("view") or []) + list(d.get("andere") or []), "groups": []},
                                    "change": {"users": list(d.get("andere") or []), "groups": []}}}
        verboten = d["owner"] not in (None, self.ICH)
        if verboten and (method == "DELETE" or self.ICH not in d["view"] or "owner" in body or "set_permissions" in body):
            raise scan.PaperlessWeg("Paperless: 403 bei %s %s" % (method, pfad), 403)
        if method == "DELETE" or self.ablauf and self.tags.get(scan.PAPIERKORB) in (body.get("tags") or []):
            self.docs.remove(d)
            self.papierkorb.append(d)
            return None
        d.update({k: v for k, v in body.items() if k != "set_permissions"})
        if "set_permissions" in body:
            d["view"], d["andere"] = body["set_permissions"]["view"]["users"], []
        return {"id": d["id"]}

    def stapel(self, d):
        return next((c["value"] for c in d.get("custom_fields") or [] if c["field"] == self.felder.get("Stapel")), None)

    def einlesen(self, consume=None):
        """Paperless consumes what was uploaded, and the consume folder's files for the household; a file it has already is refused"""
        hashlib = __import__("hashlib")
        for pfad in sorted(glob.glob(os.path.join(consume, "*", "*.pdf"))) if consume else []:
            with open(pfad, "rb") as f:
                inhalt = f.read()
            os.unlink(pfad)
            self.wartet.append({"name": os.path.basename(pfad), "title": os.path.basename(pfad)[:-4], "tags": [], "owner": None, "view": [],
                                "md5": hashlib.md5(inhalt).hexdigest(), "sha256": hashlib.sha256(inhalt).hexdigest()})
        for d in self.wartet:
            if not any(x["md5"] == d["md5"] for x in self.docs):
                self.docs.append({**d, "id": 1 + max((x["id"] for x in self.docs + self.papierkorb), default=0)})
        self.wartet = []


class NurFuerMich(unittest.TestCase):
    """a stack „nur für mich“ (2026-10-28): its documents become the person's, never the household's"""

    def setUp(self):
        Dienst.setUp(self)
        self.cfg.paperless_url, self.cfg.paperless_token, self.cfg.uebergabe_s = "http://paperless", "geheim", 0
        self.pl, pl = FakePaperless(), None
        pl = self.pl
        self.alt_pl = scan.Paperless

        class Fake(scan.Paperless):
            def anfrage(self_, *a, **k):
                return pl.anfrage(*a, **k)
        scan.Paperless = Fake
        # each document's own bytes: two identical PDFs would be one in Paperless
        scan.pdf_aus_bildern = lambda cfg, bilder, ziel: schreib(ziel, ("%%PDF %s" % ",".join(bilder)).encode())

    def tearDown(self):
        scan.Paperless = self.alt_pl
        Dienst.tearDown(self)

    auftrag, status, abgelegt, runs, hole = Dienst.auftrag, Dienst.status, Dienst.abgelegt, Dienst.runs, Dienst.hole

    def dienst(self):
        self.runs(([leer(61), vorne(62, BRIEF_A1), leer(63), vorne(64, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        d = scan.Dienst(self.cfg)
        d.verarbeiten = lambda stapel, frage=None, v=d.verarbeiten: v(stapel, lambda m: antwort([{"seite": 1, "neu": True}, {"seite": 2, "neu": True}], zweite=2))
        return d

    def consume(self):
        p = os.path.join(self.cfg.consume, "Stapel")
        return sorted(os.listdir(p)) if os.path.isdir(p) else []

    def test_the_documents_go_in_as_dokumentes_upload_and_become_the_persons(self):
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama", fuer="person")
        self.assertEqual(self.consume(), [], "never through the consume folder: that files for the household")
        self.assertEqual(sorted(d["title"] for d in self.pl.wartet), ["2021-02-03 ASV - Abfallgebühren", "2023-05-01 Mosel - Rechnung Schornsteinfeger"])
        self.assertEqual({d["owner"] for d in self.pl.wartet}, {FakePaperless.ICH}, "Dokumente's until Paperless filed them: no one else in the family sees them")
        self.assertEqual(self.pl.wartet[0]["tags"], [self.pl.tags["Stapel"]])
        self.assertEqual(self.meldungen, [], "said once she can open them")
        s = self.status()
        self.assertEqual((s["zustand"], s["fuer"], s["letzte"][0]["fuer"]), ("fertig", "person", "person"))
        self.assertEqual(s["uebergabe"][0]["offen"], 2)

        dienst.tick()   # Paperless still reading: nothing to give yet
        self.assertEqual(self.status()["uebergabe"][0]["offen"], 2)
        self.pl.einlesen()
        dienst.tick()
        self.assertEqual([(d["owner"], d["view"]) for d in self.pl.docs], [(3, [FakePaperless.ICH])] * 2, "mama's, Dokumente still sees them")
        self.assertEqual(len(self.meldungen), 1)
        person, text = self.meldungen[0]
        self.assertEqual(person, "mama")
        self.assertIn("2 Dokumente nur für dich in Paperless", text)
        self.assertIn("Administrator ist, sieht alle Dokumente", text)

    def test_who_else_could_see_a_document_still_can_once_it_is_the_persons(self):
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama", fuer="person")
        self.pl.einlesen()
        for d in self.pl.docs:
            d["andere"] = [9]   # the workflow gave Gesundheit view and change (gesundheit#3: records „nur für mich“ were lost to it)
        dienst.tick()
        self.assertEqual([(d["owner"], d["view"]) for d in self.pl.docs], [(3, [FakePaperless.ICH, 9])] * 2)
        self.assertEqual(self.status()["uebergabe"], [])
        self.assertEqual(len(self.meldungen), 1, "all went as the closing message said: no second one")
        zeit = self.status()["letzte"][0]["stapel"]
        self.assertEqual([self.pl.stapel(d) for d in self.pl.docs], [zeit] * 2, "dokumente#15: each carries its stack in Paperless")
        self.assertEqual(sorted(d.get("id") for d in self.status()["letzte"][0]["dokumente"]), [1, 2])

    def test_a_stack_without_the_choice_or_for_the_household_files_as_before(self):
        for fuer in ({}, {"fuer": ""}, {"fuer": "haushalt"}):   # laib-haushalt sends "" for the default
            dienst = self.dienst()
            self.auftrag(dienst, "start", person="mama", **fuer)
            self.assertEqual(self.status()["fuer"], "haushalt")
        self.assertEqual(len(self.consume()), 6)   # the later stacks' names were taken: „(2)“, „(3)“
        self.assertEqual([a for a in self.pl.anfragen if a[0] != "GET"], [], "the household's stacks only look Paperless up, never upload")

    def test_a_household_stack_s_documents_carry_their_stack_and_their_id(self):
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama")
        zeit = self.status()["letzte"][0]["stapel"]
        self.assertEqual(len(self.consume()), 2)
        self.assertEqual([d.get("id") for d in self.status()["letzte"][0]["dokumente"]], [None, None], "Paperless has not filed them yet")
        self.pl.einlesen(os.path.join(self.cfg.consume))
        dienst.tick()
        self.assertEqual([(d["owner"], self.pl.stapel(d)) for d in self.pl.docs], [(None, zeit)] * 2, "the household's, with their stack")
        self.assertEqual(sorted(d.get("id") for d in self.status()["letzte"][0]["dokumente"]), [1, 2])
        self.assertEqual(self.status()["zustand"], "fertig", "the stack's state stays")
        anzahl = len(self.pl.anfragen)
        dienst.tick()
        self.assertEqual(len(self.pl.anfragen), anzahl, "done once: Paperless is not asked again")

    def test_a_document_paperless_did_not_take_is_said_and_one_of_another_stack_keeps_its_stack(self):
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama")
        datei = sorted(glob.glob(os.path.join(self.cfg.consume, "*", "*.pdf")))[0]
        with open(datei, "rb") as f:
            summe = __import__("hashlib").sha256(f.read()).hexdigest()
        self.pl.docs.append({"id": 50, "owner": None, "view": [], "md5": "", "sha256": summe,
                             "custom_fields": [{"field": 1, "value": "Strom AG"}, {"field": 2, "value": "2020-01-01T10-00-00"}]})
        for p in glob.glob(os.path.join(self.cfg.consume, "*", "*.pdf")):
            os.unlink(p)   # the first one refused as a duplicate, the second one lost
        dienst.tick()
        self.assertEqual(self.pl.docs[0]["custom_fields"][1]["value"], "2020-01-01T10-00-00", "another stack's file keeps its stack")
        echt = dienst.now
        dienst.now = lambda: echt() + 2 * 3600
        dienst.tick()
        doks = self.status()["letzte"][0]["dokumente"]
        self.assertEqual(sorted((d.get("id") or 0, d.get("paperless") or "") for d in doks), [(0, "nicht angenommen"), (50, "")])

    def test_without_the_field_the_documents_still_get_their_id(self):
        del self.pl.felder["Stapel"]
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama")
        self.pl.einlesen(self.cfg.consume)
        dienst.tick()
        self.assertEqual(sorted(d.get("id") for d in self.status()["letzte"][0]["dokumente"]), [1, 2])
        self.assertEqual([d.get("custom_fields") for d in self.pl.docs], [None, None])

    def test_a_refused_start_leaves_its_reason_in_the_status_and_a_taken_one_says_so_before_scanning(self):
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama")
        vorher = self.status()
        self.pl.weg = True
        self.auftrag(dienst, "start", person="mama", fuer="person")
        s = self.status()
        self.assertEqual((s["auftrag"]["aktion"], s["auftrag"]["angenommen"]), ("start", False))
        self.assertIn("Paperless antwortet nicht", s["auftrag"]["grund"])
        self.assertGreaterEqual(s["auftrag"]["at"], vorher["at"])
        self.assertEqual(s["zustand"], vorher["zustand"], "the stack's state stays as it was")
        self.auftrag(dienst, "weiter", person="mama")
        self.assertEqual((self.status()["auftrag"]["aktion"], self.status()["auftrag"]["angenommen"]), ("weiter", False))
        self.pl.weg = False
        gesehen = []
        echt = dienst.scanimage
        dienst.scanimage = lambda stapel, start: (gesehen.append(self.status()), echt(stapel, start))[1]
        self.runs(([leer(71), vorne(72, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        self.auftrag(dienst, "start", person="mama")
        self.assertEqual((gesehen[0]["zustand"], gesehen[0]["auftrag"]["angenommen"]), ("scannt", True))
        self.assertEqual(scan.Dienst(self.cfg).status["auftrag"]["angenommen"], True, "kept across a restart")

    def test_it_does_not_start_when_it_could_not_keep_the_documents_private(self):
        faelle = [("weg", {}, "Paperless antwortet nicht"),
                  ("kein konto", {"person": "kind"}, "Du hast in Paperless noch kein Konto. Melde dich einmal unter https://paperless.example bei Paperless an"),
                  ("kein recht", {}, "Dokumente darf in Paperless noch nichts hochladen"),
                  ("ohne person", {"person": ""}, "braucht die Person"),
                  ("unbekannt", {"fuer": "nachbar"}, "nur „haushalt“ oder „person“")]
        self.cfg.paperless_public_url = "https://paperless.example"
        for fall, mehr, erwartet in faelle:
            self.pl.weg, self.pl.perms = fall == "weg", [] if fall == "kein recht" else ["add_document"]
            self.meldungen = []
            dienst = self.dienst()
            self.auftrag(dienst, "start", **{"person": "mama", "fuer": "person", **mehr})
            self.assertEqual(len(self.meldungen), 1, fall)
            self.assertIn(erwartet, self.meldungen[0][1], fall)
            self.assertIn("Nichts gescannt", self.meldungen[0][1], fall)
            self.assertEqual(glob_stapel(self.cfg), [], fall + ": no stack begun")
        self.cfg.paperless_token = ""
        self.meldungen = []
        self.auftrag(self.dienst(), "start", person="mama", fuer="person")
        self.assertIn("Dokumente hat keinen Zugang zu Paperless", self.meldungen[0][1])
        self.assertEqual(self.consume(), [])

    def test_paperless_away_at_filing_waits_and_the_person_hears_once_they_are_theirs(self):
        dienst = self.dienst()
        echt = dienst.privat_weiter

        def weg_beim_ablegen(stapel):
            self.pl.weg = True
            echt(stapel)
        dienst.privat_weiter = weg_beim_ablegen
        self.auftrag(dienst, "start", person="mama", fuer="person")
        dienst.privat_weiter = echt
        self.assertEqual((self.consume(), self.pl.wartet), ([], []))
        text = self.meldungen[-1][1]
        self.assertTrue(text.startswith("Scan gelesen:"), text)
        self.assertIn("Paperless antwortet gerade nicht, 2 davon sind noch nicht dort", text)
        s = self.status()
        self.assertEqual(s["letzte"][0]["ende"], "wartet")
        self.assertIn("Connection refused", s["uebergabe"][0]["grund"])
        self.assertTrue(any("nur für mama" in f["detail"] for f in s["findings"]))

        dienst = scan.Dienst(self.cfg)   # a restart in between: the wait goes on
        dienst.tick()
        self.assertEqual(self.pl.wartet, [])
        self.pl.weg = False
        dienst.tick()
        self.assertEqual(len(self.pl.wartet), 2)
        self.pl.einlesen()
        dienst.tick()
        self.assertEqual({d["owner"] for d in self.pl.docs}, {3})
        self.assertEqual(len(self.meldungen), 2)
        self.assertIn("ist jetzt in Paperless", self.meldungen[-1][1])
        self.assertEqual(self.meldungen[-1][1].count("gehört jetzt dir"), 2)

    def test_a_file_paperless_has_already_is_said_and_left_as_it_was(self):
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama", fuer="person")
        erstes = self.pl.wartet[0]
        self.pl.docs.append({**erstes, "id": 50, "owner": None})   # the household's, from before
        self.pl.einlesen()
        dienst.tick()
        self.assertEqual(next(d["owner"] for d in self.pl.docs if d["id"] == 50), None, "what was there stays the household's")
        self.assertEqual([d["owner"] for d in self.pl.docs], [None, 3])
        self.assertTrue(any("lag schon in Paperless und bleibt, wie es war" in t for _, t in self.meldungen), self.meldungen)
        self.assertEqual(self.status()["uebergabe"], [])

    def test_paperless_2_keeps_the_md5_and_the_documents_still_become_the_persons(self):
        self.pl.summe = "md5"
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama", fuer="person")
        self.pl.einlesen()
        dienst.tick()
        self.assertEqual({d["owner"] for d in self.pl.docs}, {3})
        self.assertEqual(self.status()["uebergabe"], [])
        summen = [p.split("checksum__iexact=")[1].split("&")[0] for m, p in self.pl.anfragen if m == "GET" and "checksum__iexact" in p]
        self.assertTrue(summen and len(summen) % 2 == 0, summen)
        self.assertEqual([len(x) for x in summen], [64, 32] * (len(summen) // 2), "each document asked with the SHA-256 first, then the MD5")

    def test_a_stack_uploaded_before_the_sha256_was_kept_gets_it_from_the_archive(self):
        """the box's stack of 2026-10-29: 13 entries with an MD5 only, Paperless 3 answering 0 to each; the
        new code hashes the archived PDF again and finds them"""
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama", fuer="person")
        stapel = dienst.uebergabe[min(dienst.uebergabe)]
        for e in stapel.privat:
            del e["sha256"]
        dienst.speichern(stapel)
        self.pl.einlesen()
        dienst = scan.Dienst(self.cfg)   # restarted with the new code
        dienst.tick()
        self.assertEqual({d["owner"] for d in self.pl.docs}, {3})
        self.assertEqual(self.status()["uebergabe"], [])
        self.assertTrue(all(len(e.get("sha256", "")) == 64 for e in dienst_privat(self.cfg)))

    def test_a_document_given_to_the_person_by_hand_counts_as_given(self):
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama", fuer="person")
        self.pl.einlesen()
        for d in self.pl.docs:
            d["owner"], d["view"] = 3, [FakePaperless.ICH]   # an admin did it in Paperless meanwhile
        dienst.tick()
        self.assertEqual(self.status()["uebergabe"], [])
        self.assertEqual(len([m for m, p in self.pl.anfragen if m == "PATCH"]), 2, "only their stack is written (dokumente#15)")
        self.assertEqual([d["owner"] for d in self.pl.docs], [3, 3])
        self.assertEqual(len(self.meldungen), 1, "as the closing message said: no second one")

    def test_a_redo_after_a_kill_before_the_page_list_was_saved_takes_the_raw_pages(self):
        """the box 2026-10-29 17:54: SIGKILL after "Batch terminated, 80 pages scanned", before stapel.json had
        the page list; the redo by hand said „alle 0 Seiten sind leer“ with 80 pages in roh/"""
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="mama")
        zeit = self.status()["letzte"][0]["stapel"]
        vorher = self.consume()
        self.assertEqual(len(vorher), 2)
        p = os.path.join(self.cfg.data, zeit, "stapel.json")
        with open(p) as f:
            raw = json.load(f)
        raw.update(bilder=[], abgelegt=[], ende="fehler")
        with open(p, "w") as f:
            json.dump(raw, f)
        wieder = scan.Dienst(self.cfg)
        wieder.verarbeiten = lambda stapel, frage=None, v=wieder.verarbeiten: v(stapel, lambda m: antwort([{"seite": 1, "neu": True}, {"seite": 2, "neu": True}], zweite=2))
        self.auftrag(wieder, "redo", stapel=zeit)
        s = self.status()
        self.assertEqual(s["letzte"][0]["ende"], "fertig", s["letzte"][0]["meldung"])
        self.assertEqual(len(self.consume()), 4, "the two documents again, from the raw pages")
        with open(os.path.join(self.cfg.data, zeit, "log.txt")) as f:
            self.assertIn("redo mit 4 Rohseiten aus dem Archiv", f.read())

    # dokumente#14: the scanner is free once the feeder is empty; the split works a queue

    def mit_arbeiter(self, dienst):
        dienst.faden = threading.Thread(target=dienst.arbeiter, daemon=True)
        dienst.faden.start()

        def halt():
            dienst.halt = True
            dienst.wach.set()
            dienst.faden.join(5)
        self.addCleanup(halt)

    def bis(self, bedingung, s=10):
        ende = time.monotonic() + s
        while time.monotonic() < ende:
            if bedingung():
                return True
            time.sleep(0.05)
        return False

    def test_a_second_stack_is_scanned_while_the_first_is_split(self):
        self.runs(([leer(231), vorne(232, BRIEF_A1), leer(233), vorne(234, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"),
                  ([leer(235), vorne(236, BRIEF_1), leer(237), vorne(238, BRIEF_2)], "scanimage: sane_start: Document feeder out of documents"))
        im_modell, los = threading.Event(), threading.Event()

        def frage(messages):
            if not los.is_set():
                im_modell.set()
                los.wait(10)
            return antwort([{"seite": 1, "neu": True}, {"seite": 2, "neu": True}], zweite=2)
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage_=None, v=dienst.verarbeiten: v(stapel, frage)
        self.mit_arbeiter(dienst)
        self.auftrag(dienst, "start", person="mama")
        self.assertTrue(im_modell.wait(10), "the first stack goes to the model")
        erster = self.status()["trennt"]["stapel"]
        s = self.status()
        self.assertEqual((s["zustand"], s["einzug"], s["trennt"]["person"]), ("trennt", "frei", "mama"), s)
        gesehen = []
        echt = dienst.scanimage
        dienst.scanimage = lambda stapel, start: (gesehen.append(self.status()), echt(stapel, start))[1]
        time.sleep(1)   # the next stack's second differs: its id is its start
        self.auftrag(dienst, "start", person="papa", fuer="person")
        # while it scans, both are there: the scanner's stack and the one being split
        self.assertEqual((gesehen[0]["zustand"], gesehen[0]["einzug"], gesehen[0]["trennt"]["stapel"], gesehen[0]["auftrag"]["angenommen"]),
                         ("scannt", "scannt", erster, True))
        s = self.status()
        self.assertEqual(s["einzug"], "frei", "the scanner is free again before the first stack is split")
        self.assertEqual([(w["person"], w["fuer"], w["seiten"]) for w in s["warten"]], [("papa", "person", 4)])
        self.assertEqual(self.meldungen, [], "no closing message before the split")
        los.set()
        self.assertTrue(self.bis(lambda: len(self.status()["letzte"]) == 2 and not dienst.in_arbeit and not dienst.reihe), self.status())
        self.assertEqual(len(self.consume()), 2, "the household's stack through the consume folder")
        self.assertEqual(len(self.pl.wartet), 2, "the private one as uploads")
        self.assertEqual([l["person"] for l in self.status()["letzte"]], ["papa", "mama"], "split in the order they were scanned")
        self.pl.einlesen(self.cfg.consume)
        dienst.tick()
        dienst.tick()
        (p1, t1), (p2, t2) = self.meldungen
        self.assertEqual((p1, p2), ("mama", "papa"), "each stack its own closing message, in order")
        self.assertEqual({d["owner"] for d in self.pl.docs}, {None, 4}, "the private stack's documents are papa's")
        self.assertTrue(t1.startswith("Scan fertig: 2 Dokumente in Paperless (4 Seiten, 2 leer entfernt)."), t1)
        self.assertIn("2 Dokumente nur für dich", t2)
        s = self.status()
        self.assertEqual((s["warten"], s.get("trennt")), ([], None))

    def test_a_restart_between_scan_and_split_splits_it_without_scanning_again(self):
        os.environ["FAKE_ARGV"] = os.path.join(self.d, "argv")
        self.runs(([leer(241), vorne(242, BRIEF_A1), leer(243), vorne(244, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        dienst.faden = "der Arbeiter, der nie dazu kommt"   # killed before the worker took it
        self.auftrag(dienst, "start", person="mama", fuer="person")
        s = self.status()
        zeit = s["warten"][0]["stapel"]
        self.assertEqual((s["zustand"], s["einzug"], s["stapel"], s["warten"][0]["person"]), ("trennt", "frei", zeit, "mama"), s)
        wieder = scan.Dienst(self.cfg)
        self.assertEqual([w["stapel"] for w in self.status()["warten"]], [zeit], "the queue is on disk")
        wieder.verarbeiten = lambda stapel, frage=None, v=wieder.verarbeiten: v(stapel, lambda m: antwort([{"seite": 1, "neu": True}, {"seite": 2, "neu": True}], zweite=2))
        wieder.tick()
        self.pl.einlesen()
        wieder.tick()
        self.assertEqual(len(self.meldungen), 1)
        self.assertIn("2 Dokumente nur für dich", self.meldungen[0][1])
        self.assertEqual(self.meldungen[0][0], "mama", "its person kept through the queue and the restart")
        self.assertEqual(len([a for a in self.argv() if "--batch-start=1" in a]), 1, "nothing scanned again")
        self.assertEqual((self.status()["warten"], self.status()["letzte"][0]["stapel"]), ([], zeit))

    def test_a_restart_mid_split_before_anything_is_filed_splits_it_again(self):
        self.runs(([leer(245), vorne(246, BRIEF_A1), leer(247), vorne(248, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        dienst.faden = "kein Arbeiter"
        self.auftrag(dienst, "start", person="mama")
        stapel = dienst.reihe.pop(0)
        stapel.phase = "trennt"   # as verarbeiten leaves it, then killed
        dienst.speichern(stapel)
        dienst.zustand("trennt", "liest Seite 2 von 4", stapel, seite=2, seiten=4)
        self.assertEqual(self.status()["trennt"], {"stapel": stapel.zeit, "person": "mama", "fuer": "haushalt", "schritt": "trennt",
                                                   "detail": "liest Seite 2 von 4", "seite": 2, "seiten": 4})
        wieder = scan.Dienst(self.cfg)
        self.assertEqual(self.meldungen, [], "no FEHLER: nothing was filed, it is split again")
        wieder.verarbeiten = lambda stapel, frage=None, v=wieder.verarbeiten: v(stapel, lambda m: antwort([{"seite": 1, "neu": True}, {"seite": 2, "neu": True}], zweite=2))
        wieder.tick()
        self.assertEqual((len(self.consume()), self.status()["letzte"][0]["ende"]), (2, "fertig"))
        with open(os.path.join(self.cfg.data, stapel.zeit, "log.txt")) as f:
            self.assertIn("nach einem Neustart wieder in der Reihe", f.read())

    def test_a_restart_mid_filing_while_another_stack_scans_still_says_fehler(self):
        dienst = scan.Dienst(self.cfg)
        a = dienst.neuer_stapel("scanner", "mama")
        a.phase, a.abgelegt = "trennt", ["2023-05-01 Mosel - Rechnung.pdf"]
        dienst.speichern(a)
        dienst.zustand("legt-ab", "legt 2 Dokumente ab", a)
        time.sleep(1)
        b = dienst.neuer_stapel("scanner", "papa")
        b.phase = "scannt"
        dienst.speichern(b)
        dienst.zustand("scannt", "scannt Seite 3", b, seite=3)
        self.assertEqual(self.status()["stapel"], b.zeit, "the status names the scanner's stack")
        scan.Dienst(self.cfg)
        self.assertEqual(sorted((p, "Schon in Paperless: 1" in t) for p, t in self.meldungen), [("mama", True), ("papa", False)])
        self.assertEqual({l["stapel"]: l["ende"] for l in self.status()["letzte"]}, {a.zeit: "fehler", b.zeit: "fehler"})

    argv = Dienst.argv

    def test_weiter_and_redo_keep_the_stack_its_starters(self):
        self.runs(([leer(71), vorne(72, BRIEF_A1)], "scanimage: sane_start: Error during device I/O"),
                  ([leer(73), vorne(74, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        dienst = scan.Dienst(self.cfg)
        dienst.verarbeiten = lambda stapel, frage=None, v=dienst.verarbeiten: v(stapel, lambda m: antwort([{"seite": 1, "neu": True}, {"seite": 2, "neu": True}], zweite=2))
        self.auftrag(dienst, "start", person="mama", fuer="person")
        self.auftrag(dienst, "weiter", person="papa")
        zeit = self.status()["stapel"]
        self.assertEqual(self.status()["person"], "mama")
        self.auftrag(dienst, "redo", stapel=zeit, person="papa")
        self.assertIn("erst neu, wenn seine Dokumente „nur für mama“ in Paperless sind", self.meldungen[-1][1])
        self.pl.einlesen()
        dienst.tick()
        self.assertEqual({d["owner"] for d in self.pl.docs}, {3})


A4 = (1654, 2339)   # 200 dpi: as fast as it goes and still the box's way (every second pixel at ZOLL)


def papierseite(male=None, hell=255):
    from PIL import Image, ImageDraw
    im = Image.new("L", A4, 255)
    if male:
        male(ImageDraw.Draw(im))
    return im


def schrift(groesse):
    from PIL import ImageFont
    return ImageFont.load_default(groesse)


def brief_malen(saat, zeilen=30, grau=20):
    import random

    def male(d):
        r = random.Random(saat)
        d.rectangle((160, 100, 600, 150), fill=60)
        for i in range(zeilen):
            d.text((160, 200 + i * 55), " ".join("".join(r.choice("abcdefghiklmnoprstuvwz") for _ in range(r.randint(3, 9))) for _ in range(12))[:80],
                   fill=grau, font=schrift(28))
    return male


def gescannt(eigenes, andere=None, stark=0.0, papier=0.97, dreh=0.0, schub=(0, 0), kopf=False, rausch=3, saat=1):
    """one side as a sensor sees it: its own print, the other side's mirrored, blurred and pale, on paper this bright,
    a little darker to one edge, with noise"""
    import numpy as np
    from PIL import Image, ImageFilter
    tinte = 1 - np.asarray(eigenes, dtype=np.float32) / 255
    if andere is not None:
        a = andere.transpose(Image.Transpose.FLIP_TOP_BOTTOM if kopf else Image.Transpose.FLIP_LEFT_RIGHT)
        a = a.filter(ImageFilter.GaussianBlur(3)).rotate(dreh, fillcolor=255)
        tinte = np.maximum(tinte, stark * np.roll(1 - np.asarray(a, dtype=np.float32) / 255, schub, axis=(0, 1)))
    licht = np.linspace(1, 0.96, A4[0], dtype=np.float32)[None, :]
    x = 255 * papier * licht * (1 - tinte) + np.random.default_rng(saat).normal(0, rausch, tinte.shape)
    return scan.Bild(A4[0], A4[1], 1, np.clip(x, 0, 255).astype(np.uint8).tobytes())


def unterschrift(grau=90):
    import math
    return lambda d: d.line([(900 + i * 5, 1700 + int(40 * math.sin(i / 5)) + int(16 * math.sin(i / 2.3))) for i in range(80)], fill=grau, width=3)


class Rueckseiten(unittest.TestCase):
    """a back that only shows the front through is no page, and one with any mark of its own is (invented sheets)"""

    @classmethod
    def setUpClass(cls):
        cls.vorne = papierseite(brief_malen(1))
        cls.vorn = gescannt(cls.vorne)

    def befund(self, hinten, vorn=None):
        return scan.vergleichen(hinten, [(1, True, vorn or self.vorn)], 200)

    def test_only_show_through_is_blank_however_dark_shifted_or_turned(self):
        leer_ = papierseite()
        for kw in (dict(stark=0.08), dict(stark=0.2, papier=0.82), dict(stark=0.45, papier=0.82), dict(stark=0.3, papier=0.74, rausch=6),
                   dict(stark=0.3, papier=0.82, schub=(40, -30), dreh=0.7), dict(stark=0.3, papier=0.82, kopf=True)):
            e, _, lesbar = self.befund(gescannt(leer_, self.vorne, **kw))
            self.assertTrue(e.leer, (kw, e))
            self.assertGreaterEqual(e.korr, scan.DURCH, (kw, e))
        self.assertGreater(scan.helligkeit(lesbar), 0.999, "nothing left for the OCR to read")

    def test_the_shadow_in_the_corners_and_ink_bled_through_are_no_marks(self):
        """the box, 2026-12-22: six bright backs kept, for a pale shadow in the lower corners and a pen's dots"""
        import numpy as np

        def back(male=None):
            b = gescannt(papierseite(male), vorne, stark=0.14)
            a = np.frombuffer(b.data, dtype=np.uint8).reshape(b.h, b.w).astype(np.float32)
            y, x = np.mgrid[0:b.h, 0:b.w]
            for ecke in (0, b.w):   # 0.17 dark at the edge, gone after 2 cm
                a *= 1 - 0.17 * np.clip(1 - np.hypot(np.maximum(0, b.h - 60 - y) / 160, np.maximum(0, np.abs(x - ecke) - 60) / 160), 0, 1)
            for u, v in ((400, 500), (900, 1210), (1200, 1900)):   # where the pen stood on the front, mirrored
                a[v:v + 6, b.w - u - 6:b.w - u] = 0.68 * 255
            return scan.Bild(b.w, b.h, 1, np.clip(a, 0, 255).astype(np.uint8).tobytes())

        def front(d):
            brief_malen(1)(d)
            for u, v in ((400, 500), (900, 1210), (1200, 1900)):
                d.rectangle((u - 3, v - 3, u + 8, v + 8), fill=10)
        vorne = papierseite(front)
        e = self.befund(back(), gescannt(vorne))[0]
        self.assertTrue(e.leer, e)
        for name, male in {"Seitenzahl in der Ecke": lambda d: d.text((1560, 2210), "2", fill=30, font=schrift(28)),
                           "Bleistift in der Ecke": lambda d: d.text((1500, 2180), "ok", fill=165, font=schrift(40))}.items():
            e = self.befund(back(male), gescannt(vorne))[0]
            self.assertFalse(e.leer, (name, e))

    def test_any_mark_of_its_own_keeps_the_side(self):
        marken = {"Unterschrift": unterschrift(), "Bleistift": unterschrift(190),
                  "Stempel": lambda d: (d.ellipse((1000, 1300, 1280, 1580), outline=120, width=6), d.text((1040, 1420), "BEZAHLT", fill=120, font=schrift(40))),
                  "Seitenzahl": lambda d: d.text((820, 2210), "2", fill=30, font=schrift(28)),
                  "angekreuzt": lambda d: d.text((270, 812), "x", fill=40, font=schrift(34)),
                  "kurzer Text": lambda d: d.text((270, 2000), "Bitte wenden", fill=30, font=schrift(28)),
                  "blasser Druck": brief_malen(7, grau=175)}
        for name, male in marken.items():
            for stark in (0.15, 0.4):
                e, weiss, lesbar = self.befund(gescannt(papierseite(male), self.vorne, stark=stark, papier=0.82))
                self.assertTrue(e.sicher and not e.leer, (name, stark, e))
                self.assertEqual(e.fraglich, name in ("Seitenzahl", "angekreuzt"), (name, stark, e))
                self.assertLess(scan.helligkeit(lesbar), 1.0, name)

    def test_both_sides_printed_are_both_pages_and_the_front_is_not_the_back_s_shadow(self):
        zwei = papierseite(brief_malen(2))
        self.assertTrue(self.befund(gescannt(zwei, self.vorne, stark=0.25, papier=0.82))[0].sicher)
        e, _, _ = self.befund(self.vorn, gescannt(papierseite(), self.vorne, stark=0.3, papier=0.82))
        self.assertTrue(e.sicher, e)

    def test_two_like_forms_in_a_row_never_delete_each_other(self):
        """not mirrored is no evidence: the same form twice, one of them pale, by the count its sheet's other side or not"""
        for grau in (20, 175):
            zweites = gescannt(papierseite(brief_malen(1, grau=grau)), saat=2)
            for blatt in (True, False):
                e = scan.vergleichen(zweites, [(-1, blatt, self.vorn), (1, not blatt, self.vorn)], 200)[0]
                self.assertEqual((e.zu, e.sicher), (0, True), (grau, blatt, e))

    def test_the_page_before_or_after_is_the_other_side_whichever_fits(self):
        durch, fremd = gescannt(papierseite(), self.vorne, stark=0.3, papier=0.82), gescannt(papierseite(brief_malen(5)))
        for andere, zu in (([(-1, True, self.vorn), (1, False, fremd)], -1), ([(-1, True, fremd), (1, False, self.vorn)], 1), ([(-1, False, self.vorn)], -1)):
            e = scan.vergleichen(durch, andere, 200)[0]
            self.assertEqual((e.leer, e.zu), (True, zu), e)
        e = scan.vergleichen(durch, [(-1, True, fremd), (1, False, fremd)], 200)[0]
        self.assertFalse(e.leer, "a show-through of no page beside it is no evidence")

    def test_coloured_paper_is_blank_a_photo_is_not(self):
        self.assertTrue(self.befund(gescannt(papierseite(), papier=0.6))[0].leer)
        foto = papierseite(lambda d: [d.rectangle((0, y, A4[0], y + 40), fill=40 + (y * 7) % 120) for y in range(0, A4[1], 40)])
        self.assertTrue(self.befund(gescannt(foto))[0].sicher)
        halb = papierseite(lambda d: d.rectangle((300, 300, 1300, 1100), fill=70))
        self.assertTrue(self.befund(gescannt(halb, self.vorne, stark=0.2, papier=0.82))[0].sicher, "a dark picture is no paper")

    def test_a_streak_and_a_speck_on_a_bright_back_are_no_marks_for_certain(self):
        strich = papierseite(lambda d: d.line((700, 0, 700, A4[1]), fill=120, width=2))
        self.assertTrue(self.befund(gescannt(strich, self.vorne, stark=0.2))[0].leer)
        fleck = papierseite(lambda d: d.ellipse((600, 900, 608, 908), fill=60))
        self.assertFalse(self.befund(gescannt(fleck))[0].sicher, "the older rules decide, as before")

    def test_the_paper_turns_white_and_pale_print_keeps_its_strength(self):
        import numpy as np
        e, weiss, _ = self.befund(gescannt(papierseite(brief_malen(7, grau=175)), self.vorne, stark=0.1, papier=0.82, rausch=0))
        a = np.frombuffer(weiss.data, dtype=np.uint8).reshape(A4[1], A4[0])
        self.assertGreater(np.median(a), 248)
        block = a[200:1800, 160:1300]
        self.assertLess(abs(np.percentile(block, 1) / 255 - 175 / 255), 0.05, "as much darker than its paper as it was printed")


class Rueckseite(unittest.TestCase):
    """the same through the service: a duplex stack, its redo, and the dry run on a kept one"""
    setUp, tearDown, auftrag, status, runs, hole, consume = (NurFuerMich.setUp, NurFuerMich.tearDown, Dienst.auftrag, Dienst.status, Dienst.runs,
                                                             Dienst.hole, NurFuerMich.consume)

    def stapel(self):
        """two sheets, back first: a show-through and a letter; a show-through with a signature and a letter"""
        self.cfg.dpi = 200
        eins, zwei = papierseite(brief_malen(1)), papierseite(brief_malen(2))
        self.runs(([gescannt(papierseite(), eins, stark=0.3, papier=0.82), gescannt(eins),
                    gescannt(papierseite(lambda d: d.text((820, 2210), "2", fill=30, font=schrift(28))), zwei, stark=0.3, papier=0.82), gescannt(zwei)],
                   "scanimage: sane_start: Document feeder out of documents"))
        # an OCR that reads dozens of words in every side, a show-through too
        scan.ocr, scan.osd = lambda pfad: "Wort " * 60, lambda pfad: (0, 0.0)
        # img2pdf writes the time into each PDF: the same pages again are another file
        nr = iter(range(1000))
        scan.pdf_aus_bildern = lambda cfg, bilder, ziel: schreib(ziel, ("%%PDF %d %s" % (next(nr), ",".join(bilder))).encode())
        d = scan.Dienst(self.cfg)
        d.verarbeiten = lambda stapel, frage=None, v=d.verarbeiten: v(stapel, self.antwort)
        self.gefragt = []
        return d

    def antwort(self, m):
        self.gefragt.append(gesendet(m))
        return json.dumps({"seiten": [{"seite": i, "neu": True, "leer": i == 3} for i in range(1, len(self.gefragt[-1]) + 1)],
                           "dokumente": [{"erste_seite": i, "titel": "Brief %d" % i} for i in range(1, 4)]})

    def plan(self):
        with open(os.path.join(self.cfg.data, self.status()["letzte"][0]["stapel"], "plan.json")) as f:
            return json.load(f)

    def test_the_model_never_sees_a_show_through_and_cannot_drop_a_page_with_a_mark(self):
        d = self.stapel()
        self.auftrag(d, "start", person="papa")
        self.assertEqual([len(g) for g in self.gefragt], [3], "the first sheet's back is no page")
        plan = self.plan()
        self.assertEqual([(s["nr"], s["leer"]) for s in plan["seiten"]], [(1, False), (2, True), (3, False), (4, False)])
        self.assertEqual(plan["seiten"][1]["warum"], "nur die durchscheinende Vorderseite")
        self.assertEqual(sorted(n for x in plan["dokumente"] for n in x["seiten"]), [1, 3, 4], "the model called the last one blank: it has a mark")
        self.pl.einlesen(self.cfg.consume)
        d.tick()
        d.tick()
        self.assertIn("Seite 4 zeigt fast nur, was von der Vorderseite durchscheint; weil noch etwas darauf steht, ist sie dabei.", self.meldungen[-1][1])

    def test_either_order_and_a_missing_side_find_the_other_side(self):
        eins, zwei = papierseite(brief_malen(1)), papierseite(brief_malen(2))
        b1, f1, b2, f2 = (gescannt(papierseite(), eins, stark=0.3, papier=0.82), gescannt(eins), gescannt(papierseite(), zwei, stark=0.3, papier=0.82), gescannt(zwei))
        for back_first, stapel, leer_ in ((True, [b1, f1, b2, f2], [2, 4]), (False, [f1, b1, f2, b2], [2, 4]),
                                          (True, [f1, b1, f2, b2], [2, 4]),          # laid in the other way than the box is set to: turned round (#808)
                                          (True, [f1, b2, f2, f1], [1]),             # a side lost: the count pairs f1 with b2
                                          (True, [f1, f1, f2, f2], [])):             # like forms in a row
            self.setUp()
            self.cfg.dpi, self.cfg.back_first = 200, back_first
            self.runs((stapel, "scanimage: sane_start: Document feeder out of documents"))
            scan.ocr, scan.osd = lambda pfad: "Wort " * 60, lambda pfad: (0, 0.0)
            d = scan.Dienst(self.cfg)
            d.verarbeiten = lambda st, frage=None, v=d.verarbeiten: v(st, lambda m: json.dumps({"seiten": [{"seite": 1, "neu": True}]}))
            self.auftrag(d, "start", person="papa")
            self.assertEqual([s["nr"] for s in self.plan()["seiten"] if s["leer"]], leer_, (back_first, leer_))
            self.tearDown()
        self.setUp()

    def test_a_redo_uses_the_rule_and_replaces_the_documents_of_the_split_before(self):
        d = self.stapel()
        echt, scan.vergleichen = scan.vergleichen, lambda *a: None   # as it was before
        self.addCleanup(setattr, scan, "vergleichen", echt)
        self.auftrag(d, "start", person="papa")
        self.assertEqual([len(g) for g in self.gefragt], [4])
        self.pl.einlesen(self.cfg.consume)
        for _ in range(3):
            d.tick()
        alt = {x["id"] for x in self.pl.docs}
        scan.vergleichen = echt
        self.auftrag(d, "redo", stapel=self.status()["letzte"][0]["stapel"])
        d.tick()
        self.assertEqual({x["id"] for x in self.pl.docs}, alt, "nothing goes before the new ones are there")
        d = scan.Dienst(self.cfg)   # a restart in between
        self.assertTrue(d.ersetzen)
        self.pl.einlesen(self.cfg.consume)
        for _ in range(3):
            d.tick()
        self.assertEqual({x["id"] for x in self.pl.papierkorb}, alt)
        self.assertEqual((len(self.pl.docs), d.ersetzen), (3, {}))
        self.assertIn("Die Dokumente vom Trennen davor liegen im Papierkorb", self.meldungen[-1][1])

    def test_a_redo_paperless_does_not_take_leaves_the_documents_there_were(self):
        d = self.stapel()
        self.auftrag(d, "start", person="papa")
        self.pl.einlesen(self.cfg.consume)
        for _ in range(3):
            d.tick()
        vorher = len(self.pl.docs)
        self.auftrag(d, "redo", stapel=self.status()["letzte"][0]["stapel"])
        for p in glob.glob(os.path.join(self.cfg.consume, "*", "*.pdf")):
            os.unlink(p)
        echt = d.now
        d.now = lambda: echt() + 2 * 3600
        d.tick()
        d.tick()
        self.assertEqual((len(self.pl.docs), self.pl.papierkorb, d.ersetzen), (vorher, [], {}))

    def test_the_dry_run_prints_numbers_only_and_changes_nothing(self):
        d = self.stapel()
        self.auftrag(d, "start", person="papa")
        zeit = self.status()["letzte"][0]["stapel"]
        stand = lambda: sorted((p, os.path.getmtime(p), os.path.getsize(p)) for w, _, fs in os.walk(self.cfg.data) for p in (os.path.join(w, f) for f in fs))
        vorher = stand()
        text = scan.pruefe_stapel(self.cfg, zeit)
        self.assertEqual(stand(), vorher)
        zeilen = text.splitlines()[1:]
        self.assertEqual([z.split()[-1] for z in zeilen], ["da", "leer", "da", "fraglich"])
        for z in zeilen:
            self.assertRegex(z, r"^\s*\d+(\s+-?[\d.]+){9}\s+(da|leer)\s+(da|leer|fraglich)$")
        self.assertNotIn("Wort ", text)
        self.assertIn("gibt es im Archiv nicht", scan.pruefe_stapel(self.cfg, "2020-01-01T00-00-00"))


class Umlegen(unittest.TestCase):
    """the person answers „Scan fertig“: the stack one document, the split again, another title (invented letters)"""
    setUp, tearDown, dienst, consume = NurFuerMich.setUp, NurFuerMich.tearDown, NurFuerMich.dienst, NurFuerMich.consume
    auftrag, status, runs, hole = Dienst.auftrag, Dienst.status, Dienst.runs, Dienst.hole

    def gescannt(self, fuer="haushalt", person="papa", **mehr):
        """a stack the box split into two documents, both in Paperless"""
        dienst = self.dienst()
        self.auftrag(dienst, "start", person=person, fuer=fuer, **mehr)
        self.pl.einlesen(self.cfg.consume)
        for _ in range(3):   # found, given, said
            dienst.tick()
        return dienst

    def wunsch(self, dienst, aktion, person="papa", **mehr):
        return dienst.wunsch({"person": person, "aktion": aktion, **mehr})

    def durch(self, dienst, n=10):
        for _ in range(n):
            dienst.tick()
            self.pl.einlesen()

    def titel(self):
        return sorted(d["title"] for d in self.pl.docs)

    def test_the_stack_becomes_one_document_with_the_title_and_the_split_ones_go_to_the_trash_after(self):
        dienst = self.gescannt()
        self.pl.tags.update({"Auto": 7, "prüfen": 8, "Haushalt": 9})
        for d in self.pl.docs:
            d["tags"] = [7, 8, 9]
        self.pl.docs[0].update(created="2024-03-02", correspondent=5, custom_fields=self.pl.docs[0]["custom_fields"] + [{"field": 1, "value": "Muster"}])
        a = self.wunsch(dienst, "zusammen", titel="Antrag Kfz Versicherung")
        self.assertTrue(a["ok"] and a["laeuft"], a)
        self.assertIn("fertig ist es noch nicht", a["text"])
        self.assertIn("ein Dokument mit 2 Seiten: „Antrag Kfz Versicherung“", a["text"])
        gesendet_ = len(self.meldungen)
        dienst.tick()
        self.assertEqual(self.pl.wartet[0]["title"], "Antrag Kfz Versicherung")
        dienst.tick()
        self.assertEqual((len(self.pl.docs), self.pl.papierkorb), (2, []), "nothing goes before Paperless has the joined one")
        self.assertEqual(len(self.meldungen), gesendet_, "and nothing is claimed before")
        self.durch(dienst)
        self.assertEqual(self.titel(), ["Antrag Kfz Versicherung"])
        self.assertEqual(len(self.pl.papierkorb), 2)
        d = self.pl.docs[0]
        self.assertEqual((d["owner"], sorted(d["tags"]), d["created"], d["correspondent"]), (None, sorted([7, 9, self.pl.tags["Stapel"]]), "2024-03-02", 5))
        self.assertEqual(self.pl.stapel(d), self.status()["letzte"][0]["stapel"])
        self.assertIn({"field": 1, "value": "Muster"}, d["custom_fields"])
        self.assertNotEqual(d["name"][:-4], d["title"], "the title is the person's, not the file's name: ordnen leaves it")
        self.assertEqual(len(self.meldungen), gesendet_ + 1)
        an, text = self.meldungen[-1]
        self.assertEqual(an, "papa")
        self.assertTrue(text.startswith("Jetzt ein Dokument mit 2 Seiten: „Antrag Kfz Versicherung“"), text)
        self.assertIn("Papierkorb", text)
        self.assertEqual(self.status()["letzte"][0]["dokumente"], [{"id": d["id"]}])
        self.assertFalse(self.wunsch(dienst, "zusammen")["ok"], "it is one already: nothing filed twice")

    def test_the_pages_are_in_reading_order_without_the_blank_ones(self):
        dienst, gebaut = self.gescannt(), []
        bauen = scan.pdf_aus_bildern
        scan.pdf_aus_bildern = lambda cfg, bilder, ziel: gebaut.append([os.path.basename(b) for b in bilder]) or bauen(cfg, bilder, ziel)
        self.wunsch(dienst, "zusammen", titel="Antrag")
        self.durch(dienst)
        self.assertEqual(gebaut, [["s-1.pnm", "s-3.pnm"]])

    def test_only_who_started_the_stack_changes_it_and_to_others_it_is_not_there(self):
        dienst = self.gescannt()
        for akt in ("letzter", "zusammen", "trennen", "titel"):
            a = self.wunsch(dienst, akt, person="mama", titel="Meins")
            self.assertFalse(a["ok"])
            self.assertNotIn("Mosel", a["text"])
            self.assertIn("Von dir habe ich keinen Scan", a["text"])
        self.assertFalse(self.wunsch(dienst, "zusammen", person="")["ok"])
        self.assertEqual((len(self.pl.docs), dienst.umlegen), (2, {}))

    def test_nur_fuer_mich_stays_the_persons(self):
        dienst = self.gescannt(fuer="person", person="mama")
        dienst.tick()
        self.pl.ablauf, self.pl.tags[scan.PAPIERKORB] = True, 77
        self.wunsch(dienst, "zusammen", person="mama", titel="Antrag")
        self.durch(dienst)
        self.assertEqual([(d["title"], d["owner"], d["view"]) for d in self.pl.docs], [("Antrag", 3, [FakePaperless.ICH])])
        self.assertEqual(len(self.pl.papierkorb), 2, "a person's own go by laib's workflow")

    def test_without_the_workflow_a_persons_old_ones_stay_marked_and_the_message_says_so(self):
        dienst = self.gescannt(fuer="person", person="mama")
        dienst.tick()
        self.wunsch(dienst, "zusammen", person="mama", titel="Antrag")
        self.durch(dienst, 12)
        self.assertEqual(len(self.pl.docs), 3)
        self.assertEqual([self.pl.tags["Doppelt"] in d["tags"] for d in self.pl.docs], [True, True, False])
        self.assertIn("2 alte sind noch da: in Paperless den Tag „Doppelt“", self.meldungen[-1][1])
        self.assertNotIn("Papierkorb", self.meldungen[-1][1])

    def test_whose_it_is_is_never_wider_than_its_parts(self):
        ich = FakePaperless.ICH
        for eins, zwei, erwartet in ((None, None, None), (None, 3, 3), (ich, None, ich), (3, 4, 4), (ich, 3, 3)):
            self.tearDown()
            self.setUp()
            dienst = self.gescannt()
            self.pl.tags.update({"Haushalt": 9, "Eingang": 10})
            for d, o in zip(self.pl.docs, (eins, zwei)):
                d.update(owner=o, view=[ich], tags=[9] if o is None else [10])
            self.pl.ablauf, self.pl.tags[scan.PAPIERKORB] = True, 77
            self.wunsch(dienst, "zusammen", titel="Antrag")
            self.durch(dienst)
            d = next(d for d in self.pl.docs if d["title"] == "Antrag")
            self.assertEqual(d["owner"], erwartet, (eins, zwei))
            self.assertEqual(9 in d["tags"], erwartet is None, "the tag Haushalt would hand it to everybody")
            self.assertEqual(10 in d["tags"], erwartet == ich, "still to be sorted")

    def test_wieder_trennen_brings_the_split_back_and_the_joined_one_goes(self):
        dienst = self.gescannt()
        vorher = self.titel()
        self.assertFalse(self.wunsch(dienst, "trennen")["ok"], "nothing was put together yet")
        self.wunsch(dienst, "zusammen", titel="Antrag")
        self.durch(dienst)
        self.assertTrue(self.wunsch(dienst, "trennen")["ok"])
        self.durch(dienst)
        self.assertEqual(self.titel(), vorher)
        self.assertEqual({(d["owner"], self.pl.stapel(d)) for d in self.pl.docs}, {(None, self.status()["letzte"][0]["stapel"])})
        self.assertIn("Antrag", [d["title"] for d in self.pl.papierkorb])
        self.assertTrue(self.meldungen[-1][1].startswith("Wieder 2 Dokumente"))
        self.assertTrue(self.wunsch(dienst, "zusammen", titel="Doch")["ok"], "and together again")

    def test_a_restart_in_every_step_goes_on_and_files_it_once(self):
        dienst = self.gescannt()
        self.wunsch(dienst, "zusammen", titel="Antrag")
        for _ in range(6):
            dienst = scan.Dienst(self.cfg)
            dienst.tick()
            self.pl.einlesen()
        self.assertEqual(self.titel(), ["Antrag"])
        self.assertEqual(sum(1 for m, p in self.pl.anfragen if p.endswith("post_document/")), 1)
        self.assertEqual(sum(t.startswith("Jetzt ein Dokument") for _, t in self.meldungen), 1)

    def test_paperless_away_is_waited_out_and_a_refused_document_leaves_the_old_ones(self):
        dienst = self.gescannt()
        self.wunsch(dienst, "zusammen", titel="Antrag")
        self.pl.weg = True
        dienst.tick()
        self.assertFalse(self.wunsch(dienst, "letzter")["ok"])
        self.pl.weg = False
        dienst.tick()
        self.pl.wartet = []   # Paperless refused it
        echt = dienst.now
        dienst.now = lambda: echt() + 2 * 3600
        dienst.tick()
        self.assertEqual((len(self.pl.docs), self.pl.papierkorb, dienst.umlegen), (2, [], {}))
        self.assertIn("Das hat nicht geklappt", self.meldungen[-1][1])
        self.assertIn("wie sie waren", self.meldungen[-1][1])

    def test_a_change_that_waits_a_day_gives_up_so_new_documents_are_evaluated_again(self):
        dienst = self.gescannt(fuer="person", person="mama")
        stapel = dienst.holen(dienst.eigene("mama")[0])
        stapel.privat[0].pop("fertig")   # Paperless never gave her the first one
        dienst.uebergabe[stapel.zeit] = stapel
        dienst.privat_weiter = lambda st: None
        self.wunsch(dienst, "zusammen", person="mama", titel="Antrag")
        dienst.tick()
        self.assertTrue(dienst.umlegen)
        echt = dienst.now
        dienst.now = lambda: echt() + scan.EIN_TAG + 60
        dienst.tick()
        self.assertEqual(dienst.umlegen, {})
        self.assertIn("wie sie waren", self.meldungen[-1][1])
        self.assertEqual(self.pl.papierkorb, [])

    def test_a_document_of_another_stack_is_never_trashed(self):
        dienst = self.gescannt()
        self.pl.docs[0]["custom_fields"] = [{"field": 2, "value": "2020-01-01T10-00-00"}]
        self.wunsch(dienst, "zusammen", titel="Antrag")
        self.durch(dienst)
        self.assertEqual([d["id"] for d in self.pl.papierkorb], [2])

    def test_the_last_scan_says_when_pages_and_documents_as_paperless_names_them_now(self):
        dienst = self.gescannt()
        self.cfg.paperless_public_url = "https://paperless.example"
        erstes = int(self.wunsch(dienst, "letzter")["dokumente"][0]["link"].split("/")[-2])
        next(d for d in self.pl.docs if d["id"] == erstes)["title"] = "Von Hand umbenannt"
        a = self.wunsch(dienst, "letzter")
        self.assertEqual((a["ok"], a["seiten"], len(a["dokumente"])), (True, 2, 2))
        self.assertIn("heute", a["text"])
        self.assertIn("2 Seiten, 2 Dokumente:\n1. Von Hand umbenannt https://paperless.example/documents/%d/details\n2. " % erstes, a["text"])

    def test_another_title_for_one_of_several_or_the_only_one(self):
        dienst = self.gescannt()
        self.assertIn("Welches soll so heißen?\n1. ", self.wunsch(dienst, "titel", titel="Neu")["text"])
        self.assertTrue(self.wunsch(dienst, "titel", titel="Neu", nummer="2")["ok"])
        self.assertEqual(self.wunsch(dienst, "letzter")["dokumente"][1]["titel"], "Neu")
        self.assertEqual(self.titel().count("Neu"), 1)
        self.wunsch(dienst, "zusammen", titel="Antrag")
        self.durch(dienst)
        a = self.wunsch(dienst, "zusammen", titel="Antrag Kfz")   # „ein Dokument, Titel …“ on one document is its title
        self.assertIn("Heißt jetzt „Antrag Kfz“", a["text"])
        self.assertEqual(self.titel(), ["Antrag Kfz"])

    def test_a_quoted_message_means_its_stack_not_the_newest(self):
        dienst = self.gescannt()
        erste = self.meldungen[-1][1]
        self.assertIn("Gehört alles zusammen? Antworte: ein Dokument, Titel", erste)
        scan.time.sleep(1.1)
        self.runs(([leer(65), vorne(66, BRIEF_1)], "scanimage: sane_start: Document feeder out of documents"))
        self.auftrag(dienst, "start", person="papa", wie="eins", titel="Zweiter Stapel")
        self.assertEqual(self.wunsch(dienst, "letzter")["dokumente"][0]["titel"], "Zweiter Stapel")
        self.assertEqual(len(self.wunsch(dienst, "letzter", zitat=erste[:90] + "…")["dokumente"]), 2)
        a = self.wunsch(dienst, "zusammen", zitat="Scan fertig: 9 Dokumente in Paperless (99 Seiten).")
        self.assertFalse(a["ok"])
        self.assertIn("Zu dieser Nachricht habe ich den Scan nicht mehr", a["text"])
        self.assertEqual(len(self.wunsch(dienst, "letzter", zitat="Was gibt es heute zu essen?")["dokumente"]), 1, "another message quoted: the newest")

    def test_alles_ein_dokument_at_the_start_asks_nobody_where_to_split(self):
        dienst = self.gescannt(wie="eins", titel="Antrag Kfz Versicherung")
        self.assertEqual(self.titel(), ["Antrag Kfz Versicherung"])
        self.assertNotEqual(self.pl.docs[0]["name"], "Antrag Kfz Versicherung.pdf")
        self.assertTrue(self.meldungen[-1][1].startswith("Scan fertig: 1 Dokument in Paperless (4 Seiten, 2 leer entfernt).\n- Antrag Kfz Versicherung\nAnderer Titel?"))
        a = self.wunsch(dienst, "start", fuer="person", wie="eins", titel="X")
        self.assertTrue(a["ok"])
        with open(glob.glob(os.path.join(self.cfg.data, "auftrag", "*.json"))[0]) as f:
            o = json.load(f)
        self.assertEqual({k: o[k] for k in ("aktion", "person", "fuer", "wie", "titel")}, {"aktion": "start", "person": "papa", "fuer": "person", "wie": "eins", "titel": "X"})

    def test_scan_fertig_waits_until_the_person_can_open_the_documents_and_links_them(self):
        self.cfg.paperless_public_url = "https://paperless.example"
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="papa")
        self.assertEqual(self.status()["zustand"], "fertig", "Homes sees at once that the scanner is through")
        self.pl.einlesen(self.cfg.consume)
        for d in self.pl.docs:
            d.update(owner=FakePaperless.ICH, view=[])   # the Eingang: nobody in the family sees it yet
        dienst.tick()
        dienst.tick()
        self.assertEqual(self.meldungen, [], "no link that opens nothing")
        self.assertIn("noch nicht zu sehen", self.wunsch(dienst, "letzter")["text"])
        self.pl.docs[0]["owner"] = None   # sorted: the household's
        dienst.tick()
        self.assertEqual(self.meldungen, [])
        self.pl.docs[1]["owner"] = 4      # and papa's
        dienst = scan.Dienst(self.cfg)    # a restart keeps the message
        dienst.tick()
        dienst.tick()
        self.assertEqual([p for p, _ in self.meldungen], ["papa"])
        text = self.meldungen[0][1]
        for d in self.pl.docs:
            self.assertIn("%s\nhttps://paperless.example/documents/%d/details" % (d["title"], d["id"]), text)
        self.assertNotIn("noch nicht", text)
        self.assertEqual(self.wunsch(dienst, "letzter", zitat=text)["ok"], True)

    def test_after_ten_minutes_it_says_which_are_not_to_be_seen_and_whose_they_are(self):
        self.cfg.paperless_public_url = "https://paperless.example"
        dienst = self.dienst()
        self.auftrag(dienst, "start", person="papa")
        self.pl.einlesen(self.cfg.consume)
        nach_titel = sorted(self.pl.docs, key=lambda d: d["title"], reverse=True)   # as the stack lists them
        nach_titel[0].update(owner=FakePaperless.ICH, view=[])
        nach_titel[1].update(owner=3, view=[FakePaperless.ICH])
        echt = dienst.now
        dienst.now = lambda: echt() + scan.BESCHEID_SPAETESTENS + 1
        dienst.tick()
        text = self.meldungen[0][1]
        self.assertNotIn("https://", text)
        self.assertIn("Nr. 1 ist in Paperless noch nicht zu sehen", text)
        self.assertIn("Nr. 2 gehört einer anderen Person", text)
        dienst.tick()
        self.assertEqual(len(self.meldungen), 1)

    def test_more_than_three_get_one_link_to_the_stack_s_list_whatever_their_date(self):
        self.cfg.paperless_public_url = "https://paperless.example"
        self.runs(([b for n in range(5) for b in (leer(100 + n), vorne(130 + n, BRIEF_A1.replace("\n", " %d\n" % n)))], "scanimage: sane_start: Document feeder out of documents"))
        d = scan.Dienst(self.cfg)
        d.verarbeiten = lambda stapel, frage=None, v=d.verarbeiten: v(stapel, lambda m: json.dumps(
            {"seiten": [{"seite": n, "neu": True} for n in range(1, 6)], "dokumente": [{"erste_seite": n, "titel": "Beleg %d" % n} for n in range(1, 6)]}))
        self.auftrag(d, "start", person="papa")
        self.pl.einlesen(self.cfg.consume)
        d.tick()
        d.tick()
        text = self.meldungen[0][1]
        zeit = self.status()["letzte"][0]["stapel"]
        self.assertEqual(text.count("https://"), 1)
        self.assertIn('?custom_field_query=["AND",[[2,"exact","%s"]]]' % zeit, __import__("urllib.parse").parse.unquote(text))

    def test_homes_page_lists_the_person_s_stacks_with_what_they_can_open(self):
        self.cfg.paperless_public_url = "https://paperless.example"
        dienst = self.gescannt()
        self.pl.docs[1].update(owner=3, view=[FakePaperless.ICH])
        a = self.wunsch(dienst, "liste")
        self.assertEqual(sorted((x["wie"], bool(x["link"])) for x in a["stapel"][self.status()["letzte"][0]["stapel"]]), [("da", True), ("fremd", False)])
        self.assertEqual(self.wunsch(dienst, "liste", person="mama")["stapel"], {})

    def test_a_document_nothing_names_is_asked_about_and_the_answer_names_it(self):
        self.runs(([leer(61), vorne(62, BRIEF_A1), leer(63), vorne(64, BRIEF_B)], "scanimage: sane_start: Document feeder out of documents"))
        d = scan.Dienst(self.cfg)
        d.verarbeiten = lambda stapel, frage=None, v=d.verarbeiten: v(stapel, lambda m: json.dumps(
            {"seiten": [{"seite": 1, "neu": True}, {"seite": 2, "neu": True}],
             "dokumente": [{"erste_seite": 1, "absender": "Mosel", "titel": "Rechnung"}, {"erste_seite": 2, "absender": "Unbekannt", "titel": "Verschiedene Daten"}]}))
        self.auftrag(d, "start", person="papa")
        self.pl.einlesen(self.cfg.consume)
        d.tick()
        d.tick()
        text = self.meldungen[0][1]
        self.assertNotIn("Unbekannt", text)
        self.assertNotIn("Verschiedene", text)
        self.assertIn("Bei Nr. 2 erkenne ich nicht, was es ist. Antworte: Dokument 2, Titel …", text)
        self.assertTrue(self.wunsch(d, "titel", titel="Müllabfuhr", nummer="2")["ok"])
        self.assertIn("2. Müllabfuhr", self.wunsch(d, "letzter")["text"])

    def test_neither_log_nor_status_names_a_letter_and_the_person_s_message_does(self):
        """every agent of the box reads both; the marker words stand in titles, senders, texts, a file's name and errors"""
        log, alt = [], scan.log
        scan.log = lambda *a: log.append(" ".join(map(str, a)))
        self.addCleanup(setattr, scan, "log", alt)
        self.addCleanup(setattr, scan, "melde", scan.melde)
        scan.melde = lambda cfg, an, text: (self.meldungen.append((an, text)), self.alt[2](cfg, an, text))[0]
        text = "Markerfirma GmbH\nHerrn Max Beispiel\n12345 Musterstadt\nDatum: 02.03.2024\nMarkertext %d"
        self.runs(([leer(61), vorne(62, text % 1), leer(63), vorne(64, text % 2)], "scanimage: sane_start: Document feeder out of documents"),
                  ([leer(65), vorne(66, text % 3)], "scanimage: sane_start: Document feeder out of documents"))
        d = scan.Dienst(self.cfg)
        antworten = [json.dumps({"seiten": [{"seite": 1, "neu": True}, {"seite": 2, "neu": True}], "dokumente": [
            {"erste_seite": n, "absender": "Markerfirma", "titel": "Markertitel %d" % n} for n in (1, 2)]})]
        d.verarbeiten = lambda stapel, frage=None, v=d.verarbeiten: v(stapel, lambda m: antworten[0])
        self.auftrag(d, "start", person="papa")
        self.pl.weg = True
        d.tick()
        self.pl.weg = False
        self.pl.einlesen(self.cfg.consume)
        d.tick()
        d.tick()
        self.wunsch(d, "titel", titel="Markertitel neu", nummer="1")
        self.wunsch(d, "zusammen", titel="Markertitel alle")
        self.durch(d)
        # a crash whose text quotes the letter, and an inbox file nobody can read
        scan.time.sleep(1.1)
        d.verarbeiten = lambda stapel, v=scan.Dienst.verarbeiten: v(d, stapel, lambda m: antworten[0])
        bauen, scan.pdf_aus_bildern = scan.pdf_aus_bildern, lambda *a: (_ for _ in ()).throw(KeyError("Markertext im Fehler"))
        self.auftrag(d, "start", person="papa")
        scan.pdf_aus_bildern = bauen
        schreib(os.path.join(self.cfg.eingang, "Markerbrief.docx"), b"x")
        for _ in range(3):
            d.tick()
            scan.time.sleep(0.15)
        with open(os.path.join(self.cfg.data, "laib-status.json")) as f:
            status = f.read()
        self.assertEqual(len(json.loads(status)["letzte"]), 3, status)
        self.assertIn("KeyError", "\n".join(log))
        self.assertNotIn("Marker", "\n".join(log))
        self.assertNotIn("Marker", status)
        alles = "\n".join(t for _, t in self.meldungen)
        for wort in ("Markertitel 1", "Markertitel alle", "Markerbrief.docx"):
            self.assertIn(wort, alles, "the person is told")

    def test_a_long_message_keeps_the_line_how_to_put_it_right(self):
        viele = [{"seite": n, "neu": True} for n in range(1, 13)]
        self.runs(([b for n in range(12) for b in (leer(100 + n), vorne(130 + n, BRIEF_A1.replace("\n", " %d\n" % n)))], "scanimage: sane_start: Document feeder out of documents"))
        d = scan.Dienst(self.cfg)
        dok = [{"erste_seite": n, "absender": "Ein langer Absender mit vielen Worten", "titel": "Ein sehr langer Titel mit sehr vielen Worten %d" % n} for n in range(1, 13)]
        d.verarbeiten = lambda stapel, frage=None, v=d.verarbeiten: v(stapel, lambda m: json.dumps({"seiten": viele, "dokumente": dok}))
        self.cfg.paperless_public_url = "https://paperless.example.org"
        self.auftrag(d, "start", person="papa")
        self.pl.einlesen(self.cfg.consume)
        d.tick()
        d.tick()
        text = self.meldungen[-1][1]
        self.assertLess(len(text), 1000, "bote-notify cuts there")
        self.assertTrue(text.endswith("Antworte: ein Dokument, Titel …"), text)


def glob_stapel(cfg):
    return [p for p in os.listdir(cfg.data) if scan.ZEIT.match(p)]


def dienst_privat(cfg):
    """every stack's „nur für mich“ entries as stapel.json has them"""
    out = []
    for z in glob_stapel(cfg):
        p = os.path.join(cfg.data, z, "stapel.json")
        if os.path.isfile(p):
            with open(p) as f:
                out += json.load(f).get("privat") or []
    return out


class Modell(unittest.TestCase):
    """#831: what counts as the model failing, and the probe that says it is back"""

    def test_a_failing_model_is_told_from_a_nonsense_answer(self):
        import http.client, urllib.error
        weg = [http.client.RemoteDisconnected("Remote end closed connection without response"), TimeoutError("timed out"),
               urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")), ConnectionResetError(104, "reset"),
               urllib.error.HTTPError("u", 503, "Service Unavailable", {}, None), scan.ModellWeg("die Karte ist verliehen")]
        da = [ValueError("keine JSON-Antwort"), urllib.error.HTTPError("u", 400, "Bad Request", {}, None),
              RuntimeError("kein Modell eingerichtet"), KeyError("choices")]
        self.assertEqual([scan.modell_fehlt(e) for e in weg], [True] * len(weg))
        self.assertEqual([scan.modell_fehlt(e) for e in da], [False] * len(da))

    def test_a_card_lent_past_the_wait_is_the_model_failing(self):
        cfg = scan.Config(model_url="http://127.0.0.1:1/v1", model_lease="http://127.0.0.1:1/api/model-lease", model_wait_s=0)
        alt = scan.karte_vergeben
        scan.karte_vergeben = lambda cfg: "Mira hält die Grafikkarte im Modus spiel"
        self.addCleanup(setattr, scan, "karte_vergeben", alt)
        with self.assertRaises(scan.ModellWeg):
            scan.modell(cfg)([])

    def test_the_probe_can_fail(self):
        cfg = scan.Config(model_url="http://127.0.0.1:1/v1", model_lease="http://127.0.0.1:1/api/model-lease")
        alt = scan.http_json, scan.karte_vergeben
        self.addCleanup(lambda: (setattr(scan, "http_json", alt[0]), setattr(scan, "karte_vergeben", alt[1])))
        antworten = {}
        scan.karte_vergeben = lambda cfg: antworten.get("karte", "")

        def http_json(url, method="GET", key="", body=None, timeout=30):
            self.assertEqual((url, method), ("http://127.0.0.1:1/v1/models", "GET"))
            if isinstance(antworten["models"], Exception):
                raise antworten["models"]
            return antworten["models"]
        scan.http_json = http_json
        # the lease's catalogue lists the household model even when the router behind it is down
        antworten["models"] = {"object": "list", "data": [{"object": "model", "id": "haushalt", "allowed_in_mode": True}]}
        self.assertTrue(scan.modell_antwortet(cfg))
        antworten["models"] = {"object": "list", "data": [{"object": "model", "id": "haushalt", "allowed_in_mode": True, "status": {"value": "unloaded"}}]}
        self.assertEqual(scan.modell_antwortet(cfg), "")
        antworten["models"] = ConnectionRefusedError(111, "Connection refused")
        self.assertIn("Connection refused", scan.modell_antwortet(cfg))
        antworten["models"] = {"object": "list", "data": [{"object": "model", "id": "haushalt", "allowed_in_mode": True, "status": {}}]}
        antworten["karte"] = "Mira hält die Grafikkarte im Modus spiel"
        self.assertEqual(scan.modell_antwortet(cfg), "Mira hält die Grafikkarte im Modus spiel")
        self.assertTrue(scan.modell_antwortet(scan.Config()))


class Einrichtung(unittest.TestCase):
    def test_the_host_network_reaches_the_lease_on_loopback(self):
        cfg = scan.Config.from_env({"MODEL_URL": "http://host.containers.internal:11435/v1/", "MODEL_LEASE": "http://host.containers.internal:11435/api/model-lease",
                                    "NOTIFY_PERSON": "papa", "SCAN_AREA": "210x297", "SCAN_DUPLEX": "false"})
        self.assertEqual((cfg.model_url, cfg.model_lease), ("http://127.0.0.1:11435/v1", "http://127.0.0.1:11435/api/model-lease"))
        self.assertEqual((cfg.notify, cfg.area, cfg.duplex), ("papa", (210.0, 297.0), False))
        self.assertEqual(scan.Config.from_env({"NOTIFY_PERSON": "papa", "SCAN_NOTIFY": "mama"}).notify, "mama")

    def test_a_network_scanner_lands_in_its_backends_config_once(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "epson2.conf"), "w") as f:
                f.write("usb\n")
            for _ in range(2):
                scan.sane_netz("epson2:net:192.0.2.7", d)
            with open(os.path.join(d, "epson2.conf")) as f:
                self.assertEqual(f.read().count("net 192.0.2.7"), 1)

    def test_epson2_searches_the_network_once_told(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "epson2.conf"), "w") as f:
                f.write("usb\n#net autodiscovery\n")
            for _ in range(2):
                scan.sane_suche(d)
            with open(os.path.join(d, "epson2.conf")) as f:
                self.assertEqual(f.read().count("\nnet autodiscovery\n"), 1)

    def test_the_lans_neighbours_are_the_complete_entries_on_the_default_route(self):
        with tempfile.TemporaryDirectory() as d:
            schreib(os.path.join(d, "arp"), (
                "IP address       HW type     Flags       HW address            Mask     Device\n"
                "192.0.2.87       0x1         0x2         64:eb:8c:00:00:01     *        eth0\n"
                "192.0.2.1        0x1         0x2         00:00:5e:00:53:01     *        eth0\n"
                "192.0.2.99       0x1         0x0         00:00:00:00:00:00     *        eth0\n"
                "10.88.0.5        0x1         0x2         0a:58:0a:58:00:05     *        podman0\n"
                "192.0.2.87       0x1         0x2         64:eb:8c:00:00:01     *        eth0\n").encode())
            schreib(os.path.join(d, "route"), (
                "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
                "eth0\t00000000\t010200C0\t0003\t0\t0\t100\t00000000\n"
                "podman0\t0000580A\t00000000\t0001\t0\t0\t0\t0000FFFF\n").encode())
            self.assertEqual(scan.nachbarn(os.path.join(d, "arp"), os.path.join(d, "route")), ["192.0.2.87", "192.0.2.1"])
            self.assertEqual(scan.nachbarn(os.path.join(d, "fehlt"), os.path.join(d, "route")), [])

    def test_a_device_names_where_to_knock(self):
        self.assertEqual(scan.adresse("epson2:net:192.0.2.87"), ("192.0.2.87", 1865))
        self.assertEqual(scan.adresse("escl:https://192.0.2.9:443"), ("192.0.2.9", 443))
        self.assertEqual(scan.adresse("escl:http://192.0.2.9"), ("192.0.2.9", 80))
        self.assertIsNone(scan.adresse("airscan:e0:Brother ADS-4300N"))

    def test_the_scanner_reason_is_never_batch_terminated(self):
        err = "Scanned page 4. (scanner status = 5)\nscanimage: sane_start: Error during device I/O\nscanimage: Batch terminated, 5 pages scanned\n"
        self.assertEqual(scan.scanner_grund(err), "sane_start: Error during device I/O")


if __name__ == "__main__":
    unittest.main()
