#!/usr/bin/env python3
"""AN Throw Calculator server: serves the web app and a small search API.

    GET /api/search?q=<projector model>   web search (through AN Search) + reading of the spec pages
    GET /api/health                       is the search backend reachable
    everything else                       static files from WWW_DIR

Pure Python standard library (runs on the stock python:3.12-alpine image).
"""
import html
import ipaddress
import json
import mimetypes
import os
import re
import socket
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

PORT = int(os.environ.get("PORT", "8080"))
WWW = os.environ.get("WWW_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "www"))
SEARCH_URL = os.environ.get("SEARCH_URL", "http://host.docker.internal:8856").rstrip("/")
SEARCH_KEY = os.environ.get("SEARCH_KEY", "")
PAGE_TIMEOUT = float(os.environ.get("PAGE_TIMEOUT", "8"))
MAX_PAGES = int(os.environ.get("MAX_PAGES", "8"))
MAX_BYTES = 1_500_000
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

# ------------------------------------------------------------------ safe fetching
def host_is_public(host):
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return bool(infos)


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlparse(newurl)
        if u.scheme not in ("http", "https") or not host_is_public(u.hostname or ""):
            raise HTTPError(newurl, code, "redirect blocked", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = build_opener(SafeRedirect)


def fetch_page(url):
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or not host_is_public(u.hostname):
        return ""
    req = Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                                "Accept-Language": "en"})
    try:
        with OPENER.open(req, timeout=PAGE_TIMEOUT) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "html" not in ctype and "text" not in ctype and "xml" not in ctype:
                return ""
            raw = r.read(MAX_BYTES)
            m = re.search(r"charset=([\w-]+)", ctype)
            enc = m.group(1) if m else "utf-8"
            try:
                return raw.decode(enc, "ignore")
            except LookupError:
                return raw.decode("utf-8", "ignore")
    except (HTTPError, URLError, OSError, ValueError):
        return ""


def to_text(h):
    h = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*?</\1>", " ", h)
    h = re.sub(r"(?s)<[^>]+>", " ", h)
    h = html.unescape(h).replace(" ", " ")
    return re.sub(r"\s+", " ", h)


# ------------------------------------------------------------------ spec extraction
NUM = r"(\d{1,2}(?:\.\d{1,3})?)"
SEP = r"\s*(?::\s*1)?\s*(?:-|–|—|~|to)\s*"
R_THROW_RANGE = re.compile(r"throw\s*(?:ratio|distance ratio)[^0-9]{0,70}?" + NUM + SEP + NUM + r"(?:\s*:\s*1|\s*:1)?", re.I)
R_THROW_ONE = re.compile(r"throw\s*ratio[^0-9]{0,70}?" + NUM + r"\s*:\s*1", re.I)
R_ZOOM = re.compile(r"(?:(\d\.\d{1,2})\s*[x×]\s*(?:optical\s*)?zoom|zoom[^0-9]{0,25}(\d\.\d{1,2})\s*[x×:])", re.I)
R_OFFSET = re.compile(r"(?:vertical\s*|projection\s*)?(?:image\s*)?offset[^0-9]{0,30}(\d{2,3})\s*%(?:\s*(?:±|\+/-|\+-)\s*(\d{1,2})\s*%)?", re.I)
R_SHIFT_BOTH = re.compile(r"(?:vertical\s*)?(?:lens\s*)?shift[^0-9+\u00b1-]{0,60}\+\s*(\d{2,3}(?:\.\d)?)\s*%?\s*(?:/|,|to|and|\u2013|-)?\s*[-\u2212]\s*(\d{2,3}(?:\.\d)?)\s*%", re.I)
R_SHIFT_SYM = re.compile(r"(?:vertical\s*(?:lens\s*)?shift|lens\s*shift)[^0-9+±-]{0,60}(?:±|\+/-|\+-)\s*(\d{2,3}(?:\.\d)?)\s*%", re.I)
R_RES = re.compile(r"\b(\d{3,4})\s*[x×]\s*(\d{3,4})\b")
R_LUM = re.compile(r"\b(\d{1,2},?\d{3})\s*(?:ansi\s*)?(?:lumens|lm)\b", re.I)


