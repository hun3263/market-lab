#!/usr/bin/env bash
# 텔레그램 일정·타점 알림 설치 (여러 번 실행해도 됩니다). 사용법: bash server/tg-setup.sh
#   ① 예약(cron)을 새 프로그램 tg.py 로 바꿈  ② 일정 글을 지금 한 번 보냄
#   ③ 비공개 저장소가 아직 연결 전이면 공개 열쇠를 텔레그램으로 보내고, GitHub 에 등록될 때까지 뒤에서 기다림
cd "$(dirname "$0")/.." || exit 1
[ -f "$HOME/.market-lab-tg.json" ] || { echo "STOP: no telegram token yet"; exit 1; }
set -a; . "$HOME/.market-lab.env"; set +a
PY=./.venv/bin/python
$PY tg.py install || exit 1
$PY tg.py cal || exit 1
if [ ! -d "$HOME/market-lab-memo/.git" ]; then
  $PY tg.py key || exit 1
  pkill -u "$(id -u)" -f "tg.py link" 2>/dev/null
  nohup $PY tg.py link >>"$HOME/market-lab-tg.log" 2>&1 </dev/null &
fi
echo "SETUP OK: check telegram"
