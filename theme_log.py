"""theme_log.py : 날마다 형성된 테마와 1·2등주, 이유 기사를 모아 data/calendar/themes.json 을 만듭니다. (네트워크 없음, 몇 초)

근거  方1강 p32 상승률 상위 종목에서 같은 섹터를 찾는다 / 方5강 p5 대장주 탄생과 관련주 집단 상승(15~30%)
재료  data/날짜.json 의 상승률·거래대금·RS 상위(거래대금과 기사 제목이 있음) + 같은 날 키움 테마 구성종목·52주 신고가·히트맵(등락률만 있음)
묶기  themes_dict.json 의 대표 종목과 기사 제목 속 말로 종목마다 테마를 정함
형성 [추정 기준]  +5% 이상 오른 종목이 ① 상위 목록에 2개 이상이고 그중 하나가 +10% 이상 ② 상위 목록 1개가 +10% 이상이고 모두 3개 이상 ③ 상위 목록에 3개 이상
등수  그날 등락률 순. 거래대금 500억 원 이상이라 상위 목록에 오른 종목을 먼저 세움(거래가 적은 종목이 대장으로 보이지 않게).
      +30% 를 넘는 상장 첫날 종목은 공모가 대비라 등수에서 빼고 '신규상장'으로 따로 묶음
사용  python theme_log.py --data data   (collect.py 가 시황 회차 끝에 자동 실행)
"""
import argparse
import datetime as dt
import json
import re
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
UP, LEAD, NEW = 5.0, 10.0, 30.5
SPLIT = re.compile(r"[…·,;|/]|\.\.+")
BAD = re.compile(r"마감분석|기업주식정보|무슨 회사|장중수급포착|동시 순매수|% ?(상승|하락|급등|강세)? ?마감|원에 거래|주가, \d+월|기록하며|급등락주|VI 발동|공매도|시황|종목상담|MK시그널|\((왼쪽|오른쪽|가운데)|사진")
GOOD = re.compile(r"특징주|기대|수혜|소식|계약|수주|추진|발표|허가|승인|공급|정책|투자|개발|출시|실적|흑자|훈풍|강세에|영향|속|인수")


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def norm(s):
    return re.sub(r"\s", "", str(s or ""))


def num(s):
    try:
        return float(re.sub(r"[%+,\s]", "", str(s)))
    except ValueError:
        return None


class Dict:
    def __init__(self, raw):
        self.kw = {t: [norm(w) for w in v["kw"]] for t, v in raw["themes"].items()}
        self.keyonly = {t for t, v in raw["themes"].items() if v.get("keyonly")}
        self.of = {}
        for t, v in raw["themes"].items():
            for s in v["stocks"]:
                self.of.setdefault(norm(s), set()).add(t)

    def words(self, title, me, names):
        """제목 → 그 종목에 해당하는 테마들. 다른 종목 이야기만 있는 마디('A 급등·B 원전 수주')는 뺌"""
        out, whole = set(), norm(title)
        for seg in SPLIT.split(title or ""):
            q = norm(seg)
            if not q:
                continue
            other = any(n in q for n in names if len(n) >= 2 and n != me and n not in me and me not in n)
            if other and me not in q and me in whole:
                continue
            q = q.replace(me, "")
            out |= {t for t, ws in self.kw.items() if any(w in q for w in ws)}
        return out

    def assign(self, name, news, names):
        """종목 → [테마 최대 2개]. 대표 종목으로 등록된 테마가 기사에도 나오면 그것으로 확정(데이터센터·유가처럼 넓은 말에 끌려가지 않게)"""
        me, sc = norm(name), {}
        for i, a in enumerate((news or [])[:3]):
            for t in self.words(a.get("t"), me, names):
                sc[t] = sc.get(t, 0) + (3 if i == 0 else 2)
        st = self.of.get(me, set()) - self.keyonly
        both = [t for t in st if sc.get(t)]
        far = sorted((t for t in sc if t not in st and sc[t] >= 3 and (not both or t in self.keyonly)), key=lambda t: -sc[t])
        near = sorted(both or st, key=lambda t: -sc.get(t, 0))
        return (near + far if both else far + near)[:2]


def why(theme, rows, D, names):
    """이유로 보여줄 기사 제목 최대 2개. 테마 말이 들어 있고 '왜'가 적힌 제목을 앞에"""
    cand = []
    for k, r in enumerate(rows[:4]):
        for i, a in enumerate((r["news"] or [])[:3]):
            t = a.get("t") or ""
            v = (4 if theme in D.words(t, norm(r["name"]), names) else 0) + (2 if GOOD.search(t) else 0) - (5 if BAD.search(t) else 0) + (1 if norm(r["name"]) in norm(t) else 0) - k * 0.6 - i * 0.3
            cand.append((v, r["name"], a))
    out, seen = [], set()
    for v, n, a in sorted(cand, key=lambda x: -x[0]):
        if v < (1.5 if out else 0) or n in seen or len(out) == 2:   # 첫 제목은 기준을 낮춰 하나는 보이게
            continue
        seen.add(n)
        out.append({"n": n, "t": a["t"], "u": a.get("u", ""), "s": a.get("s", "")})
    return out


