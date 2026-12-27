"""tg.py : 텔레그램 일정·타점 알림 v4 (조회와 알림만 함, 주문 기능 없음)

사용법  python tg.py [명령]          처음 설치: bash server/tg-setup.sh
  (없음)   장중 10분마다 목표가 확인, 닿으면 알림 (target_alert.py 를 그대로 씀)
  eve      장 전날 21:00~22:30, 평일 07:30 : ① 일정 ② 타점 브리핑. 하루에 한 번씩만 보냄
  day      평일 저녁 : 그날 전 종목 시가·고가·저가·종가·거래량을 비공개 저장소에 저장(저녁 브리핑 계산용)
  cal      일정 글을 지금 보냄        brief    타점 브리핑을 지금 보냄
  install  예약(cron) 등록           key      비공개 저장소 열쇠를 만들고 공개 열쇠를 텔레그램으로 보냄
  link     열쇠가 등록될 때까지 기다렸다가 연결하고, 처음 한 번 과거 일봉(hist)도 올림      setup  봇 토큰을 처음 넣을 때

봇 토큰은 서버의 ~/.market-lab-tg.json, 비공개 저장소 열쇠는 ~/.ssh/id_market_memo 에만 있습니다. 이 파일에는 비밀값이 없습니다.
브리핑 형식(~/tg-brief.txt): '## 0|day=2026-12-28' 요약, '## 종목코드|가격=알림 제목|…' 종목 글. 가격은 '이하로 내려오면' 알림.
"""
import csv
import datetime as dt
import getpass
import gzip
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ML, H = pathlib.Path(__file__).resolve().parent, pathlib.Path.home()
CONF, NOTE = H / ".market-lab-tg.json", H / "tg-brief.txt"
CACHE, MEMO, KEY = H / ".market-lab-cache" / "alerts-tg", H / "market-lab-memo", H / ".ssh" / "id_market_memo"
API, REPO = "https://api.telegram.org", "git@github.com:hun3263/market-lab-memo.git"
CAL = "https://raw.githubusercontent.com/hun3263/market-lab/main/data/calendar/calendar.json"
# 휴장일(2027년은 추정): 새로 정해지면 여기와 calendar_base.csv 를 고칩니다
CLOSED = ("2026-12-25 2026-12-31 2027-01-01 2027-02-08 2027-02-09 2027-03-01 2027-05-05 2027-05-13 2027-08-16 "
          "2027-09-14 2027-09-15 2027-09-16 2027-10-04 2027-10-11 2027-12-27 2027-12-31").split()
DAY1, D = dt.timedelta(days=1), dt.date.fromisoformat
told = set()


def shut(d):
    return d.weekday() > 4 or str(d) in CLOSED


def md(d, wd=True):
    return f"{d.month}/{d.day}" + (f"({'월화수목금토일'[d.weekday()]})" if wd else "")


# ── 텔레그램 ──
def api(token, method, **kw):
    data = urllib.parse.urlencode(kw).encode()
    with urllib.request.urlopen(f"{API}/bot{token}/{method}", data, timeout=20) as r:
        return json.load(r)["result"]


def post(text, quiet=False):
    c = json.loads(CONF.read_text())
    api(c["token"], "sendMessage", chat_id=c["chat"], text=text[:4000], disable_notification=str(quiet).lower(),
        disable_web_page_preview="true")
    print("sent:", text.split("\n")[0])


