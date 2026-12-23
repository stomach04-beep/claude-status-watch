"""
PC 無言の朝の LINE 保険（2026-12-14 新設）

模擬売買・少額の実弾（自宅 PC の auto-trading-lab/papertrade）は、PC が起動していないと朝の売りが動かず、
PC 発の LINE（kabu 未ログインの知らせ等）も1通も出ない。2026-12-14 は PC を朝つけておらず、午前中に LINE が来なかった。
スマホのアプリ「オートトレーダー」は PC 無言の朝に端末の通知を繰り返すが、念のため PC にもスマホにも頼らない経路として、
GitHub Actions から LINE（🔧システム見張り）へ1日1回だけ知らせる。

見るもの：PC が数分おきに更新する Gist の papertrade_dashboard.json の generated_at（PC が最後に書いた時刻）と
login_rules（取引日の一覧＝PC が持つ正本の控え）だけ。
⚠ このリポジトリは公開。持ち株・損益・銘柄は Gist に入っているが、ログにも通知にも一切出さない。
   Gist の ID は Secret（PAPERTRADE_DASH_GIST_ID）で渡し、ログに出さない。

時刻は当てにならない：GitHub の schedule は朝でも数時間遅れる・間引かれる（2026-11〜12 の実測で、
平日 06:30〜08:20 に動いた日は20日中7日）。だからこれは「昼までに気づく保険」で、時刻どおりの知らせはスマホの役目。

AI 呼び出しなし・依存パッケージなし（標準ライブラリのみ）。
必要な環境変数: PAPERTRADE_DASH_GIST_ID, LINE_CHANNEL_ACCESS_TOKEN, LINE_USER_ID（任意で GITHUB_TOKEN）
終了コード: 0＝正常（鳴らした／鳴らす必要なし）／1＝見張れない（Gist が読めない・LINE が送れない・設定が無い）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time as _time
import urllib.error
import urllib.request
from datetime import date, datetime, time, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "state.json")
JST = timezone(timedelta(hours=9))

GIST_FILE = "papertrade_dashboard.json"     # PC の dashboard.py の GIST_JSON_FILENAME と同じ名前
HTTP_TIMEOUT_SEC = 60
# Gist の API は一時的に 403/429/5xx を返すことがある（2026-12-16・22・23 に「Gist を読めません: HTTPError」で赤）。
# 公開ランナーからの匿名呼び出しは同じ IP の他人と枠を分け合うため。少し待って取り直す
FETCH_WAITS_SEC = (15, 45)

# 鳴らしてよい時間帯（日本時間）。始まりはスマホの通知の最初の枠（07:30）より後＝スマホが先に鳴る。
# 終わりは引けの判定（15:25）の手前。それより後に知らせても、その日の売買には間に合わない
WINDOW_FROM = time(7, 40)
WINDOW_UNTIL = time(15, 20)
# 「今朝 PC が動いた」とみなす最も早い時刻。PC のボード（PaperTrade_Dashboard）は 06:25 に起動する。
# 夜の米国株・先物の記録でも Gist が更新されることがあるので、日付だけでなく時刻でも切る
ALIVE_FROM = time(6, 0)

TEST_BANNER = "🧪【動作テスト】本物の通知ではありません\n\n"


def _log(msg: str) -> None:
    """Actions のログへ出す。公開ログなので、Gist の ID・中身・持ち株・トークンは渡さないこと"""
    print(f"{datetime.now(JST):%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def _clean(v: str) -> str:
    """BOM・引用符・前後空白を除去（Secret の貼り付け事故の予防）"""
    return (v or "").strip().strip('"').strip("'").lstrip("﻿")


def _get(url: str, token: str = "") -> bytes:
    """GET して本文を返す。失敗は例外のまま上へ（見張れない＝赤にする）"""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "pc-silence-watch"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as r:
        return r.read()


def fetch_board(gist_id: str, token: str = "") -> dict:
    """Gist から papertrade_dashboard.json を読んで dict で返す。
    先に生ファイルの URL を読む。API の「名無しは1時間60回」の枠（同じ IP の他人と共有）を使わないため。
    枠が尽きると 403 が最長1時間続き、取り直しでは直らない（2026-12-23 実測）。
    Actions の自動の鍵（github.token）は Gist を読む権限が無く必ず 403 になるので、ワークフローから渡さない。
    生ファイルが読めなければ API に回る。
    API の応答は1MBを超える中身を切る（truncated）ので、そのときは raw_url から全文を取り直す"""
    owner = _clean(os.environ.get("GITHUB_REPOSITORY_OWNER", ""))   # Actions が自動で入れる（Gist の持ち主と同じ）
    if owner:
        try:
            return json.loads(_get(f"https://gist.githubusercontent.com/{owner}/{gist_id}/raw/{GIST_FILE}").decode("utf-8"))
        except Exception as e:  # noqa: BLE001  URL・ID は出さず、種類と番号だけ
            _log(f"Gist の生ファイルを読めない（{_err_kind(e)}）。API で読む")
    meta = json.loads(_get(f"https://api.github.com/gists/{gist_id}", token).decode("utf-8"))
    f = (meta.get("files") or {}).get(GIST_FILE)
    if not f:
        raise RuntimeError(f"Gist に {GIST_FILE} がありません")
    text = f.get("content") or ""
    if f.get("truncated") or not text:
        text = _get(f["raw_url"], token).decode("utf-8")
    return json.loads(text)


def _err_kind(e: Exception) -> str:
    """ログ用に例外の種類と HTTP の番号だけを返す（URL・Gist の ID・本文は出さない＝公開ログ）"""
    code = getattr(e, "code", None)
    return f"{type(e).__name__} {code}" if code else type(e).__name__


def fetch_board_retry(gist_id: str, token: str = "", waits=FETCH_WAITS_SEC, sleep=_time.sleep) -> dict:
    """fetch_board を、失敗したら waits の秒数だけ待って取り直す。最後まで読めなければ最後の例外を上へ"""
    for i in range(len(waits) + 1):
        try:
            return fetch_board(gist_id, token)
        except Exception as e:  # noqa: BLE001
            if i >= len(waits):
                raise
            _log(f"Gist の読み込みに失敗（{_err_kind(e)}）。{waits[i]} 秒後に取り直す")
            sleep(waits[i])
    raise RuntimeError("unreachable")


def in_window(now: datetime) -> bool:
    """鳴らしてよい時間帯（日本時間）の中か"""
    return WINDOW_FROM <= now.time() < WINDOW_UNTIL


def parse_jst(raw: str) -> datetime | None:
    """'2026-12-14T14:10:37+0900' の形（PC の dashboard.py が書く形）を日本時間の datetime に。読めなければ None"""
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(raw, fmt).astimezone(JST)
        except ValueError:
            pass
    try:
        d = datetime.fromisoformat(raw)
        return (d if d.tzinfo else d.replace(tzinfo=JST)).astimezone(JST)
    except ValueError:
        return None


def is_trading_day(today: date, board: dict) -> tuple[bool, str]:
    """今日は東証の取引日か。正本は PC（login_rules.trading_days・covered_until まで有効）。
    控えが今日まで届いていなければ土日以外を取引日とみなす（スマホの LoginReminder.isTradingDay と同じ考え）。
    戻り値: (取引日か, どちらで決めたか)"""
    rules = board.get("login_rules") or {}
    covered = str(rules.get("covered_until") or "")
    d = today.isoformat()
    if covered and d <= covered:
        return d in set(rules.get("trading_days") or []), "PC の取引日の控え"
    return today.weekday() < 5, "控えが古いので土日以外を取引日とみなした"


def decide(now: datetime, board: dict, state: dict) -> tuple[bool, str]:
    """鳴らすか（純関数）。戻り値: (鳴らすか, ログ用の理由)"""
    today = now.date()
    if not in_window(now):
        return False, f"窓の外（{WINDOW_FROM:%H:%M}〜{WINDOW_UNTIL:%H:%M} だけ見る）"
    trading, how = is_trading_day(today, board)
    if not trading:
        return False, f"休場日（{how}）"
    last = parse_jst(str(board.get("generated_at") or ""))
    if last is not None and last >= datetime.combine(today, ALIVE_FROM, JST):
        return False, f"今朝 PC から届いている（最後 {last:%H:%M}）"
    if state.get("alerted_date") == today.isoformat():
        return False, "今日はもう知らせた"
    return True, f"今朝 PC から届いていない（最後 {last:%m/%d %H:%M}）" if last else "PC の最終時刻が読めない"


def build_message(now: datetime, board: dict) -> str:
    """LINE の本文。持ち株・損益・銘柄は書かない（このリポジトリは公開）"""
    last = parse_jst(str(board.get("generated_at") or ""))
    last_txt = f"{last:%m/%d %H:%M}" if last else "不明"
    lines = [
        "【PC 停止の疑い】今朝、自宅 PC から模擬売買の状態が届いていません",
        f"（PC からの最後の便り：{last_txt}・確認 {now:%H:%M}）",
        "",
        "・PC を起動して、kabuステーションにログインしてください",
    ]
    if now.time() >= time(8, 20):
        lines.append("・08:20 の寄りの売りは出ていません。実弾の持ち株があれば、証券アプリで手で売ってください")
    else:
        lines.append("・08:20 の寄りの売りまでにログインが間に合えば、自動で動きます")
    lines += ["", "※ GitHub の自動実行からの保険の知らせです。数時間遅れて届くことがあります（時刻どおりの知らせはスマホのオートトレーダー）"]
    return "\n".join(lines)


def load_state() -> dict:
    """知らせた日付だけを持つ（1日1回）。読めなければ空＝知らせる側に倒す（重複より無言のほうが痛い）"""
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_state(st: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump({"alerted_date": st.get("alerted_date")}, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def send_line(text: str, dry_run: bool) -> bool:
    """LINE（🔧システム見張り）へ送る。送り方は app_heartbeat の send_line をそのまま使う（同じ部品を2つ持たない）"""
    sys.path.insert(0, os.path.join(os.path.dirname(BASE_DIR), "app_heartbeat"))
    import app_heartbeat_watch as hb
    env = {"LINE_CHANNEL_ACCESS_TOKEN": _clean(os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")),
           "LINE_USER_ID": _clean(os.environ.get("LINE_USER_ID", ""))}
    return hb.send_line(env, text, dry_run=dry_run)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PC 無言の朝の LINE 保険")
    ap.add_argument("--dry-run", action="store_true", help="送らずに本文を表示する。状態も書かない")
    ap.add_argument("--now", help="動作確認用：この日本時間を今とみなす（例 2026-12-14T09:00）。状態は書かない")
    ap.add_argument("--test", action="store_true", help="判定を飛ばして本文をテストの印つきで送る。状態は書かない")
    a = ap.parse_args(argv)
    gist_id = _clean(os.environ.get("PAPERTRADE_DASH_GIST_ID", ""))
    if not gist_id:
        _log("PAPERTRADE_DASH_GIST_ID が未設定です（見張れません）")
        return 1
    now = datetime.now(JST)
    if a.now:
        now = datetime.fromisoformat(a.now).replace(tzinfo=JST)
    # 窓の外で起動した回（schedule の遅れで夕方・夜に動く回が多い）は Gist を読まずに終える。
    # 以前は先に Gist を読んでいたので、どうせ鳴らさない回でも Gist の一時的な失敗で赤になっていた
    if not a.test and not in_window(now):
        _log(f"鳴らさない: 窓の外（{WINDOW_FROM:%H:%M}〜{WINDOW_UNTIL:%H:%M} だけ見る）")
        return 0
    try:
        board = fetch_board_retry(gist_id, _clean(os.environ.get("GITHUB_TOKEN", "")))
    except Exception as e:  # noqa: BLE001  読めない＝見張れない。原文は種類と番号だけ出す（公開ログ）
        _log(f"Gist を読めません: {_err_kind(e)}")
        return 1
    state = load_state()
    if a.test:
        ok = send_line(TEST_BANNER + build_message(now, board), a.dry_run)
        return 0 if ok else 1
    fire, why = decide(now, board, state)
    _log(("鳴らす: " if fire else "鳴らさない: ") + why)
    if not fire:
        return 0
    if not send_line(build_message(now, board), a.dry_run):
        return 1                      # 送れなかった日は印を付けない＝次の回でもう一度送る
    if not a.dry_run and not a.now:
        state["alerted_date"] = now.date().isoformat()
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
