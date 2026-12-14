"""AN Bills - photograph a bill or warranty card, keep it on the NAS, find it again by typing.

Python standard library, plus Pillow when present (finds the paper in a photo before reading it).
Needs the `tesseract` (OCR) and `pdftotext` / `pdftoppm` programs for reading bills; without them
bills are still saved, just not read.

Layout on disk (BILLS_DIR, default /data/Bills):
  Bills/2026/12/2026-12-14_Safari-Bag-House_ab12cd_p1.jpg   the photo or PDF (one file per page)
  Bills/2026/12/2026-12-14_Safari-Bag-House_ab12cd.txt      what was read from it (for search on the NAS)
  Bills/index.json                                          the list of all bills (rebuilt from nothing if lost)
  Bills/_deleted/                                           deleted bills are moved here, never erased
"""
import json, os, re, sys, time, uuid, base64, shutil, threading, queue, subprocess, datetime, mimetypes, tempfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
try:
    from PIL import Image, ImageOps, ImageFilter
except Exception:  # Pillow missing: whole-photo reading only
    Image = None

WWW = os.environ.get("WWW_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "www"))
BILLS = os.environ.get("BILLS_DIR", "/data/Bills")
PORT = int(os.environ.get("PORT", "8080"))
MAX_BODY = 40 * 1024 * 1024
NOCACHE = ("index.html", "sw.js", "manifest.webmanifest", "version.json")
LOCK = threading.RLock()
OCRQ = queue.Queue()
OCR_VER = 3          # bump when reading gets better: older bills are read again in the background
os.environ.setdefault("OMP_THREAD_LIMIT", "2")   # keep tesseract from taking every NAS core
INDEX = os.path.join(BILLS, "index.json")

os.makedirs(BILLS, exist_ok=True)

# ------------------------------------------------------------------ index
def load_index():
    try:
        with open(INDEX, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except Exception:
        return []

DB = load_index()

def save_index():
    tmp = INDEX + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(DB, f, ensure_ascii=False, indent=1)
    os.replace(tmp, INDEX)

def find(bid):
    for b in DB:
        if b["id"] == bid:
            return b
    return None

def public(b):
    o = {k: v for k, v in b.items() if k != "text"}
    o["textLen"] = len(b.get("text") or "")
    o["pages"] = [{"url": "/files/" + p["path"], "mime": p["mime"], "thumb": ("/files/" + p["thumb"]) if p.get("thumb") else None} for p in b["pages"]]
    return o

# ------------------------------------------------------------------ reading bills
BRANDS = """Safari|VIP|American Tourister|Samsonite|Skybags|Aristocrat|Wildcraft|Samsung|LG|Sony|Apple|iPhone|MacBook|Whirlpool|Voltas|Daikin|
Blue Star|Hitachi|Lloyd|Carrier|O General|Bosch|Siemens|Philips|Havells|Bajaj|Crompton|Orient|Usha|Atomberg|Godrej|Dell|HP|Lenovo|Asus|Acer|
Xiaomi|Redmi|OnePlus|Vivo|Oppo|Realme|Motorola|Nokia|Titan|Fastrack|Casio|Fossil|boAt|JBL|Bose|Marantz|Denon|Yamaha|Onkyo|Polk|KEF|Sennheiser|
Prestige|Hawkins|Pigeon|Butterfly|Preethi|Kent|Aquaguard|Eureka Forbes|Livpure|IFB|Haier|Panasonic|Sharp|TCL|Hisense|Vu|Nike|Adidas|Puma|Reebok|
Bata|Woodland|Red Tape|Skechers|Croma|Reliance Digital|Vijay Sales|Decathlon|IKEA|Asian Paints|Kajaria|Jaquar|Hindware|Cera|Polycab|Anchor|Legrand|
Schneider|Crabtree|Luminous|Exide|Amaron|Microtek|V-Guard|Epson|Canon|Brother|BenQ|ViewSonic|JVC|Optoma|Logitech|Seagate|WD|Western Digital|
SanDisk|Synology|TP-Link|D-Link|Netgear|Hero|Honda|Bajaj Auto|TVS|Maruti|Hyundai|Tata|Mahindra|Toyota|Kia|MG|Royal Enfield|Ather|Ola""".replace("\n", "")
R_BRAND = re.compile(r"(?<![A-Za-z])(" + BRANDS + r")(?![A-Za-z])", re.I)
BRAND_CANON = {b.lower(): b for b in BRANDS.split("|")}
MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
SKIP_SHOP = re.compile(r"^(tax\s*invoice|invoice|retail\s*invoice|bill(\s*of\s*supply)?|cash\s*memo|original|duplicate|gstin?|gst\b|estimate|receipt|"
                       r"welcome|thank|customer|copy|page\s*\d|date|time|no\b|ph|mob|tel|www|http|email|you\s*have\s*saved|pos\b|"
                       r"(acti)?\w{0,4}vate\s*warr|warrant|scan\s*to|register|by\s*scanning|place\s*of\s*supply|store\b|cashier)", re.I)

def run(cmd, timeout=150):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.stdout.decode("utf-8", "replace")
    except Exception as e:
        print("run failed", cmd[0], e, flush=True)
        return ""

def have(prog):
    return shutil.which(prog) is not None

def read_file(path, mime):
    """Return the text printed on a bill page."""
    if mime == "application/pdf":
        txt = run(["pdftotext", "-layout", "-l", "5", path, "-"]) if have("pdftotext") else ""
        if len(re.sub(r"\s", "", txt)) >= 25:
            return txt
        if not (have("pdftoppm") and have("tesseract")):
            return txt
        out = []
        with tempfile.TemporaryDirectory() as td:
            run(["pdftoppm", "-r", "170", "-gray", "-png", "-f", "1", "-l", "3", path, os.path.join(td, "p")])
            for f in sorted(os.listdir(td)):
                out.append(run(["tesseract", os.path.join(td, f), "stdout", "-l", "eng", "--psm", "3"]))
        return "\n".join(out)
    if have("tesseract"):
        return ocr_photo(path)
    return ""

def tess(path, psm=3):
    return run(["tesseract", path, "stdout", "-l", "eng", "--psm", str(psm)], timeout=240)

def paper_boxes(g):
    """Bright areas big enough to be a bill, receipt or warranty card (photo usually has a dark background,
    a hand, a bedsheet...). Tried at three brightness levels so paper next to a hand is still found alone."""
    W = 160
    sc = g.width / W
    H = max(1, int(g.height / sc))
    sm = g.resize((W, H), Image.BILINEAR).filter(ImageFilter.MedianFilter(3))
    px = sm.load()
    tot = W * H
    found = []
    for thr in (150, 180, 205):
        seen = bytearray(tot)
        for y in range(H):
            for x in range(W):
                if seen[y * W + x] or px[x, y] < thr:
                    continue
                st = [(x, y)]; seen[y * W + x] = 1; n = 0; x0 = x1 = x; y0 = y1 = y
                while st:
                    cx, cy = st.pop(); n += 1
                    if cx < x0: x0 = cx
                    if cx > x1: x1 = cx
                    if cy < y0: y0 = cy
                    if cy > y1: y1 = cy
                    for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                        if 0 <= nx < W and 0 <= ny < H and not seen[ny * W + nx] and px[nx, ny] >= thr:
                            seen[ny * W + nx] = 1; st.append((nx, ny))
                if n > tot * 0.02 and (x1 - x0) > W * 0.12 and (y1 - y0) > H * 0.06 and n < tot * 0.92:
                    m = 3
                    found.append((max(0, int((x0 - m) * sc)), max(0, int((y0 - m) * sc)),
                                  min(g.width, int((x1 + m + 1) * sc)), min(g.height, int((y1 + m + 1) * sc))))
    boxes = []
    for b in sorted(found, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])):
        if all(iou(b, k) < 0.97 for k in boxes):
            boxes.append(b)
    return boxes[:5]

