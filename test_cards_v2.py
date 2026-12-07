# 障害の見張りの第2版カードの試験（2026-12-07）。LINE には送らない
# 使い方: python -m pytest -q test_cards_v2.py
from datetime import datetime, timedelta, timezone

import claude_status_watch as W
import line_flex as F

NOW = datetime(2026, 12, 1, 0, 10, tzinfo=timezone.utc)
INC = {"name": "Elevated errors on claude.ai", "impact": "minor", "status": "investigating",
       "started": "2026-11-24T00:10:00+00:00", "components": ["claude.ai"]}


def _texts(flex):
    """カードの字を全部つなぐ"""
    out = []

    def walk(n):
        if isinstance(n, dict):
            if n.get("type") in ("text", "span"):
                out.append(n.get("text", ""))
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for x in n:
                walk(x)
    walk(flex)
    return "".join(out)


def test_発生のカードは形が正しく本文の要素がそろう():
    cards = {}
    msgs, _ = W.build_messages({}, {"incidents": {"abc": INC}, "degraded": [], "is_down": True}, NOW, {}, cards)
    (text, level), = msgs
    flex = cards[text]
    assert level == "act" and F.lint(flex) == [] and F.fits(flex)
    t = _texts(flex)
    for word in ("影響度", "状況", "開始", "詳細", W.incident_url("abc")):
        assert word in t
    assert flex["altText"].startswith("Claude 障害｜")


def test_復旧のカードとかかった時間():
    cards = {}
    prev = {"is_down": True, "since": (NOW - timedelta(hours=167)).isoformat(), "incidents": {"abc": INC}}
    msgs, _ = W.build_messages(prev, {"incidents": {}, "degraded": [], "is_down": False}, NOW, {}, cards)
    (text, level), = msgs
    flex = cards[text]
    assert level == "info" and F.lint(flex) == []
    assert "復旧" in flex["altText"] and "かかった時間" in _texts(flex)


def test_一部機能の不調は第1版のまま():
    cards = {}
    msgs, _ = W.build_messages({}, {"incidents": {}, "degraded": ["claude.ai"], "is_down": False}, NOW, {}, cards)
    assert len(msgs) == 1 and cards == {}


def test_本文はcardsを渡しても変わらない():
    cur = {"incidents": {"abc": INC}, "degraded": [], "is_down": True}
    a, _ = W.build_messages({}, cur, NOW, {})
    b, _ = W.build_messages({}, cur, NOW, {}, {})
    assert a == b


def test_カードが作れないとき_None(monkeypatch):
    monkeypatch.setattr(W, "comps_ja", lambda c: 1 / 0)
    assert W._card(W._card_incident, "発生", INC, "t", None, "abc") is None


# ───── 新版の見張り（release_watch） ─────
def _rw():
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location("release_watch", pathlib.Path(__file__).parent / "release_watch" / "release_watch.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_新版のカード():
    rw = _rw()
    blocks = [["■ モデルの発表・廃止（API の更新情報）", "・⛔ 2026/11/30：モデルの廃止・利用停止のお知らせ（Claude Sonnet 4.5）",
               "※ https://platform.claude.com/docs/en/release-notes/overview"]]
    flex = rw._card(rw._card_release, blocks, NOW)
    assert flex and F.lint(flex) == [] and "Claude 新版｜モデルの発表・廃止" in flex["altText"]
    t = _texts(flex)
    assert "Claude Sonnet 4.5" in t and "⛔" not in t and "platform.claude.com" in t


def test_新版のまとまりが4つ以上なら第1版():
    rw = _rw()
    blocks = [["■ 見出し", "・行"]] * 4
    assert rw._card(rw._card_release, blocks, NOW) is None


# ───── 買い時アラートの見張り（app_heartbeat） ─────
def _hb():
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location("app_heartbeat_watch", pathlib.Path(__file__).parent / "app_heartbeat" / "app_heartbeat_watch.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_停止疑いのカード():
    hb = _hb()
    last = datetime(2026, 10, 23, 13, 5, tzinfo=timezone.utc)
    flex = hb.card_stale(last, 5.4)
    assert flex and F.lint(flex) == [] and "5.4時間" in flex["altText"]
    t = _texts(flex)
    assert "押し目が来ても通知は出ていません" in t and "10/23 22:05" in t


def test_テスト送信と復帰は第1版(monkeypatch):
    hb = _hb()
    sent = []
    monkeypatch.setattr(hb, "_post_json", lambda url, h, body, t: (sent.append(body["messages"][0].get("altText", "")) or (200, "")))
    last = datetime(2026, 10, 23, 13, 5, tzinfo=timezone.utc)
    env = {"LINE_CHANNEL_ACCESS_TOKEN": "t", "LINE_USER_ID": "u"}
    assert hb.send_line(env, hb.msg_stale(last, 5.4), test_mode=True, flex=hb.card_stale(last, 5.4))
    assert len(sent) == 1 and "｜" not in sent[0]     # 第2版（通知一覧が「題｜結論」）でなく第1版の形で送られる
