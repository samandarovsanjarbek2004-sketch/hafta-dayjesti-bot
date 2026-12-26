"""Bir nechta YouTube kanalidagi yangi videolarni Telegramga havola qilib yuboradi.

Cloudflare Worker har 2 soatda ishga tushiradi. Yuborilgan videolar sent.txt da saqlanadi,
shuning uchun bitta video ikki marta kelmaydi.

Yangi kanal qo'shish: CHANNELS ro'yxatiga yozuv qo'shing.
  pattern=None  -> kanalning barcha yangi videolari keladi
  pattern=regex -> faqat sarlavhasi mos keladiganlari keladi
Faqat uzun videolar lentasi (UULF pleylisti) o'qiladi, shuning uchun ko'p shorts chiqaradigan
kanallarda ham uzun videolar 15 talik lentadan siqib chiqmaydi.
Shorts (qisqa videolar) va hali boshlanmagan premyera/jonli efirlar o'tkazib yuboriladi;
premyera boshlangach video odatdagidek keladi.
Lenta ochilmasa (YouTube ba'zan 503 qaytaradi), videolar kanalning /videos sahifasidan o'qiladi.

SEARCHES: kanaldan qat'i nazar, ma'lum odam ishtirokidagi yangi uzun videolar (YouTube qidiruvi).
Odam ismi sarlavhada, hamkorlik kanalida yoki tavsifda bo'lishi kerak.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

CHANNELS = [
    {
        "name": "Kun.uz — Hafta dayjesti",
        "id": "UCVPst_iSyaVYpuOP4ogRhlw",  # KunUZ rasmiy kanali
        "emoji": "📺",
        # "Kun dayjesti" kabi kunlik videolar o'tkazib yuboriladi
        "pattern": re.compile(r"(hafta|ҳафта|хафта)\W{0,3}(dayjest|дайжест)", re.IGNORECASE),
    },
    # Podkastlar - barcha yangi videolar
    {"name": "SALYAMOV", "id": "UCz6t7comDdKdoiKStWq-SBQ", "emoji": "🎙", "pattern": None},
    {"name": "Sayohatchi Abu", "id": "UCdRYJa00fHaOajSkaflf5fw", "emoji": "🎙", "pattern": None},
    {"name": "NmaGap", "id": "UC0iyxdzqjDgajBX8KJBhd7Q", "emoji": "🎙", "pattern": None},
    {"name": "Xay mayli", "id": "UCE4u-fVbUrC7KywxFybnjcQ", "emoji": "🎙", "pattern": None},
    {"name": "Jamshidxon Ziyoxonov", "id": "UCdsDlBCBCKMiUUvc8zBWOVQ", "emoji": "🎙", "pattern": None},
    {"name": "SUBYEKTIV", "id": "UCsC7BrXVI11qE1gosuWIYCQ", "emoji": "🎙", "pattern": None},
    {"name": "Fikr yetakchilari", "id": "UCxm6D4Zq-fQiyYyJEHtlarw", "emoji": "🎙", "pattern": None},
    {"name": "XORAZMLI", "id": "UCovoW_rSx-ZdEsTAkvUAVFA", "emoji": "🎙", "pattern": None},
    {"name": "Asoschilar Podcast", "id": "UC7zzAjof5CuVqJmfz0qzXeQ", "emoji": "🎙", "pattern": None},
    {"name": "Replay_team", "id": "UCKpBYIUBFBzPspDufV_AKuA", "emoji": "🎙", "pattern": None},
    {"name": "Alohida mavzu", "id": "UCoWnSup-1J9r26_E0S5nLBQ", "emoji": "🎙", "pattern": None},
    {"name": "Aziz Rakhimov", "id": "UCu7wZfnuPLXPFvCVpn2zG3Q", "emoji": "🎙", "pattern": None},
    {"name": "MAYDON", "id": "UCvkGiBj5BSL8ebFWwVKCFWg", "emoji": "🎙", "pattern": None},
    {"name": "Ziyokhonov | Context", "id": "UCDsuRDK62DjCJrM4FsPzBmw", "emoji": "🎙", "pattern": None},
    {"name": "Lolazor podkasti", "id": "UCfTIt5k6iLigoAT53ttRJvQ", "emoji": "🎙", "pattern": None},
    {
        "name": "Lolazor (Xushnudbek kanalida)",
        "id": "UCAziVAWDFI4XZ9CPxzvQy9A",  # Xushnudbek Xudoyberdiyev - asosiy Lolazor sonlari shu yerda
        "emoji": "🎙",
        "pattern": re.compile(r"lolazor|лолазор", re.IGNORECASE),
    },
]

# Kanaldan qat'i nazar shu odam qatnashgan yangi videolar (podkast = kamida min_minutes daqiqa)
SEARCHES = [
    {
        "key": "aziz-rahimov",
        "name": "Aziz Rahimov ishtirokida",
        "emoji": "🎧",
        "queries": ["Aziz Rahimov", "Aziz Rakhimov", "Азиз Рахимов"],
        "person": re.compile(r"aziz\W{1,3}ra(h|kh|x)imov|азиз\W{1,3}ра[хҳ]имов", re.IGNORECASE),
        "min_minutes": 20,
    },
]
# Qidiruv natijalari sana bo'yicha qat'iy tartiblanmaydi - eski video "yangi" bo'lib qolmasin
SEARCH_MAX_AGE = timedelta(days=3)

# Zaxira yo'lda (kanal sahifasi) shundan eski videolar olinmaydi - sahifada sent.txt da yo'q eski videolar ham bor
PAGE_MAX_AGE = timedelta(days=3)

SENT_FILE = "sent.txt"
# sent.txt dagi belgi: kanal ro'yxati (uzun videolar lentasi bo'yicha) boshlang'ich holatga keltirilgan
SEEDED = "seeded-long:"
# Kanal yangi qo'shilganda shundan yangiroq videolar baribir yuboriladi (2 soatlik oraliq + zaxira)
SEED_GRACE = timedelta(hours=6)
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "m": "http://search.yahoo.com/mrss/",
}
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept-Language": "en", "Cookie": "CONSENT=YES+1"}
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"


def load_sent():
    if not os.path.exists(SENT_FILE):
        return set()
    with open(SENT_FILE, encoding="utf-8") as f:
        return set(f.read().split())


def save_sent(sent):
    with open(SENT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(sorted(sent)) + "\n")


def get_xml(url):
    # YouTube lentasi ba'zan vaqtincha 404/500 qaytaradi - yana bir marta urinamiz, keyin zaxira yo'lga o'tamiz
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return ET.fromstring(r.read())
        except urllib.error.URLError as e:
            if attempt == 1:
                raise
            print(f"Lenta ochilmadi ({e}), 5 soniyadan keyin qayta urinaman")
            time.sleep(5)


def fetch_feed(channel_id):
    """Faqat uzun videolar lentasi."""
    return get_xml("https://www.youtube.com/feeds/videos.xml?playlist_id=UULF" + channel_id[2:])


def send_telegram(token, chat_id, text):
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    with urllib.request.urlopen(url, data, timeout=30) as r:
        r.read()


def is_upcoming(video_id):
    """Premyera yoki jonli efir hali boshlanmaganmi. Aniqlab bo'lmasa ham True (keyinroq yana tekshiriladi)."""
    try:
        req = urllib.request.Request(f"https://www.youtube.com/watch?v={video_id}", headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as r:
            page = r.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"{video_id} sahifasi ochilmadi ({e}), keyinroq tekshiraman")
        return True
    if '"isUpcoming":true' in page or '"status":"LIVE_STREAM_OFFLINE"' in page:
        return True
    return '"status":"OK"' not in page