def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0])); iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua else 0

def ocr_photo(path):
    """Read every bit of text on a photo: each piece of paper on its own (cropped, enlarged, contrast up),
    then the whole photo. The texts are joined, so search finds a word if any pass read it."""
    if Image is None:
        return tess(path)
    try:
        im = ImageOps.exif_transpose(Image.open(path)).convert("L")
    except Exception as e:
        print("photo open failed", path, e, flush=True)
        return tess(path)
    if max(im.size) > 3600:
        f = 3600 / max(im.size)
        im = im.resize((int(im.width * f), int(im.height * f)), Image.LANCZOS)
    out = []
    with tempfile.TemporaryDirectory() as td:
        def read(img, psm=3):
            p = os.path.join(td, "x.png"); img.save(p)
            return tess(p, psm)
        try:
            boxes = paper_boxes(im)
        except Exception as e:
            print("paper search failed", e, flush=True); boxes = []
        for b in boxes:
            c = im.crop(b)
            k = min(2.0, (16e6 / (c.width * c.height)) ** 0.5)   # enlarge small print, but stay under ~16 MP
            if k > 1.05:
                c = c.resize((int(c.width * k), int(c.height * k)), Image.LANCZOS)
            c = ImageOps.autocontrast(c, cutoff=1)
            out.append(read(c, 6))   # one block of text: best for receipts
            out.append(read(c, 3))   # columns: best for cards and A4 bills
        k = min(2.0, 3600 / max(im.size))
        whole = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS) if k > 1.05 else im
        out.append(read(whole))
        if not boxes:
            out.append(read(whole, 11))
    return "\n\f\n".join(t.strip() for t in out if t and t.strip())   # \f = one reading pass

