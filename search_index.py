"""search_index.py : 사이트 🔍 검색이 읽는 data/calendar/search.json 을 만듭니다. (네트워크 없음, 1~2초)

담는 것  ① 종목(data/stocks + 최근 히트맵 상위 300) ② 종목별 오른·내린 이유 기사 제목(날짜별) ③ 뉴스 제목(최근 NEWS_DAYS일)
안 담는 것  관심종목·메모·매매일지(암호화 자료). 테마는 themes.json, 일정은 calendar.json 을 화면이 직접 찾습니다.
사용  python search_index.py --data data   (collect.py·newsdigest.py 끝에서 자동 실행)
"""
import argparse
import datetime as dt
import json
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
NEWS_DAYS = 90


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def build(data):
    data = Path(data)
    stk, why = {}, []
    for f in sorted((data / "stocks").glob("*.json")):
        d = load(f) or {}
        if d.get("name"):
            ap = d.get("appear") or []
            stk[f.stem] = [f.stem, d["name"], d.get("market") or "", len({a.get("date") for a in ap}), max((a.get("date") or "" for a in ap), default="")]
    heat = sorted((data / "heat").glob("20*.json"))
    for r in (load(heat[-1]) or {}).get("rows", []) if heat else []:
        stk.setdefault(r[0], [r[0], r[1], r[2], 0, ""])
    for f in sorted(data.glob("20*.json"), reverse=True):
        d = load(f) or {}
        ss = d.get("sessions") or {}
        s = next((ss[x] for x in ("nxt", "close", "noon") if x in ss), None)
        seen = set()
        for lst in ("top500", "topAmount", "down5"):
            for r in (s or {}).get(lst) or []:
                if r.get("code") and r["code"] not in seen and r.get("reason") and "확인 안 됨" not in r["reason"]:
                    seen.add(r["code"])
                    why.append([f.stem, r["code"], r["name"], r.get("price") or "", r["reason"]])
    news = []
    for f in sorted((data / "news").glob("20*.json"), reverse=True)[:NEWS_DAYS]:
        seen = set()
        for ed, e in ((load(f) or {}).get("editions") or {}).items():
            for c in e.get("categories") or []:
                for x in c.get("items") or []:
                    if x.get("t") and x["t"] not in seen:
                        seen.add(x["t"])
                        news.append([f.stem, x["t"], x.get("s") or ""])
    return {"generated": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "stocks": sorted(stk.values(), key=lambda r: (-r[3], r[1])), "why": why, "news": news}


def main(data="data"):
    r = build(data)
    p = Path(data) / "calendar" / "search.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(r, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"검색 색인: 종목 {len(r['stocks'])} · 이유 {len(r['why'])} · 뉴스 {len(r['news'])}건, {p.stat().st_size // 1024}KB")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    main(ap.parse_args().data)
