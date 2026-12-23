"""pc_silence_watch の判定の試験（通信しない）。実行: python -X utf8 pc_silence/test_pc_silence.py"""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pc_silence_watch as w  # noqa: E402

J = w.JST
# PC の控え：12-14（月）と 12-15 は取引日、12-13（日）は休み。12-31 まで有効
BOARD_FRI = {"generated_at": "2026-12-11T15:40:00+0900",
             "login_rules": {"trading_days": ["2026-12-14", "2026-12-15"], "covered_until": "2026-12-31"}}


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=J)


def check(name, got, want):
    ok = got == want
    print(("OK  " if ok else "NG  ") + name + ("" if ok else f"  got={got} want={want}"))
    return ok


def main():
    r = []
    # 12-14 の型：PC 無言・取引日・窓の中 → 鳴らす
    r.append(check("無言の取引日 09:00 は鳴らす", w.decide(at("2026-12-14T09:00"), BOARD_FRI, {})[0], True))
    # 窓の前後は鳴らさない
    r.append(check("07:30 は窓の前", w.decide(at("2026-12-14T07:30"), BOARD_FRI, {})[0], False))
    r.append(check("15:20 は窓の後", w.decide(at("2026-12-14T15:20"), BOARD_FRI, {})[0], False))
    # 今朝 PC が書いていれば鳴らさない
    alive = dict(BOARD_FRI, generated_at="2026-12-14T07:05:00+0900")
    r.append(check("今朝の便りがあれば鳴らさない", w.decide(at("2026-12-14T09:00"), alive, {})[0], False))
    # 夜中（06:00 より前）の更新だけなら無言とみなす
    night = dict(BOARD_FRI, generated_at="2026-12-14T05:30:00+0900")
    r.append(check("05:30 の更新だけなら鳴らす", w.decide(at("2026-12-14T09:00"), night, {})[0], True))
    # 1日1回
    r.append(check("今日もう知らせたら鳴らさない", w.decide(at("2026-12-14T10:00"), BOARD_FRI, {"alerted_date": "2026-12-14"})[0], False))
    r.append(check("前の日の印は効かない", w.decide(at("2026-12-15T10:00"), BOARD_FRI, {"alerted_date": "2026-12-14"})[0], True))
    # 休場日（控えに無い平日・土日）
    hol = {"generated_at": "2026-12-11T15:40:00+0900",
           "login_rules": {"trading_days": ["2026-12-15"], "covered_until": "2026-12-31"}}
    r.append(check("控えに無い平日は鳴らさない", w.decide(at("2026-12-14T09:00"), hol, {})[0], False))
    r.append(check("日曜は鳴らさない", w.decide(at("2026-12-13T09:00"), BOARD_FRI, {})[0], False))
    # 控えが古いときは土日以外を取引日とみなす
    old = {"generated_at": "2026-12-11T15:40:00+0900",
           "login_rules": {"trading_days": [], "covered_until": "2026-12-01"}}
    r.append(check("控えが古い平日は鳴らす", w.decide(at("2026-12-14T09:00"), old, {})[0], True))
    # 時刻が読めないときは鳴らす（無言より重複のほうがまし）
    r.append(check("時刻なしは鳴らす", w.decide(at("2026-12-14T09:00"), dict(BOARD_FRI, generated_at=""), {})[0], True))
    # 本文：08:20 を境に手売りの案内に切り替わる・持ち株の語が入らない
    m1 = w.build_message(at("2026-12-14T07:50"), BOARD_FRI)
    m2 = w.build_message(at("2026-12-14T09:00"), BOARD_FRI)
    r.append(check("08:20 前は手売りの案内なし", "手で売って" in m1, False))
    r.append(check("08:20 後は手売りの案内あり", "手で売って" in m2, True))
    r.append(check("最後の便りの時刻が入る", "12/11 15:40" in m2, True))
    # Gist の一時的な失敗は取り直す（2026-12-16・22・23 の赤の対策）
    orig = w.fetch_board
    calls = []

    def flaky(gid, tok=""):
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("一時的な失敗")
        return BOARD_FRI
    w.fetch_board = flaky
    try:
        got = w.fetch_board_retry("x", waits=(0, 0), sleep=lambda s: None)
        r.append(check("2回失敗しても3回目で読めれば使う", (got is BOARD_FRI, len(calls)), (True, 3)))
        calls.clear()
        w.fetch_board = lambda gid, tok="": (_ for _ in ()).throw(RuntimeError("ずっと失敗"))
        try:
            w.fetch_board_retry("x", waits=(0, 0), sleep=lambda s: None)
            r.append(check("ずっと読めなければ例外", False, True))
        except RuntimeError:
            r.append(check("ずっと読めなければ例外", True, True))
        # 窓の外の回は Gist を読まずに 0 で終える（読もうとしたら例外で 1 になる）
        os.environ["PAPERTRADE_DASH_GIST_ID"] = "dummy"
        r.append(check("窓の外は Gist を読まずに正常終了", w.main(["--now", "2026-12-14T19:00"]), 0))
    finally:
        w.fetch_board = orig
    # 生ファイルを先に読み、だめなら API に回る（2026-12-23 の 403 の対策）
    orig_get, orig_owner = w._get, os.environ.get("GITHUB_REPOSITORY_OWNER")
    os.environ["GITHUB_REPOSITORY_OWNER"] = "owner"
    urls = []

    def fake_get(url, token="", raw_ok=True):
        urls.append(url.split("/")[2])
        if "gist.githubusercontent.com" in url:
            if not raw_ok:
                raise RuntimeError("生ファイルが読めない")
            return json.dumps(BOARD_FRI).encode("utf-8")
        return json.dumps({"files": {w.GIST_FILE: {"content": json.dumps(BOARD_FRI)}}}).encode("utf-8")
    try:
        w._get = fake_get
        r.append(check("生ファイルが読めれば API を使わない", (w.fetch_board("x"), urls), (BOARD_FRI, ["gist.githubusercontent.com"])))
        urls.clear()
        w._get = lambda url, token="": fake_get(url, token, raw_ok=False)
        r.append(check("生ファイルがだめなら API で読む", (w.fetch_board("x"), urls),
                       (BOARD_FRI, ["gist.githubusercontent.com", "api.github.com"])))
    finally:
        w._get = orig_get
        if orig_owner is None:
            os.environ.pop("GITHUB_REPOSITORY_OWNER", None)
        else:
            os.environ["GITHUB_REPOSITORY_OWNER"] = orig_owner
    print(f"{sum(r)}/{len(r)} 合格")
    return 0 if all(r) else 1


if __name__ == "__main__":
    sys.exit(main())
