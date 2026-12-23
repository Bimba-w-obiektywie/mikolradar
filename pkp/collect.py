#!/usr/bin/env python3
"""Pobiera dane z API PKP PLK (https://pdp-api.plk-sa.pl) i zapisuje lekkie pliki JSON dla strony.
Klucz API jest TYLKO w zmiennej środowiskowej PLK_API_KEY (GitHub Secret). Nigdy w HTML.

Użycie:  python pkp/collect.py out        -> zapisuje out/trains.json, out/routes.json, out/stations.json
         python pkp/collect.py --selftest -> test na danych sztucznych (bez klucza i sieci)
"""
import os, sys, json, time, urllib.request, urllib.parse, urllib.error, datetime as dt
from zoneinfo import ZoneInfo

BASE = "https://pdp-api.plk-sa.pl/api/v1"
TZ = ZoneInfo("Europe/Warsaw")
MAX_PAGES = int(os.environ.get("MAX_PAGES", "8"))
GHOST_MIN = 15  # pociąg bez potwierdzeń dłużej niż tyle po planowym końcu trasy = duch


class Quota(Exception):
    pass


def http(path, params=None, key=None):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"X-API-Key": key, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise Quota("429 – limit zapytań wyczerpany")
        raise


def first_list(j):
    """Znajduje listę słowników w odpowiedzi (API różnie nazywa pola)."""
    if isinstance(j, list):
        return j
    if isinstance(j, dict):
        for k in ("stations", "items", "data", "results", "routes", "trains"):
            if isinstance(j.get(k), list):
                return j[k]
        for v in j.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
    return []


def pick(d, *names, default=None):
    for n in names:
        if n in d and d[n] is not None:
            return d[n]
    return default


def ts(s):
    """Czas lokalny (Europe/Warsaw, bez strefy w danych) -> epoch sekund."""
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(str(s).replace("Z", ""))
        if d.tzinfo is None:
            d = d.replace(tzinfo=TZ)
        return int(d.timestamp())
    except Exception:
        return None