def _find(obj, key):
    """obj ichidagi barcha `key` qiymatlari (chuqurlikdan qat'i nazar)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                yield v
            else:
                yield from _find(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from _find(v, key)


def video_age(text):
    """'14 hours ago' yoki '14h ago' -> timedelta. Hafta/oy/yil yoki sana bo'lmasa None."""
    m = re.search(r"\b(\d+)\s*(s|sec|second|m|min|minute|h|hour|d|day)s? ago\b", text)
    if not m:
        return None
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m.group(2)[0]]
    return timedelta(**{unit: int(m.group(1))})


def original_title(video_id, default):
    """Sahifada sarlavha tarjima bo'lib chiqishi mumkin - asl sarlavhani oEmbed'dan olamiz."""
    url = ("https://www.youtube.com/oembed?format=json&url="
           + urllib.parse.quote(f"https://www.youtube.com/watch?v={video_id}", safe=""))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r).get("title") or default
    except Exception:
        return default


def page_videos(channel_id):
    """Zaxira yo'l: kanalning /videos sahifasidagi oxirgi 1-3 kunlik videolar: [(published, id, title, None)].

    Sahifada 30 ta video bor va eskilari sent.txt da bo'lmasligi mumkin, shuning uchun faqat yangilari olinadi.
    Davomiyligi ko'rsatilmaganlar (premyera, jonli efir) o'tkaziladi, Shorts bu sahifada bo'lmaydi."""
    req = urllib.request.Request(f"https://www.youtube.com/channel/{channel_id}/videos?hl=en",
                                 headers={**HEADERS, "User-Agent": BROWSER_UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8", "replace")
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", page, re.DOTALL)
    items = [v for v in _find(json.loads(m.group(1)), "lockupViewModel") if v.get("contentId")] if m else []
    if not items:
        raise RuntimeError("kanal sahifasi tushunarsiz")
    now = datetime.now(timezone.utc)
    videos, dated = [], 0
    for v in items:
        badges = [b.get("text", "") for b in _find(v.get("contentImage"), "thumbnailBadgeViewModel")]
        if not any(re.fullmatch(r"\d+(:\d\d)+", b) for b in badges):
            continue
        meta = v.get("metadata", {}).get("lockupMetadataViewModel", {})
        texts = [t for ps in _find(meta, "metadataParts") for p in ps
                 for t in (p.get("accessibilityLabel") or "", p.get("text", {}).get("content") or "")]
        dated += any(t.endswith("ago") for t in texts)
        age = next((a for a in map(video_age, texts) if a is not None), None)
        if age is None or age > PAGE_MAX_AGE:
            continue
        published = (now - age).isoformat()
        title = original_title(v["contentId"], meta.get("title", {}).get("content", ""))
        videos.append((published, v["contentId"], title, None))
    if not dated:
        raise RuntimeError("kanal sahifasida sanalar topilmadi (YouTube ko'rinishi o'zgargan)")
    return videos


def matching_videos(channel, seeded=True):
    """Kanaldagi mos videolar, eskisidan yangisiga: [(published, id, title, views)]."""
    try:
        feed = fetch_feed(channel["id"])
    except (urllib.error.URLError, ET.ParseError, TimeoutError) as e:
        if not seeded:
            raise  # yangi qo'shilgan kanal: eskilarini belgilash uchun to'liq lenta kerak
        print(f"[{channel['name']}] lenta ochilmadi ({e}), kanal sahifasidan o'qiyman")
        return sorted(v for v in page_videos(channel["id"])
                      if not channel["pattern"] or channel["pattern"].search(v[2]))
    videos = []
    for entry in feed.findall("a:entry", NS):
        video_id = entry.find("yt:videoId", NS).text
        title = entry.find("a:title", NS).text or ""
        published = entry.find("a:published", NS).text or ""
        link = entry.find("a:link", NS)
        if link is not None and "/shorts/" in link.get("href", ""):
            continue
        if channel["pattern"] and not channel["pattern"].search(title):
            continue
        stats = entry.find("m:group/m:community/m:statistics", NS)
        views = stats.get("views") if stats is not None else None
        videos.append((published, video_id, title, views))
    return sorted(videos)


def _text(node):
    if not node:
        return ""
    return node.get("simpleText") or "".join(r.get("text", "") for r in node.get("runs", []))


def _video_renderers(obj):
    if isinstance(obj, dict):
        if "videoRenderer" in obj:
            yield obj["videoRenderer"]
        for v in obj.values():
            yield from _video_renderers(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _video_renderers(v)


def _minutes(length):
    parts = [int(x) for x in length.split(":") if x.isdigit()]
    total = 0
    for x in parts:
        total = total * 60 + x
    return total / 60


def search_videos(search):
    """Qidiruvdagi mos videolar: [(published_text, id, title, channel)]. Premyeralarda davomiylik yo'q - o'tadi."""
    found = {}
    for q in search["queries"]:
        url = ("https://www.youtube.com/results?search_query=" + urllib.parse.quote(q)
               + "&sp=CAI%253D")  # yuklangan sana bo'yicha
        req = urllib.request.Request(url, headers={**HEADERS, "User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            page = r.read().decode("utf-8", "replace")
        m = re.search(r"var ytInitialData = (\{.*?\});</script>", page)
        if not m:
            raise RuntimeError(f"qidiruv sahifasi tushunarsiz ({q})")
        for v in _video_renderers(json.loads(m.group(1))):
            length = _text(v.get("lengthText"))
            if not length or _minutes(length) < search["min_minutes"]:
                continue  # shorts, qisqa klip yoki hali boshlanmagan premyera
            title = _text(v.get("title"))
            channel = _text(v.get("ownerText"))
            snippet = " ".join(_text(s.get("snippetText")) for s in v.get("detailedMetadataSnippets", []))
            if not search["person"].search(f"{title} | {channel} | {snippet}"):
                continue
            found[v["videoId"]] = (_text(v.get("publishedTimeText")), v["videoId"], title, channel)
    return list(found.values())


def check_searches(token, chat_id, sent):
    failed = []
    for search in SEARCHES:
        try:
            videos = search_videos(search)
        except Exception as e:
            print(f"[{search['name']}] qidiruv xatosi: {e}")
            failed.append(search["name"])
            continue
        marker = "seeded-search:" + search["key"]
        new = [v for v in videos if v[1] not in sent]
        if marker not in sent:
            sent.update(v[1] for v in new)  # birinchi marta: topilganlarning hammasi eski
            sent.add(marker)
            save_sent(sent)
            print(f"[{search['name']}] qo'shildi, {len(new)} ta eski video o'tkazib yuborildi.")
            continue
        for published, video_id, title, channel in new:
            age = video_age(published)
            if age is None or age > SEARCH_MAX_AGE:
                sent.add(video_id)  # eski video qidiruvda endi ko'rindi - yubormaymiz
                continue
            send_telegram(token, chat_id,
                          f"{search['emoji']} {search['name']}\n{channel}: {title}\nhttps://youtu.be/{video_id}")
            sent.add(video_id)
            save_sent(sent)
            print(f"[{search['name']}] yuborildi: {channel}: {title}")
    return failed


def main():
    token = os.environ["TG_TOKEN"]
    chat_id = os.environ["TG_CHAT_ID"]
    sent = load_sent()
    failed = []

    for channel in CHANNELS:
        try:
            videos = matching_videos(channel, SEEDED + channel["id"] in sent)
        except Exception as e:  # bitta kanal ishlamasa, qolganlari baribir tekshirilsin
            print(f"[{channel['name']}] xato: {e}")
            failed.append(channel["name"])
            continue

        # Premyera lentada 0 ko'rish bilan oldindan chiqadi - faqat shundaylar sahifasini tekshiramiz
        new = [v for v in videos
               if v[1] not in sent and not (v[3] == "0" and is_upcoming(v[1]))]

        marker = SEEDED + channel["id"]
        if marker not in sent:
            # Kanal yangi qo'shilgan: eski videolar yuborilmaydi, faqat oxirgi soatlardagilari
            cutoff = (datetime.now(timezone.utc) - SEED_GRACE).isoformat()
            old = [v for v in new if v[0] < cutoff]
            sent.update(v[1] for v in old)
            sent.add(marker)
            save_sent(sent)
            new = [v for v in new if v[0] >= cutoff]
            print(f"[{channel['name']}] qo'shildi, {len(old)} ta eski video o'tkazib yuborildi.")

        for _, video_id, title, _ in new:
            send_telegram(token, chat_id,
                          f"{channel['emoji']} {channel['name']}\n{title}\nhttps://youtu.be/{video_id}")
            sent.add(video_id)
            save_sent(sent)  # keyingisi xato bersa ham, bu yuborilgani saqlanib qolsin
            print(f"[{channel['name']}] yuborildi: {title}")

        if not new:
            print(f"[{channel['name']}] yangi video yo'q.")

    failed += check_searches(token, chat_id, sent)  # kanallardan keyin: o'sha videolar qayta kelmaydi
    save_sent(sent)
    if failed:
        print(f"Ochilmagan kanallar: {', '.join(failed)} (keyingi safar yana tekshiriladi)")
    if len(failed) == len(CHANNELS) + len(SEARCHES):
        raise SystemExit("Birorta ham kanal ochilmadi")


if __name__ == "__main__":
    main()