def fnum(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def pick_shift(rx, text):
    """First lens-shift match that is not the horizontal shift; ones that say 'vertical' come first."""
    cands = []
    for m in rx.finditer(text):
        ctx = text[max(0, m.start() - 25):m.end()].lower()
        if "horizontal" in ctx:
            continue
        cands.append((0 if "vertical" in ctx else 1, m.start(), m))
    cands.sort(key=lambda c: (c[0], c[1]))
    return cands[0][2] if cands else None


def extract_specs(text):
    sp = {}
    m = R_THROW_RANGE.search(text)
    if m:
        a, b = fnum(m.group(1)), fnum(m.group(2))
        if a and b and 0.2 <= a <= b <= 12 and b / a <= 3.2:
            sp["trMin"], sp["trMax"] = a, b
    if "trMin" not in sp:
        m = R_THROW_ONE.search(text)
        if m:
            a = fnum(m.group(1))
            if a and 0.2 <= a <= 12:
                sp["trMin"] = sp["trMax"] = a
    m = R_ZOOM.search(text)
    if m:
        z = fnum(m.group(1) or m.group(2))
        if z and 1.0 < z <= 3.0:
            sp["zoom"] = z
    both = pick_shift(R_SHIFT_BOTH, text)
    sym = pick_shift(R_SHIFT_SYM, text)
    if both:
        u, d = fnum(both.group(1)), fnum(both.group(2))
        if u is not None and d is not None and 0 <= u <= 300 and 0 <= d <= 300:
            sp["shiftUp"], sp["shiftDown"] = u, d
    elif sym:
        v = fnum(sym.group(1))
        if v is not None and 0 < v <= 300:
            sp["shiftUp"] = sp["shiftDown"] = v
    m = R_OFFSET.search(text)
    if m and "shiftUp" not in sp:
        o = fnum(m.group(1))
        if o and 60 <= o <= 250:
            sp["offPct"] = o
            t = fnum(m.group(2))
            if t is not None and t <= 30:
                sp["offTol"] = t
    for m in R_RES.finditer(text[:200000]):
        w, h = int(m.group(1)), int(m.group(2))
        if w >= 1024 and h >= 600 and 1.2 <= w / h <= 2.0:
            sp["res"] = "%d×%d" % (w, h)
            sp["na"] = round(w / h, 3)
            break
    m = R_LUM.search(text)
    if m:
        lm = int(m.group(1).replace(",", ""))
        if 300 <= lm <= 40000:
            sp["lumens"] = str(lm)
    return sp


def model_token(q):
    toks = re.findall(r"[A-Za-z0-9\-]*\d[A-Za-z0-9\-]*", q)
    toks = [re.sub(r"[^a-z0-9]", "", t.lower()) for t in toks]
    toks = [t for t in toks if len(t) >= 3]
    return max(toks, key=len) if toks else ""


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


PREFER = ("projectorcentral.com", "projectorcentral.", "viewsonic.", "sony.", "jvc.", "epson.", "benq.", "optoma.", "lg.com",
          "panasonic.", "nec", "sharp", "hisense", "samsung.", "xgimi", "bhphotovideo.com", "projectorreviews.com", "projectorscreen.com")


def domain_of(url):
    d = (urlparse(url).hostname or "").lower()
    return d[4:] if d.startswith("www.") else d


# ------------------------------------------------------------------ search
def web_search(query):
    if not SEARCH_KEY:
        raise RuntimeError("search key not configured")
    url = SEARCH_URL + "/search.json?" + urlencode({"engine": "google", "q": query, "num": 10, "api_key": SEARCH_KEY})
    req = Request(url, headers={"User-Agent": "an-throw/1"})
    with build_opener().open(req, timeout=25) as r:
        data = json.loads(r.read(3_000_000).decode("utf-8", "ignore"))
    out = []
    for it in data.get("organic_results", []) or []:
        link = it.get("link") or it.get("url")
        if link:
            out.append({"title": it.get("title") or "", "url": link, "snippet": it.get("snippet") or ""})
    return out


CACHE = OrderedDict()
CACHE_LOCK = threading.Lock()
CACHE_TTL = 6 * 3600


def search_projector(q):
    key = norm(q)
    now = time.time()
    with CACHE_LOCK:
        hit = CACHE.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    queries = [q + " projector specifications throw ratio", q + " projector projectorcentral lens shift offset"]
    seen, cands = set(), []
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(web_search, s) for s in queries]
        errs = 0
        for f in futs:
            try:
                for r in f.result():
                    k = domain_of(r["url"]) + urlparse(r["url"]).path.rstrip("/")
                    if k in seen:
                        continue
                    seen.add(k)
                    cands.append(r)
            except Exception:
                errs += 1
        if errs == len(futs):
            raise RuntimeError("web search is not reachable right now")
    tok = model_token(q)
    words = [norm(w) for w in re.findall(r"[A-Za-z0-9]+", q) if len(w) > 1]

    def pre(r):
        d = domain_of(r["url"])
        s = 0
        if any(p in d for p in PREFER):
            s += 2
        blob = norm(r["title"] + r["url"])
        if tok and tok in blob:
            s += 3
        elif words and all(w in blob for w in words):
            s += 2
        return -s

    cands.sort(key=pre)
    cands = cands[:MAX_PAGES]

    def work(r):
        text = to_text(fetch_page(r["url"]))
        snippet = r["snippet"]
        blob = norm(r["title"] + r["url"] + text[:30000])
        about = bool(tok and tok in blob) if tok else all(w in blob for w in words)
        specs = extract_specs(snippet + " " + text) if about else {}
        sp_snip = extract_specs(snippet) if not specs else {}
        for k, v in sp_snip.items():
            specs.setdefault(k, v)
        return {"title": r["title"], "url": r["url"], "domain": domain_of(r["url"]), "specs": specs, "about": about}

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(work, cands))

    def score(r):
        sp = r["specs"]
        s = len(sp) + (3 if "trMin" in sp else 0) + (1 if any(p in r["domain"] for p in PREFER) else 0)
        return -s

    results.sort(key=score)
    merged = {}
    used = 0
    for r in results:
        if r["specs"].get("trMin"):
            used += 1
            for k, v in r["specs"].items():
                merged.setdefault(k, v)
    if "shiftUp" in merged and "offPct" in merged:
        # a page that gives both is ambiguous: keep the lens shift (projectors with shift list the offset only as a note)
        merged.pop("offPct", None)
        merged.pop("offTol", None)
    if merged:
        merged["from"] = used
    out = {"query": q, "results": [{k: r[k] for k in ("title", "url", "domain", "specs")} for r in results], "merged": merged}
    with CACHE_LOCK:
        CACHE[key] = (now, out)
        while len(CACHE) > 60:
            CACHE.popitem(last=False)
    return out