def build(trains, names, coords, meta, now):
    """Czysta funkcja: z surowych pociągów robi (lista aktywnych, trasy, użyte stacje)."""
    active, routes, used, minfo = [], {}, {}, {}
    for t in trains:
        sid, oid = pick(t, "scheduleId"), pick(t, "orderId")
        date = str(pick(t, "operatingDate", default=""))[:10]
        stops = pick(t, "stations", default=[]) or []
        if sid is None or oid is None or len(stops) < 2:
            continue
        tid = f"{date.replace('-', '')}_{sid}_{oid}"
        stops = sorted(stops, key=lambda s: pick(s, "plannedSequenceNumber", "actualSequenceNumber", default=0))
        rows, delay, last_conf = [], 0, -1
        for i, s in enumerate(stops):
            pa, pd = ts(pick(s, "plannedArrival")), ts(pick(s, "plannedDeparture"))
            aa, ad = ts(pick(s, "actualArrival")), ts(pick(s, "actualDeparture"))
            conf = bool(pick(s, "isConfirmed", default=False)) or aa is not None or ad is not None
            if conf:
                last_conf = i
                if ad is not None and pd is not None:
                    delay = round((ad - pd) / 60)
                elif aa is not None and pa is not None:
                    delay = round((aa - pa) / 60)
                else:
                    delay = int(pick(s, "departureDelayMinutes", "arrivalDelayMinutes", default=0) or 0)
            pl = pick(s, "platform", "platformNumber", "plannedPlatform", "arrivalPlatform", "departurePlatform", "actualPlatform")
            tr = pick(s, "track", "trackNumber", "plannedTrack", "arrivalTrack", "departureTrack", "actualTrack")
            rows.append([pick(s, "stationId"), pa, pd, aa, ad, conf, str(pl) if pl not in (None, "") else "", str(tr) if tr not in (None, "") else ""])
        # czasy efektywne
        eff, d = [], 0
        for i, (stn, pa, pd, aa, ad, conf, _pl, _tr) in enumerate(rows):
            if conf:
                ea = aa if aa is not None else (pa + delay * 60 if pa is not None and i == last_conf else pa)
                ed = ad if ad is not None else (pd + delay * 60 if pd is not None and i == last_conf else pd)
                if i == last_conf:
                    d = delay
                else:
                    d = round(((ad if ad is not None else aa) - (pd if pd is not None else pa)) / 60) \
                        if (ad is not None or aa is not None) and (pd is not None or pa is not None) else d
            else:
                ea = pa + d * 60 if pa is not None else None
                ed = pd + d * 60 if pd is not None else None
            eff.append([ea if ea is not None else ed, ed if ed is not None else ea])
        # opóźnienie rośnie, jeśli pociąg spóźnia się na kolejną stację
        if 0 <= last_conf < len(rows) - 1:
            nxt = eff[last_conf + 1][0]
            if nxt is not None and now > nxt:
                late = (now - nxt) // 60
                if late > 0:
                    delay += late
                    for j in range(last_conf + 1, len(rows)):
                        for k in (0, 1):
                            if eff[j][k] is not None:
                                eff[j][k] += late * 60
        first_t = eff[0][1] if eff[0][1] is not None else eff[0][0]
        last_t = next((x[1] for x in reversed(eff) if x[1] is not None), None)
        if last_t is None or last_t < now - 6 * 3600 or (first_t is not None and first_t > now + 8 * 3600):
            continue
        m = meta.get((str(sid), str(oid)), {})
        for r in rows:
            used[r[0]] = 1
        routes[tid] = [[r[0], e[0], e[1], r[1], r[2], 1 if r[5] else 0, r[6], r[7]] for r, e in zip(rows, eff)]
        minfo[tid] = [str(m.get("num") or oid), m.get("cat") or "", m.get("name") or "", m.get("car") or ""]
        # aktywny? (ma potwierdzenia i nie skończył albo startuje za chwilę)
        finished = last_conf == len(rows) - 1
        ghost = last_t < now - GHOST_MIN * 60
        started = last_conf >= 0
        soon = first_t is not None and -30 * 60 < first_t - now < 15 * 60
        if finished or ghost or not (started or soon):
            continue
        item = {"id": tid, "n": str(m.get("num") or oid), "c": m.get("cat") or "", "k": m.get("car") or "",
                "nm": m.get("name") or "", "dl": delay,
                "fr": names.get(str(rows[0][0]), ""), "to": names.get(str(rows[-1][0]), "")}
        if started:
            i = last_conf
            a, b = coords.get(str(rows[i][0])), coords.get(str(rows[i + 1][0]))
            tdep = eff[i][1] if eff[i][1] is not None else eff[i][0]
            tarr = eff[i + 1][0] if eff[i + 1][0] is not None else eff[i + 1][1]
            if a and b and tdep is not None and tarr is not None:
                if tarr <= tdep:
                    tarr = tdep + 60
                item["seg"] = [a[0], a[1], tdep, b[0], b[1], tarr]
            item["ls"] = names.get(str(rows[i][0]), "")
            item["lt"] = tdep
            item["ns"] = names.get(str(rows[i + 1][0]), "")
            item["nt"] = tarr
        else:
            a = coords.get(str(rows[0][0]))
            if a and first_t is not None:
                item["seg"] = [a[0], a[1], first_t, a[0], a[1], first_t + 60]
            item["ls"] = names.get(str(rows[0][0]), "")
            item["lt"] = first_t
            item["wait"] = 1
        active.append(item)
    return active, routes, used, minfo


