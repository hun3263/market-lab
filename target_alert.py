"""target_alert.py : 관심종목 목표가 도달 알림 (요청 4-1, 2026-12-13). 조회 전용 · 주문 기능 없음.

목표가 파일  ~/market-lab-targets.txt  — 서버에만 있는 글 파일(깃·사이트에 올라가지 않음). TARGETS_FILE 로 경로를 바꿀 수 있음.
             한 줄에 하나:  종목코드  목표가  방향  메모(선택)      # 뒤는 설명(무시)
               005930  200000  이상  신고가 돌파 확인
               000660  650,000 이하  눌림 매수 검토
             방향: 이상(돌파·>=) = 현재가가 목표가 이상이 되면 / 이하(이탈·<=) = 이하가 되면
흐름  zone_alert.py 가 장중(09:00~15:30, 평일) 10분마다 돌 때 함께 실행 → 현재가(ka10001) 확인 → 도달하면 ntfy 알림
알림  NTFY_TOPIC (zone_alert 와 같은 채널). 같은 줄(종목·목표가·방향)은 하루 한 번만.
시험  python3 target_alert.py --dry  → 시각 제한 없이 현재가·도달 여부만 화면에 출력(알림·기록 없음)
주의  알림은 '확인할 때가 됐다'는 신호입니다. 매매 여부는 체크리스트로 사람이 정합니다.
"""
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

import collect
from zone_alert import CACHE, KST, notify

TARGETS = Path(os.environ.get("TARGETS_FILE", Path.home() / "market-lab-targets.txt"))
UP = {"이상", "돌파", ">=", "≥", "상향"}
DN = {"이하", "이탈", "<=", "≤", "하향"}


def parse(text):
    """목표가 파일 글 → ([{code, price, up, memo, line}], [형식이 틀린 줄 번호])"""
    out, bad = [], []
    for n, raw in enumerate(text.splitlines(), 1):
        s = raw.split("#", 1)[0].strip()
        if not s:
            continue
        t = s.split(None, 3)
        if len(t) < 3:
            bad.append(n)
            continue
        code, way = t[0].upper(), t[2]
        try:
            price = float(t[1].replace(",", ""))
        except ValueError:
            bad.append(n)
            continue
        if not re.fullmatch(r"[0-9A-Z]{6}", code) or way not in UP | DN or price <= 0:
            bad.append(n)
            continue
        out.append({"code": code, "price": price, "up": way in UP, "memo": t[3] if len(t) > 3 else "", "line": n})
    return out, bad


def main(dry=False, now=None, src=None):
    now = now or dt.datetime.now(KST)
    if not dry and (now.weekday() >= 5 or not ("0900" <= now.strftime("%H%M") <= "1530")):
        return
    if not TARGETS.exists():
        if dry:
            print(f"[시험] 목표가 파일이 없습니다: {TARGETS}")
        return
    items, bad = parse(TARGETS.read_text(encoding="utf-8"))
    if bad:
        print(f"[경고] 목표가 파일 {bad}번째 줄은 형식이 맞지 않아 건너뜀 (종목코드 목표가 이상|이하 메모)", file=sys.stderr)
    if not items:
        return
    CACHE.mkdir(parents=True, exist_ok=True)
    sent_path = CACHE / f"targets_{now.date().isoformat()}.json"
    sent = [] if dry else (json.loads(sent_path.read_text()) if sent_path.exists() else [])
    os.environ.setdefault("KIWOOM_EXCHANGE", "KRX")
    src = src or collect.KiwoomSource("close")
    px = {}
    for it in items:
        key = f"{it['code']}-{it['price']:g}-{'U' if it['up'] else 'D'}"
        if key in sent:
            continue
        if it["code"] not in px:                       # 같은 종목 여러 줄이면 현재가는 한 번만 조회
            try:
                r = src._call("/api/dostk/stkinfo", "ka10001", {"stk_cd": it["code"]})[0]
                px[it["code"]] = (abs(float(str(r["cur_prc"]).replace(",", "").replace("+", ""))), r.get("stk_nm") or it["code"])
            except Exception as e:
                print(f"[건너뜀] {it['code']}: {type(e).__name__}", file=sys.stderr)
                px[it["code"]] = None
        if not px[it["code"]]:
            continue
        cur, name = px[it["code"]]
        hit = cur >= it["price"] if it["up"] else cur <= it["price"]
        way = "이상" if it["up"] else "이하"
        if dry:
            print(f"[시험] {name}({it['code']}) 현재 {cur:,.0f} · 목표 {it['price']:,.0f} {way} → {'도달' if hit else '미도달'}")
        if not hit:
            continue
        title = f"🎯 {name} 목표가 {'돌파' if it['up'] else '이탈'}"
        body = (f"{name}({it['code']}) 현재 {cur:,.0f}원 · 목표 {it['price']:,.0f}원 {way} ({(cur / it['price'] - 1) * 100:+.2f}%)"
                + (f"\n메모: {it['memo']}" if it["memo"] else "")
                + "\n알림은 확인 신호입니다. 매매 여부는 체크리스트로 직접 판단하세요.")
        if dry:
            print(f"[시험 알림] {title} | {body}")
            continue
        notify(title, body)
        sent.append(key)
    if not dry:
        sent_path.write_text(json.dumps(sent), encoding="utf-8")


if __name__ == "__main__":
    try:
        main(dry="--dry" in sys.argv)
    except Exception as e:
        print(f"[경고] 목표가 알림 실패: {type(e).__name__}", file=sys.stderr)