# ── 일정 (data/calendar/calendar.json) ──
def cal_text(day):
    """day(다음 거래일)의 일정과 재료. 그 주의 첫 거래일이면 한 주 일정과 앞으로 두 달 재료까지"""
    try:
        with urllib.request.urlopen(CAL, timeout=20) as r:
            ev = json.load(r)["events"]
    except Exception:
        ev = json.loads((ML / "data" / "calendar" / "calendar.json").read_text(encoding="utf-8"))["events"]
    at = lambda e: D(e.get("kst") or e["date"])
    left = lambda e: sum(not shut(day + DAY1 * k) for k in range(1, (at(e) - day).days + 1))    # 남은 거래일
    mon = day - DAY1 * day.weekday()
    week = all(shut(mon + DAY1 * k) for k in range(day.weekday()))
    out = []
    for k in range(7) if week else [day.weekday()]:
        d = mon + DAY1 * k
        names = [e["title"] for e in ev if at(e) == d]
        if names:
            out.append(f"{md(d)} " + ", ".join(names) if week else "\n".join("· " + n for n in names))
    head = f"[이번 주 일정] {md(mon)}~{md(mon + DAY1 * 6)}" if week else f"[내일 일정] {md(day)}"
    out = [head] + (out or ["정해진 일정 없음"])
    pick = sorted((e for e in ev if e.get("pick") and at(e) >= day), key=at)
    pick = [e for e in pick if left(e) <= (50 if week else 20)]
    if pick:
        out.append("\n[날짜가 정해진 재료]\nD-는 남은 거래일, 정리 참고일은 방배동 기준으로 파는 때" + ("" if week else "\n"))
    for e in pick:
        line = ("\n" if week else "") + f"D-{left(e)} {e['title']}\n  {md(at(e))}" + (" 추정" if e.get("status") == "estimated" else "") \
            + (f" · {e['themes'].replace('_', ' ')}" if e.get("themes") else "")
        if e.get("out"):
            a, b = map(D, e["out"])
            span = md(a, False) + ("" if a == b else "~" + md(b, False))
            line += f" · 정리 참고일 {span}" + (" ← 내일" if a <= day <= b else ", 지남" if day > b else "")
        if week and e.get("impact"):
            line += "\n  " + e["impact"]
        out.append(line)
    return "\n".join(out + ["\n전체 일정 https://hun3263.github.io/market-lab/#cal"])


# ── 타점 브리핑 ──
def briefs(day=None):
    out = {}
    for part in ("\n" + NOTE.read_text(encoding="utf-8")).split("\n## ")[1:]:
        head, _, text = part.partition("\n")
        code, *more = head.strip().split("|")
        out[code] = (dict(x.split("=", 1) for x in more), text.strip())
    if day and not out["0"][0]["day"] == str(day):
        raise KeyError("brief is for another day")
    return out


def send_all():
    for n, (_, text) in enumerate(briefs().values()):
        post(text, quiet=n > 0)


def send(title, body):
    """target_alert 가 부르는 알림: 제목을 브리핑의 말로 바꾸고, 그날 그 종목의 첫 알림에는 설명을 붙임"""
    m = re.search(r"\((\w{6})\)\D*([\d,]+)\D*([\d,]+)", body)
    try:
        levels, text = briefs(dt.date.today())[m[1]]
        title = levels.get(m[3].replace(",", ""), title)
        if m[1] not in told:
            body = f"{body}\n\n{text}"
        told.add(m[1])
    except (KeyError, TypeError, ValueError, OSError):
        pass
    post(f"{title}\n{body}")


# ── 비공개 저장소 (Claude 가 쓴 브리핑을 받고, 종가 파일과 발송 기록을 올림) ──
def git(*a):
    return subprocess.run(["git", "-C", str(MEMO), *a], capture_output=True, text=True, timeout=120)


def memo():
    """최신으로 받은 저장소 폴더. 아직 연결되지 않았으면 None"""
    if (MEMO / ".git").exists():
        git("pull", "-q", "--rebase", "--autostash")
        return MEMO
    if not KEY.exists():
        return None
    new = MEMO.with_name(f"{MEMO.name}.{os.getpid()}")
    ssh = f"ssh -i {KEY} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -F /dev/null"
    r = subprocess.run(["git", "clone", "-q", "-c", f"core.sshCommand={ssh}", "-c", "user.name=market-lab-server",
                        "-c", "user.email=market-lab-server@users.noreply.github.com", REPO, str(new)],
                       capture_output=True, text=True, timeout=180)
    if r.returncode == 0 and not MEMO.exists():
        new.rename(MEMO)
    shutil.rmtree(new, ignore_errors=True)
    return MEMO if (MEMO / ".git").exists() else None