def read_names(j):
    n = {}
    if isinstance(j, dict):
        s = j.get("stations")
        if isinstance(s, dict):
            n.update({str(k): v if isinstance(v, str) else pick(v, "name", default="") for k, v in s.items()})
        d = j.get("dictionaries")
        if isinstance(d, dict) and isinstance(d.get("stations"), dict):
            n.update({str(k): v if isinstance(v, str) else pick(v, "name", default="") for k, v in d["stations"].items()})
    return n


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def fetch_stations(key):
    out = {}
    j = http("/dictionaries/stations", {"page": 1, "pageSize": 10000}, key)
    for s in first_list(j):
        i = pick(s, "id", "stationId")
        lat, lng = pick(s, "latitude", "lat"), pick(s, "longitude", "lng", "lon")
        if i is None:
            continue
        out[str(i)] = [pick(s, "name", "stationName", default=""),
                       round(float(lat), 4) if lat is not None else None,
                       round(float(lng), 4) if lng is not None else None]
    return out


def fetch_meta(key, today):
    meta = {}
    page = 1
    while page <= MAX_PAGES:
        j = http("/schedules", {"dateFrom": today, "dateTo": today, "page": page, "pageSize": 1000}, key)
        for r in first_list(j):
            meta[f"{r.get('scheduleId')}|{r.get('orderId')}"] = {
                "num": pick(r, "nationalNumber", "trainNumber"), "cat": pick(r, "commercialCategorySymbol"),
                "car": pick(r, "carrierCode"), "name": pick(r, "name")}
        pg = j.get("pagination") if isinstance(j, dict) else None
        if not (pg and pg.get("hasNextPage")):
            break
        page += 1
    return meta


def fetch_ops(key):
    trains, names, page = [], {}, 1
    sizes = [2000, 1000, 500, 100]
    size = sizes[0]
    while page <= MAX_PAGES:
        try:
            j = http("/operations", {"fullRoutes": "true", "withPlanned": "true", "page": page, "pageSize": size}, key)
        except urllib.error.HTTPError as e:
            if e.code == 400 and page == 1 and size != sizes[-1]:
                size = sizes[sizes.index(size) + 1]
                continue
            raise
        trains += first_list(j) if not isinstance(j, dict) or "trains" not in j else j["trains"]
        names.update(read_names(j))
        pg = j.get("pagination") if isinstance(j, dict) else None
        if not (pg and pg.get("hasNextPage")):
            break
        page += 1
    return trains, names


def main(out):
    key = os.environ.get("PLK_API_KEY", "").strip()
    if not key:
        sys.exit("Brak PLK_API_KEY (dodaj sekret w ustawieniach repozytorium)")
    os.makedirs(out, exist_ok=True)
    now = int(time.time())
    state = load(os.path.join(out, "state.json"), {})
    try:
        ver = json.dumps(http("/data-version", None, key), sort_keys=True)
    except Quota as e:
        print(e); return
    except Exception as e:
        print("data-version:", e); ver = None
    if ver and state.get("ver") == ver and now - state.get("t", 0) < 20 * 60 and os.path.exists(os.path.join(out, "trains.json")):
        print("Bez zmian – pomijam"); return
    try:
        sp = os.path.join(out, "stations.json")
        stations = load(sp, {})
        if not stations or now - os.path.getmtime(sp) > 7 * 86400:
            stations = fetch_stations(key); save(sp, stations)
        mp = os.path.join(out, "meta.json")
        today = dt.datetime.now(TZ).strftime("%Y-%m-%d")
        meta = load(mp, {})
        if meta.get("day") != today or now - meta.get("t", 0) > 6 * 3600:
            try:
                meta = {"day": today, "t": now, "m": fetch_meta(key, today)}; save(mp, meta)
            except Quota:
                raise
            except Exception as e:
                print("harmonogram:", e); meta = meta or {"m": {}}
        mm = {tuple(k.split("|")): v for k, v in meta.get("m", {}).items()}
        trains, names = fetch_ops(key)
    except Quota as e:
        print(e); return  # zostają stare pliki
    coords = {k: (v[1], v[2]) for k, v in stations.items() if v[1] is not None and v[2] is not None}
    for k, v in stations.items():
        names.setdefault(k, v[0])
    try:
        k0 = sorted(set(k for t in trains[:50] for s in (t.get("stations") or []) for k in s))
        print("Pola przystanku w API:", k0)
    except Exception:
        pass
    active, routes, used, minfo = build(trains, names, coords, mm, now)
    save(os.path.join(out, "trains.json"), {"ts": now, "trains": active})
    save(os.path.join(out, "routes.json"), {"ts": now, "st": {k: stations.get(k, [names.get(k, "")])[:3] for k in map(str, used)}, "r": routes, "m": minfo})
    save(os.path.join(out, "state.json"), {"ver": ver, "t": now})
    print(f"OK: {len(active)} aktywnych, {len(routes)} tras")


