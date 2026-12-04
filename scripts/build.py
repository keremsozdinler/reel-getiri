"""Fiyat ve enflasyon verilerini çekip index.html'i şablondan yeniden üretir.

Dolar ve euro: TCMB günlük döviz satış kurları (data/tcmb_fx.json'da birikir,
her çalışmada sadece eksik günler indirilir).
Altın, gümüş, BIST 100, Bitcoin: Yahoo Finance (USD fiyatlar TCMB kuruyla TL'ye çevrilir).
Enflasyon: TCMB TÜFE sayfası (aylık % değişimler zincirlenir, Aralık 2004 = 100).
Her varlık için aylık ortalama fiyat + son fiyat üretilir.
TCMB TÜFE'ye ulaşılamazsa mevcut sayfadaki seri korunur. Yahoo'ya ulaşılamazsa,
kurlar çok eskiyse ya da veri tutarsızsa betik hata verir ve index.html'e dokunmaz.
"""
import datetime as dt, html, json, re, statistics, sys, time, urllib.error, urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "src" / "index.template.html"
OUT = ROOT / "index.html"
FX_FILE = ROOT / "data" / "tcmb_fx.json"
UA = {"User-Agent": "Mozilla/5.0 (compatible; reel-getiri-updater)"}
OZ = 31.1034768
START = dt.date(2005, 1, 1)
SYMBOLS = {"gold": "GC=F", "silver": "SI=F", "bist": "XU100.IS", "btc": "BTC-USD"}
TCMB = "https://www.tcmb.gov.tr/wps/wcm/connect/TR/TCMB+TR/Main+Menu/Istatistikler/Enflasyon+Verileri/Tuketici+Fiyatlari"


def get(url, tries=4):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except Exception as e:  # ağ hatası: biraz bekleyip tekrar dene
            err = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"{url} alınamadı: {err}")


def yahoo(symbol):
    p1 = int(dt.datetime(2004, 12, 1, tzinfo=dt.UTC).timestamp())
    p2 = int(time.time()) + 86400
    last = None
    for host in ("query1", "query2"):
        try:
            raw = get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}?period1={p1}&period2={p2}&interval=1d")
            r = json.loads(raw)["chart"]["result"][0]
            break
        except Exception as e:
            last = e
    else:
        raise RuntimeError(f"{symbol}: {last}")
    days = {}
    for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
        if c and c > 0:
            days[dt.datetime.fromtimestamp(t + 3 * 3600, dt.UTC).date().isoformat()] = c
    now = r["meta"].get("regularMarketPrice") or days[max(days)]
    return days, now, r["meta"].get("regularMarketTime")


def tcmb_day(d):
    """Bir günün USD ve EUR satış kuru; tatil/hafta sonu ise None."""
    url = f"https://www.tcmb.gov.tr/kurlar/{d:%Y%m}/{d:%d%m%Y}.xml"
    for i in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                root = ET.fromstring(r.read())
            v = {}
            for c in root.findall("Currency"):
                if c.get("Kod") in ("USD", "EUR"):
                    v[c.get("Kod")] = float(c.findtext("ForexSelling")) / float(c.findtext("Unit") or 1)
            return [round(v["USD"], 4), round(v["EUR"], 4)]
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except Exception as e:
            err = e
        time.sleep(5 * (i + 1))
    raise RuntimeError(f"TCMB kuru alınamadı ({d}): {err}")


def tcmb_fx():
    fx = json.loads(FX_FILE.read_text()) if FX_FILE.exists() else {}
    d = dt.date.fromisoformat(max(fx)) + dt.timedelta(days=1) if fx else dt.date(2004, 12, 1)
    today = dt.datetime.now(dt.UTC).date()
    added = 0
    try:
        while d <= today:
            if d.weekday() < 5:
                v = tcmb_day(d)
                if v:
                    fx[d.isoformat()] = v
                    added += 1
            d += dt.timedelta(days=1)
    except Exception as e:
        print("UYARI:", e)
    if added:
        FX_FILE.parent.mkdir(exist_ok=True)
        FX_FILE.write_text(json.dumps(dict(sorted(fx.items())), separators=(",", ":")))
    last = max(fx)
    if (today - dt.date.fromisoformat(last)).days > 10:
        raise RuntimeError(f"TCMB kurları çok eski (son {last}).")
    print(f"TCMB kurları: {added} yeni gün, son {last}.")
    return fx, last


def prev_fx(fx, day):
    d = dt.date.fromisoformat(day)
    for _ in range(40):
        if d.isoformat() in fx:
            return fx[d.isoformat()]
        d -= dt.timedelta(days=1)
    return None