def upload(name, data, why):
    """brief/ 아래 파일 하나(글 또는 바이트)를 쓰고 올림. 성공하면 True"""
    if not memo():
        return False
    p = MEMO / "brief" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode())
    git("add", "brief")
    if git("diff", "--cached", "--quiet").returncode:
        git("commit", "-q", "-m", why)
    for _ in range(3):
        if git("push", "-q").returncode == 0:
            return True
        time.sleep(3)
        git("pull", "-q", "--rebase")
    return False


def fetch():
    new = (memo() or MEMO) / "brief" / "tg-brief.txt"
    if new.exists():
        s = new.read_text(encoding="utf-8")
        old = NOTE.read_text(encoding="utf-8") if NOTE.exists() else ""
        if re.findall(r"day=([\d-]+)", s)[:1] >= re.findall(r"day=([\d-]+)", old)[:1]:
            NOTE.write_text(s, encoding="utf-8")


def eve():
    now = dt.datetime.now()
    day = now.date() + dt.timedelta(days=1 if now.hour >= 12 else 0)
    if shut(day):
        return
    CACHE.mkdir(parents=True, exist_ok=True)
    mark = CACHE / "eve.json"
    done = json.loads(mark.read_text()) if mark.exists() else {}
    if done.get("day") != str(day):
        done = {"day": str(day)}
    before = dict(done)

    def save(what, how):
        done[what] = f"{how} {now:%m-%d %H:%M}"
        mark.write_text(json.dumps(done))
    if "cal" not in done:
        try:
            post(cal_text(day))
            save("cal", "sent")
        except Exception as e:
            print("calendar not sent:", type(e).__name__)
    if not done.get("brief", "").startswith("sent"):
        try:
            fetch()
            briefs(day)
        except Exception as e:
            print("brief not ready:", type(e).__name__)
            if "brief" not in done:
                post(f"{md(day)} 타점 브리핑이 아직 준비되지 않았습니다. 준비되면 바로 보냅니다.")
                save("brief", "notice")
        else:
            send_all()
            save("brief", "sent")
    if done != before:
        upload("sent.json", json.dumps(done, ensure_ascii=False), f"sent {day}")


def day_all(label=None):
    """전 종목 하루치(KRX) → brief/day/날짜.csv. 이미 올렸으면 건너뜀. label 을 주면 그 날짜 이름으로 저장"""
    today = dt.date.today()
    label = label or str(today)
    if label == str(today) and shut(today):
        return None
    if memo() and git("cat-file", "-e", f"origin/main:brief/day/{label}.csv").returncode == 0:
        print("already saved:", label)
        return None
    sys.path.insert(0, str(ML))
    import collect
    src = collect.KiwoomSource("close")
    num = lambda v: int(abs(collect._num(v or 0)))
    info, rows = {}, []
    for mk in ("0", "10"):
        for r in src._rows(src._call("/api/dostk/stkinfo", "ka10099", {"mrkt_tp": mk}, pages=30), "list"):
            info[r.get("code")] = r
    for mk, inds in (("0", "001"), ("1", "101")):
        body = {"mrkt_tp": mk, "inds_cd": inds, "stex_tp": "1"}
        for r in src._rows(src._call("/api/dostk/sect", "ka20002", body, pages=60), "inds_stkpc"):
            c = r["stk_cd"].split("_")[0]
            i = info.get(c, {})
            chg = num(r.get("pred_pre")) * (-1 if r.get("pred_pre_sig") in ("4", "5") else 1)
            rows.append([c, r.get("stk_nm") or i.get("name", ""), "코스피" if mk == "0" else "코스닥"]
                        + [num(r.get(k)) for k in ("open_pric", "high_pric", "low_pric", "cur_prc", "now_trde_qty")]
                        + [chg, num(i.get("listCount")), i.get("orderWarning", ""), i.get("auditInfo", ""), i.get("regDay", "")])
    ss = next((r for r in rows if r[0] == "005930"), None)
    print(f"{label} 전 종목 {len(rows)}개, 삼성전자 시가·고가·저가·종가·거래량 {ss and ss[3:8]}, 상장주식수 {ss and ss[9]}")
    if len(rows) < 2000 or not ss or not all(ss[3:8]) or not ss[4] >= ss[6] >= ss[5]:
        raise RuntimeError(f"전 종목 시세가 이상함 {len(rows)}개 {ss} 항목 {sorted(r)[:12]}"[:300])
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow("code,name,market,open,high,low,close,volume,change,shares,warn,audit,listed".split(","))
    w.writerows(rows)
    return upload(f"day/{label}.csv", buf.getvalue(), f"day {label}")