def debut(r, d):
    """상장 첫날인가: 공모가 대비 +30% 초과이거나, 그날 기사 제목에 '상장 첫날'"""
    return r["pct"] > NEW or any(re.search("상장 첫날|거래 첫날|증시 입성", a.get("t") or "") and (a.get("d") or "").startswith(d[5:].replace("-", "/")) for a in r["news"][:2])


def day_themes(s, heat, D, d):
    top = {}
    for lst in ("top500", "topAmount", "rs15"):
        for r in s.get(lst) or []:
            p = r.get("pctv") if r.get("pctv") is not None else num(r.get("price"))
            if p is not None and p >= UP and r.get("code"):
                top.setdefault(r["code"], {"code": r["code"], "name": r["name"], "pct": round(p, 2), "amt": round((r.get("amtv") or 0) / 1e8) or None, "news": r.get("news") or []})
    more = {}
    ext = [x for t in s.get("themes") or [] if isinstance(t.get("stocks"), list) for x in t["stocks"]]
    ext += ((s.get("indicators") or {}).get("newHigh") or {}).get("all") or []
    if heat:
        c = {k: i for i, k in enumerate(heat.get("cols") or [])}
        ext += [{"code": r[c["code"]], "name": r[c["name"]], "pct": r[c["pct"]]} for r in heat.get("rows") or []]
    for x in ext:
        if x.get("code") and x["code"] not in top and (x.get("pct") or 0) >= UP:
            more.setdefault(x["code"], {"code": x["code"], "name": x["name"], "pct": round(x["pct"], 2), "amt": None, "news": []})
    names, G = {norm(r["name"]) for r in top.values()}, {}
    for r in top.values():
        for t in (["신규상장"] if debut(r, d) else D.assign(r["name"], r["news"], names)):
            G.setdefault(t, [[], []])[0].append(r)
    for r in more.values():
        if r["pct"] <= NEW:
            for t in D.of.get(norm(r["name"]), set()) - D.keyonly:
                if t in G and t != "신규상장":
                    G[t][1].append(r)
    out = []
    for t, (a, b) in G.items():
        a.sort(key=lambda r: -r["pct"])
        b.sort(key=lambda r: -r["pct"])
        n = len(a) + len(b)
        if t != "신규상장" and not ((len(a) >= 2 and a[0]["pct"] >= LEAD) or (a[0]["pct"] >= LEAD and n >= 3) or len(a) >= 3):
            continue
        big = [r for r in a + b if 15 <= r["pct"] <= NEW]
        out.append({"n": t, "k": n, "lim": sum(29.5 <= r["pct"] <= NEW for r in a + b), "grp": len(big) >= 3,
                    "sc": round(sum(min(r["pct"], 30) for r in a) + 0.3 * sum(r["pct"] for r in b), 1),
                    "m": [[r["code"], r["name"], r["pct"], r["amt"]] for r in (a + b)[:8]], "why": why(t, a, D, names)})
    out.sort(key=lambda x: (x["n"] == "신규상장", -x["sc"]))
    # 종목 구성이 앞 테마에 다 들어 있거나, 1등주가 같고 3종목 이하인 테마는 점수가 높은 쪽만 남김
    keep, seen = [], []
    for x in out:
        ids, lead = {m[0] for m in x["m"]}, x["m"][0][0]
        if any(ids <= y or (lead == z and x["k"] <= 3) for y, z in seen):
            continue
        seen.append((ids, lead))
        keep.append(x)
    return keep[:7]


def build(data, dic=None):
    data = Path(data)
    raw = load(dic or Path(__file__).with_name("themes_dict.json"))
    D, days = Dict(raw), {}
    for f in sorted(data.glob("20*.json")):
        d = load(f) or {}
        ss = d.get("sessions") or {}
        k = next((x for x in ("nxt", "close", "noon") if x in ss), None)
        if not k:
            continue
        days[f.stem] = {"s": k, "t": day_themes(ss[k], load(data / "heat" / f.name), D, f.stem)}
    return {"generated": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "days": days,
            "kw": {t: v["kw"] for t, v in raw["themes"].items()}}


def main(data="data"):
    r = build(data)
    p = Path(data) / "calendar" / "themes.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(r, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    last = max(r["days"]) if r["days"] else "-"
    print(f"테마 기록: {len(r['days'])}거래일, {last} → " + (", ".join(x["n"] for x in r["days"][last]["t"][:4]) if r["days"] else "없음"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    main(ap.parse_args().data)
