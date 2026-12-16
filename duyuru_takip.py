#!/usr/bin/env python3
"""
İstanbul'da öğrencilere ücretsiz bilet / davetiye / askıda bilet duyurularını
Google Haberler RSS'inden takip eder ve yenileri ntfy ile bildirir.

- 3 saatte bir çalışır (daha sık çağrılsa da kendini atlar).
- İlk çalıştırmada mevcut haberleri sessizce kaydeder, tek bir özet bildirim yollar.
- DRY=1 ile bildirim göndermeden sadece bulduklarını yazar.
"""
from __future__ import annotations

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote_plus

import requests

import takip  # notify, TZ, tr_lower

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "duyuru_state.json"
DRY = os.environ.get("DRY") == "1"
INTERVAL_H = 3
MAX_AGE_DAYS = 10

SORGULAR = [
    '"öğrencilere ücretsiz" İstanbul',
    '"öğrencilere ücretsiz bilet" OR "öğrenciye ücretsiz bilet"',
    '"öğrenciler ücretsiz" tiyatro İstanbul',
    '"öğrenciler ücretsiz" konser İstanbul',
    '"askıda bilet" İstanbul',
    '"öğrenciye ücretsiz" İstanbul etkinlik',
    '"üniversite öğrencilerine ücretsiz" İstanbul',
    'öğrencilere ücretsiz tiyatro İstanbul',
    'öğrencilere ücretsiz konser İstanbul',
    'öğrencilere ücretsiz etkinlik İstanbul',
    'gençlere ücretsiz bilet İstanbul öğrenci',
    '"Son Dakika Koltuğum" Zorlu PSM',
    '"PSM Genç" öğrenci',
]

# Haber metninde bunlardan biri ve "öğrenci" geçmeli
UCRETSIZ = ["1 tl", "son dakika koltuğum", "ücretsiz", "bedava", "askıda bilet", "davetiye", "ücret alınmayacak", "ücret alınmadan"]
# Başlıkta kültür-sanat bağlamı şart (kurs, çorba, yazılım vb. haberleri eler)
KULTUR = ["bilet", "tiyatro", "konser", "etkinlik", "sahne", "festival", "müze", "sergi", "sinema",
          "opera", "bale", "gösteri", "dinleti", "oyun", "stand-up", "stand up", "film", "caz", "resital"]
HARIC = ["kurs", "yks", "lgs", "tyt", "ayt", "çorba", "yemek", "ulaşım", "otobüs", "metro", "gemini",
         "chatgpt", "abonelik", "internet", "kitap seti", "dershane", "etüt"]
# Başlıkta İstanbul'a ait bir ad şart
ISTANBUL = ["istanbul", "ibb", "iksv", "psm", "zorlu", "akm", "harbiye", "cemal reşit rey", "crr",
            "şehir tiyatroları", "muammer karaca", "forsa", "haldun taner", "kültür ve sanat",
            "adalar", "arnavutköy", "ataşehir", "avcılar", "bağcılar", "bahçelievler", "bakırköy",
            "başakşehir", "bayrampaşa", "beşiktaş", "beykoz", "beylikdüzü", "beyoğlu", "büyükçekmece",
            "çatalca", "çekmeköy", "esenler", "esenyurt", "eyüp", "fatih", "gaziosmanpaşa",
            "güngören", "kadıköy", "kağıthane", "kartal", "küçükçekmece", "maltepe", "pendik",
            "sancaktepe", "sarıyer", "silivri", "sultanbeyli", "sultangazi", "şile", "şişli",
            "tuzla", "ümraniye", "üsküdar", "zeytinburnu"]


def load() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"seen": {}, "last_run": None}


def save(st: dict) -> None:
    # Eski kayıtları temizle (60 gün)
    cutoff = (datetime.now(takip.TZ) - timedelta(days=60)).isoformat()
    st["seen"] = {k: v for k, v in st["seen"].items() if v >= cutoff}
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def fetch(q: str) -> list[dict]:
    url = (f"https://news.google.com/rss/search?q={quote_plus(q + f' when:{MAX_AGE_DAYS}d')}"
           "&hl=tr&gl=TR&ceid=TR:tr")
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 bilet-takip"})
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception as e:
        print(f"✗ {q}: {e}", file=sys.stderr)
        return []
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", it.findtext("description") or "")
        src = (it.findtext("source") or "").strip()
        try:
            pub = parsedate_to_datetime(it.findtext("pubDate")).astimezone(takip.TZ)
        except Exception:
            pub = datetime.now(takip.TZ)
        items.append({"title": title, "link": link, "desc": desc, "source": src, "pub": pub})
    return items


def uygun(it: dict) -> bool:
    t = takip.tr_lower(f"{it['title']} {it['desc']}")
    title = takip.tr_lower(it["title"])
    # Kaynak adı başlığın sonunda ("- Kaynak"); İstanbul kontrolünde kaynağa bakma
    title_core = re.sub(r"\s+-\s+[^-]+$", "", title)
    if "öğrenci" not in t or not any(k in t for k in UCRETSIZ):
        return False
    if not any(k in title_core for k in KULTUR):
        return False
    if any(k in title_core for k in HARIC):
        return False
    if not any(k in title_core for k in ISTANBUL):
        return False
    return datetime.now(takip.TZ) - it["pub"] <= timedelta(days=MAX_AGE_DAYS)


def anahtar(it: dict) -> str:
    # Aynı haber farklı sitelerde: başlığın kaynak kısmını at, sadeleştir
    base = re.sub(r"\s+-\s+[^-]+$", "", it["title"])
    return re.sub(r"[^a-z0-9çğıöşü]+", " ", takip.tr_lower(base)).strip()[:90]


def main() -> int:
    st = load()
    now = datetime.now(takip.TZ)
    if not DRY and st.get("last_run") and now - datetime.fromisoformat(st["last_run"]) < timedelta(hours=INTERVAL_H) - timedelta(minutes=5):
        print("• Duyuru taraması atlandı (3 saat dolmadı)")
        return 0
    first_run = not st["seen"]

    found: dict[str, dict] = {}
    for q in SORGULAR:
        for it in fetch(q):
            if uygun(it):
                found.setdefault(anahtar(it), it)
    new = [(k, it) for k, it in found.items() if k not in st["seen"]]
    new.sort(key=lambda x: x[1]["pub"], reverse=True)
    print(f"• {len(found)} uygun duyuru, {len(new)} yeni")
    for _, it in new:
        print(f"   - {it['pub']:%d.%m %H:%M} | {it['source']} | {it['title']}")

    if DRY:
        return 0

    if first_run and new:
        lines = [f"• {it['title']}" for _, it in new[:8]]
        takip.notify("🎓 Öğrenci ücretsiz bilet takibi başladı",
                     f"Son {MAX_AGE_DAYS} günde bulunan duyurular:\n" + "\n".join(lines),
                     new[0][1]["link"], tags="mortar_board")
        for k, it in new:
            st["seen"][k] = it["pub"].isoformat()
    else:
        for k, it in new[:5]:  # tek seferde en fazla 5 bildirim
            ok = takip.notify(f"🎓 Öğrenciye ücretsiz: {it['title'][:90]}",
                              f"{it['source']} · {it['pub']:%d.%m.%Y}\n{it['link']}",
                              it["link"], priority="high", tags="mortar_board")
            if ok:
                st["seen"][k] = it["pub"].isoformat()
        for k, it in new[5:]:
            st["seen"][k] = it["pub"].isoformat()

    st["last_run"] = now.isoformat(timespec="seconds")
    save(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