# ------------------------------------------------------------------ HTTP
NOCACHE = ("index.html", "sw.js", "manifest.webmanifest", "version.json")


class H(BaseHTTPRequestHandler):
    server_version = "an-throw/1"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        if p == "/api/search":
            q = (parse_qs(u.query).get("q") or [""])[0].strip()
            if len(q) < 2 or len(q) > 80:
                return self.send_json(400, {"error": "Type a projector model name."})
            try:
                return self.send_json(200, search_projector(q))
            except Exception as e:  # noqa
                return self.send_json(502, {"error": str(e) or "search failed"})
        if p == "/api/health":
            try:
                req = Request(SEARCH_URL + "/health", headers={"User-Agent": "an-throw/1"})
                with build_opener().open(req, timeout=5) as r:
                    return self.send_json(200, {"ok": True, "search": r.status})
            except Exception as e:  # noqa
                return self.send_json(200, {"ok": False, "error": str(e)})
        if p.endswith("/"):
            p += "index.html"
        rel = os.path.normpath(p.lstrip("/"))
        if rel.startswith("..") or os.path.isabs(rel):
            self.send_error(404)
            return
        f = os.path.join(WWW, rel)
        if not os.path.isfile(f):
            self.send_error(404)
            return
        with open(f, "rb") as fh:
            b = fh.read()
        ct = mimetypes.guess_type(f)[0] or "application/octet-stream"
        if f.endswith(".webmanifest"):
            ct = "application/manifest+json"
        if ct.startswith("text/") or ct in ("application/javascript", "application/manifest+json"):
            ct += "; charset=utf-8" if "charset" not in ct else ""
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-cache" if os.path.basename(f) in NOCACHE else "public, max-age=86400")
        self.end_headers()
        self.wfile.write(b)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