def parse_date(text):
    t = text
    cands = []
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(\d{4}|\d{2})(?!\d)", t):
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        cands.append((m.start(), y, mo, d))
    for m in re.finditer(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s.-]*([A-Za-z]{3,9})[\s.,'-]*(\d{4}|\d{2})(?!\d)", t):
        mo = MONTHS.get(m.group(2)[:3].lower())
        if mo:
            y = int(m.group(3)); y = y + 2000 if y < 100 else y
            cands.append((m.start(), y, mo, int(m.group(1))))
    for m in re.finditer(r"(?<![A-Za-z])([A-Za-z]{3,9})[\s.]*(\d{1,2}),?\s*(\d{4})(?!\d)", t):
        mo = MONTHS.get(m.group(1)[:3].lower())
        if mo:
            cands.append((m.start(), int(m.group(3)), mo, int(m.group(2))))
    for m in re.finditer(r"(?<!\d)(20\d\d)\s*[./-]\s*(\d{1,2})\s*[./-]\s*(\d{1,2})(?!\d)", t):
        cands.append((m.start(), int(m.group(1)), int(m.group(2)), int(m.group(3))))
    now = datetime.date.today()
    for _, y, mo, d in sorted(cands):
        try:
            dt = datetime.date(y, mo, d)
        except ValueError:
            continue
        if datetime.date(2008, 1, 1) <= dt <= now + datetime.timedelta(days=2):
            return dt.isoformat()
    return None

R_MONEY = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+\.\d{2}|\d{2,7})(?![\d])")
R_TOTAL = re.compile(r"(grand\s*total|net\s*(amount|payable|total)|total\s*(amount|payable|value|rs|inr)?|amount\s*(payable|due|paid)|invoice\s*value|bill\s*amount|to\s*pay)", re.I)

def money(s):
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None

def parse_amount(text):
    best = None
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if R_TOTAL.search(ln) and not re.search(r"sub\s*total|total\s*(qty|quantity|items?)|discount|tax\b|gst|round|sav(ed|ing)|gross|mrp|taxable", ln, re.I):
            seg = ln + " " + (lines[i + 1] if i + 1 < len(lines) and not R_MONEY.search(ln[R_TOTAL.search(ln).end():]) else "")
            vals = [money(v) for v in R_MONEY.findall(seg[R_TOTAL.search(seg).end():] if R_TOTAL.search(seg) else seg)]
            vals = [v for v in vals if v and 1 <= v < 5_000_000 and not (1990 <= v <= 2100 and float(v).is_integer())]
            if vals:
                v = max(vals)
                best = v if best is None else max(best, v)
    if best is None:
        vals = []
        for ln in lines:
            if re.search(r"₹|rs\.?|inr|amount|price|mrp", ln, re.I) and not re.search(r"sav(ed|ing)|discount|gross|mrp", ln, re.I):
                vals += [money(v) for v in R_MONEY.findall(ln)]
        vals = [v for v in vals if v and 10 <= v < 5_000_000 and not (1990 <= v <= 2100 and float(v).is_integer())]
        if vals:
            best = max(vals)
    return best

R_WARR = [
    re.compile(r"(\d{1,2})\s*(?:\+\s*\d{1,2}\s*)?(years?|yrs?|months?|mths?)\s*(?:of\s*)?(?:comprehensive\s*|standard\s*|manufacturer'?s?\s*|limited\s*)?(?:warranty|warrantee|guarantee)", re.I),
    re.compile(r"(?:warranty|guarantee)\s*(?:period|for|of|valid\s*for)?\s*[:\-]?\s*(\d{1,2})\s*(years?|yrs?|months?|mths?)", re.I),
]