def hist():
    """처음 한 번(약 15분): 시가총액 400억 이상 종목의 일봉 140일(KRX, 수정주가) → brief/hist.csv.gz"""
    sys.path.insert(0, str(ML))
    import collect
    src = collect.KiwoomSource("close")
    num = lambda v: int(abs(collect._num(v or 0)))
    rows = list(csv.DictReader(open(sorted((MEMO / "brief" / "day").glob("*.csv"))[-1], encoding="utf-8")))
    codes = [r["code"] for r in rows if int(r["shares"] or 0) * int(r["close"]) >= 400e8 and "스팩" not in r["name"]
             and (r["code"][-1] == "0" or r["code"][-1].isalpha())]
    buf, ok = io.StringIO(), 0
    w = csv.writer(buf, lineterminator="\n")
    w.writerow("date,code,open,high,low,close,volume,amount".split(","))
    for c in codes:
        body = {"stk_cd": c, "base_dt": f"{dt.date.today():%Y%m%d}", "upd_stkpc_tp": "1"}
        try:
            got = src._rows(src._call("/api/dostk/chart", "ka10081", body), "stk_dt_pole_chart_qry")[:140]
        except Exception as e:
            print("hist skip", c, type(e).__name__)
            continue
        got = [[f"{r['dt'][:4]}-{r['dt'][4:6]}-{r['dt'][6:]}", c]
               + [num(r.get(k)) for k in ("open_pric", "high_pric", "low_pric", "cur_prc", "trde_qty", "trde_prica")] for r in got if r.get("dt")]
        w.writerows(x for x in sorted(got) if all(x[2:7]))
        ok += len(got) > 0
    print(f"hist {ok}/{len(codes)}")
    return ok >= .9 * len(codes) > 1000 and upload("hist.csv.gz", gzip.compress(buf.getvalue().encode(), 9, mtime=0), f"hist {ok} stocks")


def day():
    try:
        if day_all() is not False:
            return
        why = "비공개 저장소에 올리지 못함"
    except Exception as e:
        why = f"{type(e).__name__} {e}"[:150]
    print("day failed:", why)
    if dt.datetime.now().minute >= 30:      # 두 번째 시도까지 실패했을 때만 알림
        post("오늘 전 종목 종가를 저장하지 못했습니다. 내일 타점 브리핑이 늦거나 빠질 수 있습니다.\n" + why)


# ── 설치 ──
def install():
    old = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if old.returncode or "market-lab" not in old.stdout:
        sys.exit("STOP: cannot read the current schedule. Nothing changed.")
    keep = [x for x in old.stdout.splitlines() if "# market-lab-tg" not in x]
    go = f"cd {ML} && set -a && . $HOME/.market-lab.env && set +a && ./.venv/bin/python tg.py"
    log = ">> $HOME/market-lab-tg.log 2>&1 # market-lab-tg"
    new = [f"8-58/10 8-19 * * 1-5 {go} {log}", f"0,30 21,22 * * * {go} eve {log}-eve", f"30 7 * * 1-5 {go} eve {log}-eve",
           f"11,41 18 * * 1-5 {go} day {log}-day"]
    (H / "crontab-before-tg.txt").write_text("\n".join(keep) + "\n")
    subprocess.run(["crontab", "-"], input="\n".join(keep + new) + "\n", text=True, check=True)
    print("schedule OK: 21:00 every day before the market opens")


