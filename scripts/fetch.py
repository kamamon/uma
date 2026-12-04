#!/usr/bin/env python3
"""出馬表・近走・単勝オッズを取得し、合言葉で暗号化して data/ に保存する。
個人で使うための低頻度取得。robots.txt で禁止されていれば何もせず終了する。"""
import base64, datetime as dt, json, os, re, sys, time, urllib.robotparser
import requests
from bs4 import BeautifulSoup

BASE = "https://race.netkeiba.com"
UA = "Mozilla/5.0 (personal-keiba-tool; low-frequency; github-actions)"
WAIT = 3.0
PLACES = {"01": "札幌", "02": "函館", "03": "福島", "04": "新潟", "05": "東京",
          "06": "中山", "07": "中京", "08": "京都", "09": "阪神", "10": "小倉"}
JST = dt.timezone(dt.timedelta(hours=9))
S = requests.Session()
S.headers["User-Agent"] = UA
LOG = {"http": {}, "errors": []}


def get(url):
    time.sleep(WAIT)
    r = S.get(url, timeout=30)
    LOG["http"][str(r.status_code)] = LOG["http"].get(str(r.status_code), 0) + 1
    r.raise_for_status()
    return r


def text_of(r):
    for enc in ("euc-jp", "utf-8"):
        try:
            return r.content.decode(enc)
        except UnicodeDecodeError:
            pass
    return r.content.decode("euc-jp", "replace")


def robots_ok(paths):
    try:
        r = S.get(BASE + "/robots.txt", timeout=30)
    except Exception as e:
        LOG["errors"].append(f"robots: {e}")
        return False
    if r.status_code == 404:
        return True
    if r.status_code != 200:
        LOG["errors"].append(f"robots: HTTP {r.status_code}")
        return False
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(r.text.splitlines())
    return all(rp.can_fetch(UA, BASE + p) for p in paths)


def race_ids(html):
    ids = []
    for m in re.finditer(r"race_id=(\d{12})", html):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    return ids


def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()


def parse_card(html):
    soup = BeautifulSoup(html, "html.parser")
    name = soup.select_one(".RaceName")
    info = soup.select_one(".RaceData01")
    horses = []
    for tr in soup.select("tr.HorseList"):
        a = tr.select_one('a[href*="/horse/"]')
        if not a:
            continue
        nums = []
        for td in tr.find_all("td", limit=4):
            t = clean(td.get_text())
            if re.fullmatch(r"\d{1,2}", t):
                nums.append(int(t))
        jk = tr.select_one('a[href*="/jockey/"]')
        form = []
        for td in tr.find_all("td"):
            cls = " ".join(td.get("class") or [])
            if "Past" not in cls:
                continue
            pos = None
            n = td.select_one(".Num")
            if n and re.search(r"\d+", n.get_text()):
                pos = int(re.search(r"\d+", n.get_text()).group())
            else:
                m = re.search(r"Ranking_(\d+)", cls)
                if m:
                    pos = int(m.group(1))
            if pos:
                form.append(pos)
        horses.append({
            "no": nums[-1] if nums else len(horses) + 1,
            "waku": nums[0] if len(nums) > 1 else None,
            "name": clean(a.get_text()),
            "jockey": clean(jk.get_text()) if jk else "",
            "form": "-".join(str(p) for p in form[:5]),
            "odds": "", "pop": "",
        })
    return clean(name.get_text()) if name else "", clean(info.get_text()) if info else "", horses


def parse_odds(js):
    out = {}
    try:
        table = (js.get("data") or {}).get("odds", {}).get("1", {})
        for k, v in table.items():
            o = v[0] if isinstance(v, list) else v
            try:
                o = float(o)
            except (TypeError, ValueError):
                continue
            if o > 1:
                pop = v[2] if isinstance(v, list) and len(v) > 2 else ""
                out[int(k)] = (o, str(pop))
    except Exception as e:
        LOG["errors"].append(f"odds parse: {e}")
    return out


def fetch_day(date):
    html = text_of(get(f"{BASE}/top/race_list_sub.html?kaisai_date={date}"))
    races = []
    for rid in race_ids(html):
        try:
            name, info, horses = parse_card(text_of(get(f"{BASE}/race/shutuba_past.html?race_id={rid}")))
            if not horses:
                name, info, horses = parse_card(text_of(get(f"{BASE}/race/shutuba.html?race_id={rid}")))
            try:
                odds = parse_odds(get(f"{BASE}/api/api_get_jra_odds.html?race_id={rid}&type=1&action=init").json())
            except Exception as e:
                odds = {}
                LOG["errors"].append(f"{rid} odds: {e}")
            for h in horses:
                if h["no"] in odds:
                    h["odds"], h["pop"] = odds[h["no"]]
            races.append({"id": rid, "place": PLACES.get(rid[4:6], rid[4:6]), "r": int(rid[10:12]),
                          "name": name, "info": info, "horses": horses})
        except Exception as e:
            LOG["errors"].append(f"{rid}: {e}")
    return races


def encrypt(obj, password):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(hashes.SHA256(), 32, salt, 200000).derive(password.encode())
    ct = AESGCM(key).encrypt(iv, json.dumps(obj, ensure_ascii=False).encode(), None)
    return base64.b64encode(salt + iv + ct).decode()


def main():
    password = os.environ.get("KEIBA_PASS", "")
    now = dt.datetime.now(JST)
    arg = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else ""
    if arg:
        dates = [arg]
    else:
        dates = [now.strftime("%Y%m%d")]
        if now.hour >= 18:
            dates.append((now + dt.timedelta(days=1)).strftime("%Y%m%d"))
    os.makedirs("data", exist_ok=True)
    status = {"updated": now.strftime("%Y-%m-%d %H:%M"), "days": []}
    if not password:
        LOG["errors"].append("合言葉(KEIBA_PASS)が未設定です")
    elif not robots_ok(["/top/race_list_sub.html", "/race/shutuba_past.html", "/api/api_get_jra_odds.html"]):
        LOG["errors"].append("robots.txt で許可されていないため取得を中止しました")
    else:
        try:
            idx = json.load(open("data/index.json"))
        except Exception:
            idx = {"dates": []}
        for d in dates:
            try:
                races = fetch_day(d)
            except Exception as e:
                LOG["errors"].append(f"{d}: {e}")
                races = []
            status["days"].append({"date": d, "races": len(races),
                                   "horses": sum(len(r["horses"]) for r in races),
                                   "with_odds": sum(1 for r in races if any(h["odds"] for h in r["horses"])),
                                   "with_form": sum(1 for r in races if any(h["form"] for h in r["horses"]))})
            if races:
                with open(f"data/{d}.enc", "w") as f:
                    f.write(encrypt({"date": d, "updated": status["updated"], "races": races}, password))
                if d not in idx["dates"]:
                    idx["dates"].append(d)
        idx["dates"] = sorted(idx["dates"])[-12:]
        for fn in os.listdir("data"):
            if fn.endswith(".enc") and fn[:-4] not in idx["dates"]:
                os.remove(os.path.join("data", fn))
        json.dump(idx, open("data/index.json", "w"))
    status.update(http=LOG["http"], errors=LOG["errors"][:20])
    json.dump(status, open("data/status.json", "w"), ensure_ascii=False, indent=1)
    print(json.dumps(status, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
