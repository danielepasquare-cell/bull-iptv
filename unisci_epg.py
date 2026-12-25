#!/usr/bin/env python3
"""Unisce le guide EPG pubbliche italiane verificate in un unico XMLTV leggero.

Sorgenti (pubbliche, senza login, verificate il 2026-12-25):
  - epgshare01 IT1        https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz
  - Open-EPG Italia       https://www.open-epg.com/files/italy.xml.gz
  - IPTV-EPG.org Italia   https://iptv-epg.org/files/epg-it.xml.gz
  - epg-guide.com generica http://www.epg-guide.com/it.gz

Uso:
  python3 unisci_epg.py [--list canali-live-unica.m3u] [--out guida-italia.xml.gz]
                        [--report report-guida-italia.md] [--days 3]

La lista M3U serve solo a preferire, come id di uscita, il tvg-id gia' usato
nella lista quando il canale e' lo stesso con certezza (chiave canonica uguale).
Nessuna credenziale viene letta o scritta: dalla lista si usano solo nome,
tvg-id e gruppo.
"""
import argparse
import copy
import gzip
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")

SOURCES = [
    ("epgshare01 IT1", "https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz"),
    ("Open-EPG Italia", "https://www.open-epg.com/files/italy.xml.gz"),
    ("IPTV-EPG.org Italia", "https://iptv-epg.org/files/epg-it.xml.gz"),
    ("epg-guide.com generica", "http://www.epg-guide.com/it.gz"),
]

# Alias certi: stesso canale, id scritto in modi diversi dalle sorgenti.
ALIASES = {
    "20": "20mediaset",
    "mediaset20": "20mediaset",
    "mediaset27twentyseven": "27twentyseven",
    "rainews": "rainews24",
    "mediasettgcom24": "tgcom24",
    "tgcom": "tgcom24",
    "skysportuno": "skysport1",
    "skycinemauno": "skycinema1",
    "skycinemadue": "skycinema2",
    "zonadazn": "dazn1",
    "dazn1it": "dazn1",
    "dazn2it": "dazn2",
    "la7hd": "la7",
    "discoverychannel": "discovery",
    "giallotv": "giallo",
    "super": "super",
}


def canon(value: str) -> str:
    """Chiave canonica di un canale: minuscolo, senza punteggiatura/qualita'."""
    s = (value or "").strip().lower()
    s = s.replace("+24", "plus24").replace("+1", "plus1").replace("+", "plus")
    s = re.sub(r"\.(it|mt|sm|de|us|uk|fr)$", "", s)
    s = re.sub(r"[^a-z0-9]", "", s)
    # qualita' anche prima di +1/+24 (Rai1FHDplus1 = Rai1plus1)
    s = s.replace("fullhd", "").replace("fhd", "").replace("uhd", "")
    s = re.sub(r"hd(?=plus)", "", s)
    # codici numerici epgshare in coda (Rai1HD101, Rai45021, RaiNews24508)
    s = re.sub(r"(?:fullhd|fhd|uhd|hd)(?:101|102|103|508|5\d{3})$", "", s)
    s = re.sub(r"(?:101|102|103|508|5\d{3})$", "", s) if re.search(r"rai", s) else s
    # suffissi di qualita'
    while True:
        new = re.sub(r"(fullhd|fhd|uhd|hd|4k|sd)$", "", s)
        if new == s or len(new) < 2:
            break
        s = new
    return ALIASES.get(s, s)


def parse_time(value: str):
    m = re.match(r"(\d{14})\s*([+-]\d{4})?", (value or "").strip())
    if not m:
        return None
    dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    off = m.group(2)
    if off:
        sign = 1 if off[0] == "+" else -1
        tz = timezone(sign * timedelta(hours=int(off[1:3]), minutes=int(off[3:5])))
    else:
        tz = timezone.utc
    return dt.replace(tzinfo=tz)