def key():
    KEY.parent.mkdir(mode=0o700, exist_ok=True)
    if not KEY.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "market-lab-server", "-f", str(KEY)], check=True)
    post("[비공개 저장소 연결] 한 번만 하면 됩니다\n"
         "1. 다음 글(ssh-ed25519로 시작)을 길게 눌러 복사\n"
         "2. https://github.com/hun3263/market-lab-memo/settings/keys/new 열기\n"
         "3. Title 칸에 market-lab-server, Key 칸에 붙여 넣기\n"
         "4. Allow write access 체크\n"
         "5. Add key 누르기\n"
         "끝나면 30초 안에 연결 완료 글이 옵니다. 이 글자는 공개해도 되는 쪽(공개 열쇠)입니다.")
    post(KEY.with_suffix(".pub").read_text().strip())


def link():
    for _ in range(240):                    # 30초마다 두 시간
        if memo():
            last = dt.date.today()
            while shut(last) or (last == dt.date.today() and dt.datetime.now().hour < 18):
                last -= DAY1
            try:
                ok = day_all(str(last))
                more = f"{md(last)} 전 종목 종가도 저장했습니다." if ok is not False else "종가 파일은 올리지 못했습니다."
            except Exception as e:
                more = f"종가 저장은 실패: {type(e).__name__} {e}"[:350]
            post("비공개 저장소 연결 완료. " + more)
            if git("log", "-1", "--format=%an", "--", "brief/hist.csv.gz").stdout.strip() != "market-lab-server":
                print("hist:", hist())           # 임시 자료 대신 키움 일봉으로 한 번 바꿈
            return
        time.sleep(30)
    post("비공개 저장소가 아직 연결되지 않았습니다. GitHub에 열쇠를 등록하면 다음 21:00 발송 때 저절로 연결됩니다.")


def setup():
    while True:
        token = getpass.getpass("token: ").strip()
        try:
            print("bot: @" + api(token, "getMe")["username"], "- press START in this chat")
            break
        except Exception as e:
            print("not accepted, paste again:", type(e).__name__)
    chat = None
    for _ in range(60):
        chats = [(u.get("message") or {}).get("chat") or {} for u in api(token, "getUpdates")]
        chat = next((c["id"] for c in reversed(chats) if c.get("type") == "private"), None)
        if chat:
            break
        time.sleep(3)
    if not chat:
        sys.exit("STOP: no START yet. Press START, then run again.")
    with os.fdopen(os.open(CONF, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump({"token": token, "chat": chat}, f)
    install()
    post("market-lab test OK")


def run():
    sys.path.insert(0, str(ML))
    import target_alert as t
    t.CACHE, t.notify = CACHE, send
    try:
        base = t.TARGETS.read_text(encoding="utf-8")
        have = {(i["code"], i["price"]) for i in t.parse(base)[0]}
        more = [f"{c} {p} <=" for c, (lv, _) in briefs(dt.date.today()).items() if c > "0"
                for p in lv if (c, float(p)) not in have]
        CACHE.mkdir(parents=True, exist_ok=True)
        t.TARGETS = CACHE / "targets.txt"
        t.TARGETS.write_text("\n".join([base] + more) + "\n", encoding="utf-8")
    except Exception as e:
        print("brief not used:", type(e).__name__)
    try:
        t.main()
    except Exception as e:
        print("fail:", type(e).__name__)


def cal():
    d = dt.date.today() + DAY1
    while shut(d):
        d += DAY1
    post(cal_text(d))


if __name__ == "__main__":
    {"setup": setup, "install": install, "brief": send_all, "eve": eve, "cal": cal, "day": day, "key": key,
     "link": link, "hist": hist}.get("".join(sys.argv[1:]), run)()