def selftest():
    now = ts("2026-12-23T12:00:00")
    names = {"1": "Warszawa Wschodnia", "2": "Łowicz", "3": "Kutno", "4": "Poznań Główny"}
    coords = {"1": (52.2519, 21.0359), "2": (52.1066, 19.9437), "3": (52.2311, 19.3624), "4": (52.4026, 16.9115)}
    meta = {("10", "20"): {"num": "37150", "cat": "IC", "car": "IC", "name": "HALNY"},
            ("11", "21"): {"num": "ET22-1139", "cat": "TC", "car": "PKPC", "name": ""}}
    def st(i, pa, pd, aa=None, ad=None, c=False, seq=0):
        d = {"stationId": i, "plannedSequenceNumber": seq, "plannedArrival": pa, "plannedDeparture": pd, "isConfirmed": c}
        if aa: d["actualArrival"] = aa
        if ad: d["actualDeparture"] = ad
        return d
    trains = [
        {"scheduleId": 10, "orderId": 20, "operatingDate": "2026-12-23", "stations": [
            st(1, "2026-12-23T11:00:00", "2026-12-23T11:05:00", "2026-12-23T11:02:00", "2026-12-23T11:08:00", True, 1),
            st(2, "2026-12-23T11:50:00", "2026-12-23T11:52:00", "2026-12-23T11:55:00", "2026-12-23T11:57:00", True, 2),
            dict(st(3, "2026-12-23T12:20:00", "2026-12-23T12:22:00", seq=3), platform=2, track=4),
            st(4, "2026-12-23T13:40:00", None, seq=4)]},
        {"scheduleId": 11, "orderId": 21, "operatingDate": "2026-12-23", "stations": [
            st(1, "2026-12-23T11:30:00", "2026-12-23T11:40:00", c=False, seq=1),
            st(4, "2026-12-23T14:30:00", None, seq=2)]},
        {"scheduleId": 12, "orderId": 22, "operatingDate": "2026-12-22", "stations": [
            st(1, "2026-12-22T01:00:00", "2026-12-22T01:05:00", "2026-12-22T01:00:00", "2026-12-22T01:05:00", True, 1),
            st(2, "2026-12-22T02:00:00", None, "2026-12-22T02:00:00", None, True, 2)]},
    ]
    act, routes, used, minfo = build(trains, names, coords, meta, now)
    ids = {a["id"] for a in act}
    assert "20261223_10_20" in ids, act
    a = next(x for x in act if x["id"] == "20261223_10_20")
    assert a["n"] == "37150" and a["c"] == "IC" and a["ls"] == "Łowicz" and a["ns"] == "Kutno", a
    assert a["dl"] == 5 and a["seg"][2] == ts("2026-12-23T11:57:00"), a
    assert a["seg"][5] == ts("2026-12-23T12:25:00"), a   # plan 12:20 + 5 min
    b = next(x for x in act if x["id"] == "20261223_11_21")
    assert b.get("wait") == 1 and b["n"] == "ET22-1139", b   # planowo 11:40, brak potwierdzenia = czeka na stacji początkowej
    assert "20261222_12_22" not in routes
    assert routes["20261223_10_20"][2][6:] == ["2", "4"] and routes["20261223_10_20"][0][6:] == ["", ""]
    assert len(routes["20261223_10_20"]) == 4 and used and minfo["20261223_10_20"][0] == "37150"
    print("selftest OK:", json.dumps(a, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        selftest()
    else:
        main(sys.argv[1] if len(sys.argv) > 1 else "out")