def parse_warranty(text):
    for rx in R_WARR:
        m = rx.search(text)
        if m:
            n = int(m.group(1)); unit = m.group(2).lower()
            months = n * 12 if unit.startswith("y") else n
            if 1 <= months <= 180:
                return months
    return None

KNOWN_SHOPS = ["Smart Bazaar", "Reliance Digital", "Reliance Trends", "Reliance Smart", "Croma", "Vijay Sales", "DMart",
               "Lifestyle", "Shoppers Stop", "Pantaloons", "Westside", "Decathlon", "Amazon", "Flipkart", "Tata Cliq",
               "Myntra", "Nykaa", "Big Bazaar", "Spencer", "More Retail", "Apple Store", "Samsung Plaza", "Sangeetha",
               "Poorvika", "Bajaj Electronics", "Ikea", "Home Centre", "Max Fashion", "Zudio", "Trends", "Lulu"]
R_KNOWN = re.compile(r"(?<![A-Za-z])(" + "|".join(re.escape(x).replace(r"\ ", r"\s*") for x in KNOWN_SHOPS) + r")(?![A-Za-z])", re.I)

def close_known(s):
    """'SMARy BAZAAn' -> 'Smart Bazaar' (a known shop name read with a few mistakes)."""
    c = re.sub(r"[^a-z]", "", s.lower())
    for x in KNOWN_SHOPS:
        k = x.replace(" ", "").lower()
        w1 = re.sub(r"[^a-z]", "", (s.split() or [""])[0].lower())
        f1 = x.split()[0].lower()
        if (len(k) >= 5 and abs(len(c) - len(k)) <= 3 and lev(c, k, max(1, len(k) // 4)) <= max(1, len(k) // 4)
                and lev(w1, f1, 1) <= 1):   # the first word must match too (Vijay is not Bajaj)
            return x
    return None

def parse_shop(text):
    m = R_KNOWN.search(text)
    if m:
        k = re.sub(r"\s+", "", m.group(1)).lower()
        for x in KNOWN_SHOPS:
            if x.replace(" ", "").lower() == k:
                return x
    for ln in text.splitlines()[:14]:
        s = re.sub(r"[^A-Za-z0-9&'.,\- ]", " ", ln)
        s = re.sub(r"\s+", " ", s).strip(" .,-")
        letters = re.sub(r"[^A-Za-z]", "", s)
        if len(letters) < 4 or SKIP_SHOP.match(s) or re.search(r"\d{5,}", s):
            continue
        if sum(1 for w in s.split() if len(w) == 1) > 3:
            continue
        words = [w for w in re.findall(r"[A-Za-z]{3,}", s)]
        if not words or sum(1 for w in words if re.search(r"[aeiouyAEIOUY]", w)) < max(1, len(words) * 0.6):
            continue   # OCR noise such as "nritr J"
        return close_known(s) or s[:48]
    return None

def add_months(iso, months):
    d = datetime.date.fromisoformat(iso)
    y, m = divmod(d.month - 1 + months, 12)
    y += d.year; m += 1
    day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
    return datetime.date(y, m, day).isoformat()

def extract(text):
    brands = []
    for m in R_BRAND.finditer(text.replace("|", "l")):   # OCR often reads L as |
        b = BRAND_CANON.get(m.group(1).lower(), m.group(1))
        if b not in brands:
            brands.append(b)
    return {"shop": parse_shop(text), "date": parse_date(text), "amount": parse_amount(text),
            "warrantyMonths": parse_warranty(text), "brands": brands[:6]}

def vote(parts):
    """A photo is read several ways; OCR noise differs each time, the real facts repeat.
    So each fact is what most readings agree on (shop names from the known list always win)."""
    if not parts:
        return extract("")
    if len(parts) == 1:
        return extract(parts[0])
    es = [extract(p) for p in parts]
    out = {}
    for k in ("date", "amount", "warrantyMonths"):
        vals = [e[k] for e in es if e[k] is not None]
        out[k] = max(vals, key=lambda v: (vals.count(v), -vals.index(v))) if vals else None
    shops = [e["shop"] for e in es if e["shop"]]
    known = [x for x in shops if x in KNOWN_SHOPS]
    if known:
        out["shop"] = max(known, key=known.count)
    else:
        rep = [x for x in shops if shops.count(x) >= 2]
        out["shop"] = max(rep, key=rep.count) if rep else None
    cnt = {}
    for e in es:
        for b in e["brands"]:
            cnt[b] = cnt.get(b, 0) + 1
    # long brand names read with one mistake (SAFART -> Safari) still count
    toks = set(re.findall(r"[a-z0-9]{4,}", " ".join(parts).lower()))
    for b in BRAND_CANON.values():
        if len(b) >= 6 and b not in cnt and " " not in b:
            bb = b.lower().translate(OCR_SWAP)
            if any(len(t) == len(bb) and lev(bb, t.translate(OCR_SWAP), 1) <= 1 for t in toks):
                cnt[b] = 2   # whole word, same length, one letter wrong
    # short names (LG, WD, boAt) turn up in OCR noise, so they must be read at least twice
    out["brands"] = [b for b, n in sorted(cnt.items(), key=lambda x: -x[1]) if n >= 2 or len(b) >= 5 or len(parts) <= 2][:6]
    return out

def slug(s):
    s = re.sub(r"[^A-Za-z0-9]+", "-", s or "").strip("-")
    return s[:40] or "Bill"

def make_title(f):
    shop, brands = f.get("shop"), f.get("brands") or []
    if brands:
        if shop and brands[0].lower() not in shop.lower():
            return brands[0] + " · " + shop   # shop is a known name or a line that several readings agree on
        return brands[0]
    return shop or None

def write_sidecar(b):
    base = b["base"]
    lines = ["AN Bills", "Title: " + (b.get("title") or ""), "Saved: " + b["created"], "Bill date: " + (b.get("date") or ""),
             "Shop: " + (b.get("shop") or ""), "Brands: " + ", ".join(b.get("brands") or []),
             "Amount: " + (("%.2f" % b["amount"]) if b.get("amount") else ""),
             "Warranty until: " + (b.get("warrantyUntil") or ""), "Note: " + (b.get("note") or ""),
             "Files: " + ", ".join(p["path"] for p in b["pages"]), "", "---- text read from the bill ----", b.get("text") or ""]
    p = os.path.join(BILLS, base + ".txt")
    with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

def rename_bill(b, title):
    """Give the files a readable name: 2026-12-14_Safari-Bag-House_ab12cd_p1.jpg"""
    folder = os.path.dirname(b["base"])
    newbase = os.path.join(folder, "%s_%s_%s" % ((b.get("date") or b["created"])[:10], slug(title), b["id"]))
    if newbase == b["base"]:
        return
    for p in b["pages"]:
        for key in ("path", "thumb"):
            old = p.get(key)
            if not old:
                continue
            new = old.replace(os.path.basename(b["base"]), os.path.basename(newbase), 1)
            try:
                os.replace(os.path.join(BILLS, old), os.path.join(BILLS, new))
                p[key] = new
            except OSError as e:
                print("rename failed", old, e, flush=True)
    oldtxt = os.path.join(BILLS, b["base"] + ".txt")
    if os.path.exists(oldtxt):
        try:
            os.remove(oldtxt)
        except OSError:
            pass
    b["base"] = newbase

def process(bid):
    with LOCK:
        b = find(bid)
        if not b:
            return
        pages = [dict(p) for p in b["pages"]]
        b["status"] = "reading"
    texts = []
    for p in pages:
        texts.append(read_file(os.path.join(BILLS, p["path"]), p["mime"]))
    text = "\n\n".join(t.replace("\f", "").strip() for t in texts if t and t.strip())
    # page 1 decides shop/date/amount/warranty; later pages only fill what page 1 did not have
    f = {"shop": None, "date": None, "amount": None, "warrantyMonths": None, "brands": []}
    for t in texts:
        e = vote([x for x in (t or "").split("\f") if x.strip()])
        for k in ("shop", "date", "amount", "warrantyMonths"):
            if f[k] is None and e[k] is not None:
                f[k] = e[k]
        f["brands"] += [x for x in e["brands"] if x not in f["brands"]]
    f["brands"] = f["brands"][:6]
    with LOCK:
        b = find(bid)
        if not b:
            return
        b["text"] = text
        b["shop"] = f["shop"]; b["brands"] = f["brands"]; b["amount"] = f["amount"]
        b["date"] = f["date"] or b["created"][:10]
        b["dateFound"] = bool(f["date"])
        b["warrantyMonths"] = f["warrantyMonths"]
        b["warrantyUntil"] = add_months(b["date"], f["warrantyMonths"]) if f["warrantyMonths"] else b.get("warrantyUntilManual")
        if not b.get("titleManual"):
            b["title"] = make_title(f) or ("Bill " + b["created"][:10])
            rename_bill(b, b["title"] if make_title(f) else "Bill")
        b["status"] = "done" if text else ("unread" if not have("tesseract") else "notext")
        b["readAt"] = now_iso()
        b["ocrVer"] = OCR_VER
        write_sidecar(b)
        save_index()
    print("read", bid, "->", b.get("title"), b.get("date"), b.get("amount"), b.get("warrantyUntil"), len(text), "chars", flush=True)

def worker():
    while True:
        bid = OCRQ.get()
        try:
            time.sleep(0.4)  # let quick follow-up pages arrive first
            pending = {bid}
            while True:
                try:
                    pending.add(OCRQ.get_nowait())
                except queue.Empty:
                    break
            for x in pending:
                process(x)
        except Exception as e:
            print("process error", bid, e, flush=True)

def now_iso():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

# ------------------------------------------------------------------ saving
EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/heic": ".heic", "application/pdf": ".pdf"}

def decode_data_url(s):
    m = re.match(r"data:([\w/+.-]+)?(;base64)?,(.*)$", s or "", re.S)
    if not m:
        raise ValueError("bad file data")
    raw = base64.b64decode(m.group(3)) if m.group(2) else unquote(m.group(3)).encode()
    return (m.group(1) or "application/octet-stream").lower(), raw

def add_page(b, mime, raw, thumb_raw):
    n = len(b["pages"]) + 1
    path = "%s_p%d%s" % (b["base"], n, EXT[mime])
    full = os.path.join(BILLS, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(raw)
    page = {"path": path, "mime": mime, "size": len(raw)}
    if thumb_raw:
        tp = "%s_p%d_thumb.jpg" % (b["base"], n)
        with open(os.path.join(BILLS, tp), "wb") as f:
            f.write(thumb_raw)
        page["thumb"] = tp
    b["pages"].append(page)

def create_or_add(body, bid=None):
    mime, raw = decode_data_url(body.get("file"))
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime not in EXT:
        raise ValueError("Only photos (JPEG/PNG) and PDF files can be saved")
    if len(raw) < 200:
        raise ValueError("The file is empty")
    thumb = None
    if body.get("thumb"):
        try:
            tm, thumb = decode_data_url(body["thumb"])
            if tm not in ("image/jpeg", "image/jpg") or len(thumb) > 400_000:
                thumb = None
        except Exception:
            thumb = None
    with LOCK:
        if bid:
            b = find(bid)
            if not b:
                raise KeyError("bill not found")
            if len(b["pages"]) >= 30:
                raise ValueError("A bill can have at most 30 pages")
        else:
            now = datetime.datetime.now()
            nid = uuid.uuid4().hex[:6]
            while find(nid):
                nid = uuid.uuid4().hex[:6]
            base = "%04d/%02d/%s_%s_%s" % (now.year, now.month, now.strftime("%Y-%m-%d"), now.strftime("%H%M%S"), nid)
            b = {"id": nid, "created": now_iso(), "base": base, "pages": [], "title": "Reading the bill…", "status": "queued",
                 "shop": None, "brands": [], "amount": None, "date": now.strftime("%Y-%m-%d"), "warrantyMonths": None,
                 "warrantyUntil": None, "note": "", "text": ""}
            DB.insert(0, b)
        add_page(b, mime, raw, thumb)
        b["status"] = "queued"
        save_index()
    OCRQ.put(b["id"])
    return b

# ------------------------------------------------------------------ search
def norm(s):
    return re.sub(r"\s+", " ", (s or "").lower())

def haystack(b):
    return norm(" ".join([b.get("title") or "", b.get("shop") or "", " ".join(b.get("brands") or []), b.get("note") or "",
                          b.get("date") or "", b.get("created") or "", ("%.2f" % b["amount"]) if b.get("amount") else "",
                          (b.get("text") or "").replace("|", "l")]))

HCACHE = {}

def hay(b):
    """(text, text without spaces/punctuation, set of words) for a bill, cached until the bill changes."""
    sig = (b.get("readAt"), b.get("title"), b.get("note"), b.get("shop"), len(b.get("text") or ""), b.get("date"))
    c = HCACHE.get(b["id"])
    if c and c[0] == sig:
        return c[1]
    h = haystack(b)
    v = (h, re.sub(r"[^a-z0-9]", "", h), set(re.findall(r"[a-z0-9]{3,}", h)))
    HCACHE[b["id"]] = (sig, v)
    return v

OCR_SWAP = str.maketrans("0158|$", "olsblS".lower())

def near_token(ww, t):
    """ww (OCR-normalised query word) is printed as token t with one mistake (two for long words):
    safari ~ safart, 5afari, saferi, safaribags."""
    k = 1 if len(ww) < 8 else 2
    tt = t.translate(OCR_SWAP)
    if ww in tt:
        return True
    L = len(ww)
    if len(tt) < L - k or not (tt[0] == ww[0] or tt[1:2] == ww[1:2]):
        return False
    if len(tt) <= L + k and lev(ww, tt, k) <= k:
        return True
    return any(lev(ww, tt[:n], k) <= k for n in (L - 1, L, L + 1) if 3 <= n <= len(tt))

FUZZ = {"key": None, "vocab": {}, "memo": {}}

def fuzzy_ids(w):
    """ids of bills that have w printed with a small reading mistake."""
    key = tuple((b["id"], HCACHE.get(b["id"], (None,))[0]) for b in DB)
    if FUZZ["key"] != key:
        vocab = {}
        for b in DB:
            for t in hay(b)[2]:
                vocab.setdefault(t, set()).add(b["id"])
        FUZZ.update(key=key, vocab=vocab, memo={})
    if w not in FUZZ["memo"]:
        ww = w.translate(OCR_SWAP)
        ids = set()
        for t, bs in FUZZ["vocab"].items():
            if near_token(ww, t):
                ids |= bs
        FUZZ["memo"][w] = ids
    return FUZZ["memo"][w]

def lev(a, b, k):
    if abs(len(a) - len(b)) > k:
        return k + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        best = i
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if cur[j] < best:
                best = cur[j]
        if best > k:
            return k + 1
        prev = cur
    return prev[-1]

def search(q, limit=300):
    """Every word must be on the bill: printed exactly, glued to another word (safaribags), or with a small
    reading mistake (SAFART). Exact matches come first."""
    q = norm(q).strip()
    if not q:
        return DB[:limit]
    words = [w for w in re.split(r"\s+", q) if w]
    for b in DB:
        hay(b)
    scored = []
    for b in DB:
        h, hc, tokens = hay(b)
        fuzzy_hits = 0
        good = True
        for w in words:
            wc = re.sub(r"[^a-z0-9]", "", w)
            if w in h or (len(wc) >= 3 and wc in hc):
                continue
            if len(wc) >= 4 and not wc.isdigit() and b["id"] in fuzzy_ids(wc):
                fuzzy_hits += 1
                continue
            good = False
            break
        if good:
            head = norm((b.get("title") or "") + " " + (b.get("note") or "") + " " + " ".join(b.get("brands") or []))
            score = sum(3 for w in words if w in head) + sum(h.count(w) for w in words) * 0.1 - fuzzy_hits * 5
            scored.append((-score, b["created"], b))
    scored.sort(key=lambda x: (x[0], [-ord(c) for c in x[1]]))
    return [x[2] for x in scored[:limit]]

# ------------------------------------------------------------------ http
class H(BaseHTTPRequestHandler):
    server_version = "ANBills/1.0"

    def log_message(self, fmt, *args):
        if "/api/" in (args[0] if args else ""):
            sys.stdout.write("%s %s\n" % (self.address_string(), fmt % args))

    def send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("The file is too big (max 30 MB)")
        return json.loads(self.rfile.read(n) or b"{}")

    def send_file(self, full, cache):
        try:
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            return self.send_json({"error": "not found"}, 404)
        ct = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".webmanifest"):
            ct = "application/manifest+json"
        if ct.startswith("text/") or ct in ("application/javascript", "application/json"):
            ct += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        if p == "/api/health":
            return self.send_json({"ok": True, "bills": len(DB), "ocr": have("tesseract"), "pdf": have("pdftotext")})
        if p == "/api/bills":
            q = (parse_qs(u.query).get("q") or [""])[0]
            with LOCK:
                res = [public(b) for b in search(q)]
            return self.send_json({"bills": res, "total": len(DB)})
        m = re.match(r"^/api/bills/([0-9a-f]{6})$", p)
        if m:
            with LOCK:
                b = find(m.group(1))
                if not b:
                    return self.send_json({"error": "not found"}, 404)
                o = public(b); o["text"] = b.get("text") or ""
            return self.send_json(o)
        if p.startswith("/files/"):
            rel = os.path.normpath(unquote(p[len("/files/"):])).lstrip("/")
            if rel.startswith("..") or rel.startswith("_deleted") or rel.endswith(".json"):
                return self.send_json({"error": "not found"}, 404)
            return self.send_file(os.path.join(BILLS, rel), "private, max-age=31536000, immutable")
        rel = p.lstrip("/") or "index.html"
        rel = os.path.normpath(rel)
        if rel.startswith("..") or rel.startswith("/"):
            return self.send_json({"error": "not found"}, 404)
        full = os.path.join(WWW, rel)
        if not os.path.isfile(full):
            full = os.path.join(WWW, "index.html")
        name = os.path.basename(full)
        return self.send_file(full, "no-cache" if name in NOCACHE else "public, max-age=86400")

    def do_POST(self):
        p = urlparse(self.path).path
        try:
            if p == "/api/bills":
                b = create_or_add(self.body_json())
                with LOCK:
                    return self.send_json(public(b), 201)
            m = re.match(r"^/api/bills/([0-9a-f]{6})/pages$", p)
            if m:
                b = create_or_add(self.body_json(), m.group(1))
                with LOCK:
                    return self.send_json(public(b), 201)
            m = re.match(r"^/api/bills/([0-9a-f]{6})/read-again$", p)
            if m:
                with LOCK:
                    if not find(m.group(1)):
                        return self.send_json({"error": "not found"}, 404)
                OCRQ.put(m.group(1))
                return self.send_json({"ok": True})
        except KeyError as e:
            return self.send_json({"error": str(e)}, 404)
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        except Exception as e:
            print("POST error", e, flush=True)
            return self.send_json({"error": "Could not save: %s" % e}, 500)
        return self.send_json({"error": "not found"}, 404)

    def do_PATCH(self):
        m = re.match(r"^/api/bills/([0-9a-f]{6})$", urlparse(self.path).path)
        if not m:
            return self.send_json({"error": "not found"}, 404)
        try:
            body = self.body_json()
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)
        with LOCK:
            b = find(m.group(1))
            if not b:
                return self.send_json({"error": "not found"}, 404)
            if "title" in body:
                t = re.sub(r"\s+", " ", str(body["title"] or "")).strip()[:80]
                if t:
                    b["title"] = t; b["titleManual"] = True
                    rename_bill(b, t)
            if "note" in body:
                b["note"] = str(body["note"] or "")[:300]
            if "warrantyUntil" in body:
                w = str(body["warrantyUntil"] or "")
                if w == "" or re.match(r"^\d{4}-\d{2}-\d{2}$", w):
                    b["warrantyUntil"] = w or None; b["warrantyUntilManual"] = w or None
            write_sidecar(b)
            save_index()
            return self.send_json(public(b))

    def do_DELETE(self):
        m = re.match(r"^/api/bills/([0-9a-f]{6})$", urlparse(self.path).path)
        if not m:
            return self.send_json({"error": "not found"}, 404)
        with LOCK:
            b = find(m.group(1))
            if not b:
                return self.send_json({"error": "not found"}, 404)
            dest = os.path.join(BILLS, "_deleted")
            os.makedirs(dest, exist_ok=True)
            files = [p["path"] for p in b["pages"]] + [p["thumb"] for p in b["pages"] if p.get("thumb")] + [b["base"] + ".txt"]
            for rel in files:
                src = os.path.join(BILLS, rel)
                if os.path.exists(src):
                    try:
                        shutil.move(src, os.path.join(dest, os.path.basename(rel)))
                    except OSError as e:
                        print("delete move failed", rel, e, flush=True)
            with open(os.path.join(dest, b["id"] + ".json"), "w", encoding="utf-8") as f:
                json.dump(b, f, ensure_ascii=False)
            DB.remove(b)
            save_index()
        return self.send_json({"ok": True})


def main():
    # bills that were waiting when the app stopped get read again
    for b in DB:
        if b.get("status") in ("queued", "reading"):
            OCRQ.put(b["id"])
        elif b.get("status") in ("done", "notext") and (b.get("ocrVer") or 1) < OCR_VER:
            OCRQ.put(b["id"])   # read again with the newer, better reader (in the background, one by one)
    threading.Thread(target=worker, daemon=True).start()
    print("AN Bills on port %d, %d bills, OCR %s, PDF %s" % (PORT, len(DB), have("tesseract"), have("pdftotext")), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