def fmt_time(dt: datetime) -> str:
    return dt.astimezone(ROME).strftime("%Y%m%d%H%M%S +0100") if dt.astimezone(ROME).utcoffset() == timedelta(hours=1) \
        else dt.astimezone(ROME).strftime("%Y%m%d%H%M%S +0200")


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (guida-italia)"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read(), resp.headers.get("Last-Modified")


def load_list(path):
    channels = []
    if not path or not Path(path).exists():
        return channels
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    for m in re.finditer(r"#EXTINF:-1([^\n]*),([^\n]*)", text):
        attrs, name = m.group(1), m.group(2).strip()
        tid = re.search(r'tvg-id="([^"]*)"', attrs)
        grp = re.search(r'group-title="([^"]*)"', attrs)
        channels.append({
            "name": name,
            "id": tid.group(1) if tid else "",
            "group": grp.group(1) if grp else "",
        })
    return channels


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", default="")
    ap.add_argument("--out", default="guida-italia.xml.gz")
    ap.add_argument("--report", default="report-guida-italia.md")
    ap.add_argument("--days", type=int, default=3)
    args = ap.parse_args()

    now = datetime.now(ROME)
    win_start = now - timedelta(hours=12)
    win_end = now + timedelta(days=args.days)

    playlist = load_list(args.list)
    # chiave canonica -> tvg-id della lista (solo se univoco)
    list_id_by_canon = {}
    ambiguous = set()
    for c in playlist:
        for key in {canon(c["id"]), canon(c["name"])} - {""}:
            if key in list_id_by_canon and list_id_by_canon[key] != c["id"]:
                ambiguous.add(key)
            elif c["id"]:
                list_id_by_canon[key] = c["id"]
    for key in ambiguous:
        list_id_by_canon.pop(key, None)

    channels = {}          # canon -> {ids:set, names:set, icon:str}
    programmes = {}        # slot -> (richness, element, canon, start, stop)
    programme_index = {}   # (canon,start,stop) e (canon,start,titolo) -> slot
    source_stats = []
    source_now_canon = {}
    source_now_exact = {}

    for label, url in SOURCES:
        try:
            data, modified = fetch(url)
            raw = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
            root = ET.fromstring(raw)
        except Exception as exc:  # sorgente giu': si continua con le altre
            source_stats.append((label, url, f"ERRORE {exc}", 0, 0, 0, None, None))
            continue
        ch_els = root.findall("channel")
        pr_els = root.findall("programme")
        starts = [parse_time(p.get("start", "")) for p in pr_els]
        stops = [parse_time(p.get("stop", "")) for p in pr_els]
        starts = [s for s in starts if s]
        stops = [s for s in stops if s]
        now_canon, now_exact = set(), set()
        for c in ch_els:
            cid = c.get("id", "")
            key = canon(cid)
            if not key:
                continue
            entry = channels.setdefault(key, {"ids": set(), "names": set(), "icon": ""})
            entry["ids"].add(cid)
            for d in c.findall("display-name"):
                if d.text:
                    entry["names"].add(d.text.strip())
                    # anche il nome puo' essere la chiave giusta (epg-guide usa nomi)
                    if canon(d.text) == key:
                        entry["names"].add(d.text.strip())
            icon = c.find("icon")
            if icon is not None and icon.get("src") and not entry["icon"]:
                entry["icon"] = icon.get("src")
        kept = 0
        for p in pr_els:
            start, stop = parse_time(p.get("start", "")), parse_time(p.get("stop", ""))
            if not start or not stop or stop <= win_start or start > win_end:
                continue
            key = canon(p.get("channel", ""))
            if not key:
                continue
            if start <= now < stop:
                now_canon.add(key)
                now_exact.add(p.get("channel", "").lower())
            title = p.findtext("title") or ""
            desc = p.findtext("desc") or ""
            richness = len(desc) * 2 + len(title)
            # Stesso programma da sorgenti diverse: stesso canale+inizio+fine,
            # oppure stesso canale+inizio+titolo (fine leggermente diversa).
            keys = [(key, start, stop),
                    (key, start, re.sub(r"[^a-z0-9]", "", title.lower()))]
            slot = next((programme_index[k] for k in keys if k in programme_index), None)
            if slot is None:
                slot = keys[0]
                for k in keys:
                    programme_index[k] = slot
                programmes[slot] = (richness, copy.deepcopy(p), key, start, stop)
            elif richness > programmes[slot][0]:
                programmes[slot] = (richness, copy.deepcopy(p), key, start, stop)
            kept += 1
            channels.setdefault(key, {"ids": {p.get("channel", "")}, "names": set(), "icon": ""})
        source_now_canon[label] = now_canon
        source_now_exact[label] = now_exact
        source_stats.append((label, url, modified or "-", len(data), len(ch_els), len(pr_els),
                             min(starts).astimezone(ROME) if starts else None,
                             max(stops).astimezone(ROME) if stops else None))

    # id di uscita per ogni canale
    def output_id(key, entry):
        if key in list_id_by_canon:
            return list_id_by_canon[key]
        clean = [i for i in entry["ids"] if re.fullmatch(r"[A-Za-z0-9+.\-]+\.it", i)]
        if clean:
            return sorted(clean, key=lambda i: (len(i), i))[0]
        named = [i for i in entry["ids"] if i]
        return sorted(named, key=lambda i: (len(i), i))[0] if named else key

    used_canon = {key for (_, _, key, _, _) in programmes.values()}
    tv = ET.Element("tv", {"generator-info-name": "guida-italia (unione sorgenti pubbliche)"})
    out_ids = {}
    emitted_ids = set()
    for key in sorted(used_canon):
        entry = channels.get(key, {"ids": set(), "names": set(), "icon": ""})
        oid = output_id(key, entry)
        out_ids[key] = oid
        if oid in emitted_ids:
            continue  # stesso id di uscita (es. Italiana = RaiScuola.it): una sola scheda
        emitted_ids.add(oid)
        ch = ET.SubElement(tv, "channel", {"id": oid})
        names = sorted(entry["names"], key=lambda n: (len(n), n))[:6]
        if not names:
            names = [oid]
        for n in names:
            d = ET.SubElement(ch, "display-name")
            d.text = n
        if entry["icon"]:
            ET.SubElement(ch, "icon", {"src": entry["icon"]})

    now_keys = set()
    # Ordinati per orario: se la TV ha un tetto programmi, taglia i giorni
    # lontani per tutti i canali invece degli ultimi canali in ordine alfabetico.
    for richness, el, key, start, stop in sorted(programmes.values(), key=lambda x: (x[3], x[2])):
        for child in list(el):
            if child.tag not in ("title", "desc", "category"):
                el.remove(child)
            elif child.tag == "desc" and child.text and len(child.text) > 300:
                child.text = child.text[:297].rstrip() + "..."
        el.set("channel", out_ids[key])
        el.set("start", fmt_time(start))
        el.set("stop", fmt_time(stop))
        tv.append(el)
        if start <= now < stop:
            now_keys.add(key)

    xml_bytes = ET.tostring(tv, encoding="utf-8", xml_declaration=True)
    out_path = Path(args.out)
    with gzip.open(out_path, "wb", compresslevel=9) as fh:
        fh.write(xml_bytes)

    # copertura sulla lista
    def covered(now_set_canon, now_set_exact=None):
        n = 0
        for c in playlist:
            if canon(c["id"]) in now_set_canon or canon(c["name"]) in now_set_canon:
                n += 1
            elif now_set_exact and c["id"].lower() in now_set_exact:
                n += 1
        return n

    holes = [c for c in playlist
             if canon(c["id"]) not in now_keys and canon(c["name"]) not in now_keys]
    hole_groups = Counter(c["group"] for c in holes)
    total_groups = Counter(c["group"] for c in playlist)

    def count_keys(pattern):
        return sum(1 for k in now_keys if re.search(pattern, k))

    lines = []
    lines.append("# Guida Italia unita — report")
    lines.append("")
    lines.append(f"Generata il {now.strftime('%Y-%m-%d %H:%M')} (Europe/Rome), "
                 f"finestra -12 ore / +{args.days} giorni.")
    lines.append("")
    lines.append("## Sorgenti verificate scaricandole")
    lines.append("")
    lines.append("| Sorgente | URL | Ultima modifica | Byte gz | Canali | Programmi | Finestra |")
    lines.append("|---|---|---|---:|---:|---:|---|")
    for label, url, modified, size, nch, npr, first, last in source_stats:
        win = f"{first.strftime('%d/%m %H:%M')} → {last.strftime('%d/%m %H:%M')}" if first else "-"
        lines.append(f"| {label} | {url} | {modified} | {size} | {nch} | {npr} | {win} |")
    lines.append("")
    lines.append("## File unito")
    lines.append("")
    lines.append(f"- Canali con programmi nella finestra: **{len(used_canon)}**")
    lines.append(f"- Programmi (deduplicati canale+orario, descrizione più ricca): **{len(programmes)}**")
    lines.append(f"- Canali con programma in onda adesso: **{len(now_keys)}**")
    lines.append(f"- XML: {len(xml_bytes)} byte · gzip: {out_path.stat().st_size} byte")
    lines.append(f"- Sky in onda adesso: {count_keys(r'^sky')} · DAZN: {count_keys(r'^dazn')} · "
                 f"Rai: {count_keys(r'^rai')} · Mediaset/Canale5/Italia1/Rete4: "
                 f"{count_keys(r'^(mediaset|canale5|italia1|rete4|20mediaset|27twentyseven|iris|la5|cine34|focus|topcrime|italia2)')} · "
                 f"K2: {1 if 'k2' in now_keys else 0} · Frisbee: {1 if 'frisbee' in now_keys else 0} · "
                 f"Boing Plus: {1 if 'boingplus' in now_keys else 0}")
    if playlist:
        lines.append("")
        lines.append(f"## Copertura sulla lista ({len(playlist)} canali, programma in onda adesso)")
        lines.append("")
        for label, _ in SOURCES:
            if label in source_now_canon:
                lines.append(f"- {label}: **{covered(source_now_canon[label], source_now_exact[label])}/{len(playlist)}**")
        lines.append(f"- **Unione: {len(playlist) - len(holes)}/{len(playlist)}**")
        lines.append("")
        lines.append("### Buchi residui per gruppo (senza programma in onda)")
        lines.append("")
        for group, n in hole_groups.most_common():
            lines.append(f"- {group}: {n}/{total_groups[group]}")
        lines.append("")
        lines.append("### Nomi senza guida in onda")
        lines.append("")
        by_group = defaultdict(list)
        for c in holes:
            by_group[c["group"]].append(c["name"])
        for group in sorted(by_group):
            lines.append(f"- **{group}**: {', '.join(by_group[group])}")
    lines.append("")
    lines.append("## Note oneste")
    lines.append("")
    lines.append("- Sky: cinema, sport (compresi 251-261), serie e intrattenimento sono presenti "
                 "nelle sorgenti pubbliche; non è garantito ogni canale Sky esistente.")
    lines.append("- DAZN: presente il canale lineare Zona DAZN/DAZN 1 con gli eventi; i canali "
                 "evento numerati DAZN 1-100 esistono come segnaposto (\"No Game Today\") e "
                 "l'assegnazione partita→numero non è pubblica in modo affidabile.")
    lines.append("- App (Prime Video, Netflix, Disney+, TIMVISION, Infinity): nessun EPG lineare "
                 "pubblico, perché sono cataloghi on demand, non palinsesti.")
    lines.append("- Canali locali e radiovisione: copertura parziale, vedi buchi sopra.")
    Path(args.report).write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"canali={len(used_canon)} programmi={len(programmes)} in_onda={len(now_keys)} "
          f"xml={len(xml_bytes)} gz={out_path.stat().st_size}")
    if playlist:
        print(f"copertura lista: {len(playlist) - len(holes)}/{len(playlist)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