def tcmb_cpi():
    s = get(TCMB).decode("utf-8", "replace")
    out = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", s, re.S):
        c = [html.unescape(re.sub("<[^>]+>", "", x)).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(c) == 3 and re.fullmatch(r"\d\d-\d{4}", c[0]):
            out[f"{c[0][3:]}-{c[0][:2]}"] = (float(c[1].replace(",", ".")), float(c[2].replace(",", ".")))
    return out


def old_data():
    if not OUT.exists():
        return None
    m = re.search(r"const D=(\{.*?\});\n", OUT.read_text(encoding="utf-8"))
    return json.loads(m.group(1)) if m else None


def month_list(last):
    y, m, out = START.year, START.month, []
    while f"{y}-{m:02d}" <= last:
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def main():
    old = old_data()
    # --- enflasyon ---
    try:
        cpi = tcmb_cpi()
        months = month_list(max(cpi))
        missing = [m for m in months if m not in cpi]
        if missing:
            raise RuntimeError(f"TÜFE'de eksik aylar: {missing[:5]}")
        idx, v = [], 100.0
        for m in months:
            v *= 1 + cpi[m][1] / 100
            idx.append(round(v, 3))
        yoy = cpi[months[-1]][0]
        chk = (idx[-1] / idx[-13] - 1) * 100
        if abs(chk - yoy) > 0.2:
            raise RuntimeError(f"TÜFE tutarsız: zincir {chk:.2f}, resmi {yoy}")
    except Exception as e:
        if not old:
            raise
        print("UYARI: TCMB okunamadı, eski TÜFE serisi kullanılıyor:", e)
        idx, yoy = old["cpi"], old["yoy"]
        months = month_list(month_list("2100-01")[len(idx) - 1])
    if old and len(idx) < len(old["cpi"]):
        raise RuntimeError("Yeni TÜFE serisi eskisinden kısa, iptal.")

    # --- fiyatlar ---
    fx, fx_last = tcmb_fx()
    usd = {d: v[0] for d, v in fx.items()}
    eur = {d: v[1] for d, v in fx.items()}
    raw = {k: yahoo(s) for k, s in SYMBOLS.items()}
    def in_try(days):
        return {d: v * prev_fx(usd, d) for d, v in days.items() if prev_fx(usd, d)}
    series = {
        "altin": {d: v / OZ for d, v in in_try(raw["gold"][0]).items()},
        "gumus": {d: v / OZ for d, v in in_try(raw["silver"][0]).items()},
        "usd": usd, "eur": eur, "bist": raw["bist"][0],
        "btc": in_try(raw["btc"][0]),
    }
    usd_now = usd[fx_last]
    now = {"altin": raw["gold"][1] * usd_now / OZ, "gumus": raw["silver"][1] * usd_now / OZ,
           "usd": usd_now, "eur": eur[fx_last], "bist": raw["bist"][1], "btc": raw["btc"][1] * usd_now}
    p = {}
    for k, days in series.items():
        by = {}
        for d, v in days.items():
            by.setdefault(d[:7], []).append(v)
        p[k] = [float(f"{statistics.mean(by[m]):.5g}") if len(by.get(m, [])) >= 3 else None for m in months]
        gaps = [m for m, x in zip(months, p[k]) if x is None and (k != "btc" or m >= "2014-10")]
        if gaps:
            raise RuntimeError(f"{k}: eksik aylar {gaps[:5]}")
    # büyük sıçrama kontrolü: güncel fiyat son ay ortalamasından çok uzaksa veri bozuk say
    for k, v in now.items():
        ref = p[k][-1]
        if not v or v <= 0 or (ref and not 0.5 < v / ref < 2):
            raise RuntimeError(f"{k}: güncel fiyat şüpheli ({v} / ay ort. {ref})")
    now = {k: float(f"{v:.6g}") for k, v in now.items()}
    asof = fx_last

    data = {"start": "2005-01", "cpi": idx, "yoy": yoy, "p": p, "now": now, "asof": asof}
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert tpl.count("/*DATA*/") == 1
    new = tpl.replace("/*DATA*/", json.dumps(data, separators=(",", ":")))
    if OUT.exists() and OUT.read_text(encoding="utf-8") == new:
        print("Değişiklik yok.")
        return
    OUT.write_text(new, encoding="utf-8")
    print(f"Güncellendi: fiyatlar {asof}, TÜFE son ay {months[-1]} (yıllık %{yoy}).")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("HATA:", e, file=sys.stderr)
        sys.exit(1)
