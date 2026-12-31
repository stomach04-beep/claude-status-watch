# -*- coding: utf-8 -*-
"""
release_watch.py ― Claude の「新しい版」と「モデルの更新」を見張り、出たときだけ LINE（システム見張り）に知らせる。

【何をするスクリプトか】（VBAでいうと「4つのWebページの先頭行を前回の控えと比べ、違ったらMsgBox」）
  見張る先（どれも公開ページ・ログイン不要・AI不使用）
    1. Claude Code 本体の版       … npm の @anthropic-ai/claude-code の latest ＋ CHANGELOG.md の箇条書き
    2. モデルの顔ぶれ             … モデル一覧ページの表「Claude API ID」の行。増えた＝新モデル、消えた＝一覧から外れた
    3. API（Claude Platform）の更新 … リリースノートの一番新しい日付の節（新モデル発表・値下げ・廃止予定もここに出る）
    4. Claude アプリ（デスクトップ・Web・スマホ）の更新 … claude.com/changelog の一番新しい日付
       （2026-12-06 ヘルプセンターのリリースノートから移った。全製品まとめのページなので、
        控えは項目の名前の一覧にし、新しく載った項目のうち利用停止・再開の文型のものだけ知らせる）
    5. 使用上限のリセットの配布（2026-11-11 追加・ユーザー「トークンのリセットが新たに配布されたら LINE で」）
       … 追跡サイト claude-resets.com の JSON。公式の告知は X だけで機械で読めないため、告知を集めている
         非公式サイトを読む（カードには原文の X の URL を必ず添える）。全員の枠をその場で戻すリセットと、
         自分で好きなときに使う「貯めておける」リセットの両方を読む（後者の LINE は reset_tasks.py が受け持つ。2026-12-22）。上限の変更（policy）は対象外
  前回の控え（state.json）と比べ、変わったものだけを1枚のカードにまとめて送る。変化が無ければ黙る。

【知らせる範囲】2026-10-31 絞り込み（ユーザー「細かいアプデは不要。モデルのグレードが上がったとき・使えなくなったときだけ」）
  1. Claude Code 本体 … 大きな版（2.x → 3.x）のときだけ。毎日の 2.1.315 → 2.1.316 は黙って控えだけ進める
  2. モデルの顔ぶれ   … 増減のとき（今までどおり）
  3. API の更新情報   … 新モデルの発表／モデルの廃止予定・廃止／利用停止・再開だけ（値下げ・提供先の追加・fast mode 等は黙る）
  4. アプリの更新情報 … モデルの利用停止・再開だけ（新機能の話は黙る。新モデルの発表は 3 と重なるので出さない）

【初回】控えが無い見張り先は「今の値を控えるだけ」で知らせない（一度に4通の「新版」が飛ばないように）。
【取得失敗】その見張り先は前回の値のまま（失敗を「変化」と数えない）。連続 FETCH_FAIL_NOTIFY_AT 回で1回だけ知らせ、
           戻ったときも1回知らせる。知らせた後も読めない間は毎回ジョブを失敗（赤）にする（2026-12-06〜。緑のまま黙って止まらないように）。
【環境変数】
  LINE_CHANNEL_ACCESS_TOKEN / LINE_USER_ID … 通知先（無ければ本文を出すだけ）
  DRY_RUN=1                                … 送信せず本文を標準出力（手元で試すときは必ずこれ）
  FORCE_TEST=1                             … 状態に関係なく「今の版」の一覧を1通送る（配線確認用。控えは更新しない）
  PREVIEW=1                                … 各見張り先の「1つ前の版→最新」を変化とみなして要約つきで1通作る（要約の試運転。控えは更新しない）
  ANTHROPIC_API_KEY                        … 日本語の要約に使う（無ければ英語の箇条書きのまま送る）
  NOTION_TOKEN                             … API クレジットの予算判定と使用ログ（api_budget.py。無くても要約は動く）

【日本語の要約】2026-10-21 追加（ユーザー「内容を要約した上で通知してほしい。無料で」→ Max 付属の API クレジットで Haiku に決定）
  通知が出る回だけ、英語の箇条書きを Haiku 5.5 に渡して ■ のまとまりごとに日本語2〜3行へまとめる（1回の通知につき呼び出し1回）。
  要約は飾り：鍵なし・失敗・時間切れ・日本語が返らない・1日の上限（SUMMARY_DAILY_CAP）超え・予算「停止」のときは、
  今までどおり英語の箇条書きで送る。要約の成否で終了コードも送信も変えない。

【安全境界】読むのは公開ページだけ。書くのは release_watch/state.json だけ（＋使用ログ DB に1行）。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from html import unescape as html_unescape

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# ─────────────────────────────────────────────
# 設定（URL・しきい値はここだけ＝単一の真実の源）
# ─────────────────────────────────────────────
NPM_URL = "https://registry.npmjs.org/@anthropic-ai/claude-code/latest"
CHANGELOG_URL = "https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md"
CHANGELOG_PAGE = "https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md"
MODELS_URL = "https://platform.claude.com/docs/en/models/overview.md"
MODELS_PAGE = "https://platform.claude.com/docs/en/models/overview"
API_NOTES_URL = "https://platform.claude.com/docs/en/release-notes/overview.md"
API_NOTES_PAGE = "https://platform.claude.com/docs/en/release-notes/overview"
# 2026-12-04ごろ、旧URL（platform の claude-apps.md・ヘルプセンターの記事）はどちらも全製品まとめの変更履歴へ転送されるようになった
APP_NOTES_URL = "https://claude.com/changelog"
APP_NOTES_PAGE = "https://claude.com/changelog"
# 使用上限のリセットの配布（2026-11-11 追加）。公式は X（@ClaudeDevs 等）でしか告知せず、X は機械で読めないため、
# 告知を集めて JSON で公開している追跡サイト claude-resets.com を読む（非公式。原文の X の URL を必ず添える）
RESETS_URL = "https://claude-resets.com/data/resets.json"
RESETS_PAGE = "https://claude-resets.com/"
RESET_MAX_AGE_DAYS = 7                         # 告知からこれより古いリセットは知らせない（追跡サイトが過去分を後から載せるため）
LINE_API_URL = "https://api.line.me/v2/bot/message/push"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "state.json")

FETCH_RETRY = 3            # 1つの見張り先の取得リトライ回数
FETCH_TIMEOUT_SEC = 20     # 1回あたりのタイムアウト
FETCH_FAIL_NOTIFY_AT = 6   # 毎時なので連続6回（約6時間）取れなかったら1回だけ知らせる
MAX_BULLETS = 4            # 1つの更新に載せる英語の箇条書きの数
MAX_BULLET_CHARS = 110     # 箇条書き1つの長さ（長いと LINE のカードが読みにくい）
NOTES_LOOKBACK = 30        # API・アプリの更新情報で遡る節（日付）の数。絞り込みが厳しいので、見張りが止まっていた間の発表も拾えるよう広めに

# 日本語の要約（Claude API）
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
SUMMARY_MODEL = "claude-haiku-5-5"
SUMMARY_JOB = "Claude新版の要約"      # 使用ログの「ジョブ」（api_budget の選択肢に無いので「その他」＋備考に入る）
SUMMARY_DAILY_CAP = 5        # 1日に要約を呼ぶ上限（暴走の歯止め。超えた分は要約なしの日本語で送る）
SUMMARY_MAX_TOKENS = 1500    # 返事の長さの上限（要約は短いが、切れて JSON が壊れないよう余裕を持たせる）
SUMMARY_TIMEOUT_SEC = 60     # 1回の呼び出しの絶対上限（応答が返らないまま待ち続けない）
SUMMARY_SRC_BULLETS = 15     # 要約に渡す英語の箇条書きの数（1つの版あたり）
JA_CHARS = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")   # ひらがな・カタカナ・漢字

SOURCE_JA = {
    "cli": "Claude Code 本体",
    "models": "モデルの顔ぶれ",
    "api": "API の更新情報",
    "app": "Claude アプリの更新情報",
    "resets": "使用上限のリセットの配布",
}

JST = timezone(timedelta(hours=9))
UA = "claude-release-watch/1.0 (+https://github.com/stomach04-beep/claude-status-watch)"


def log(msg: str) -> None:
    """時刻つきで標準出力に出す（Actions のログで追えるように）"""
    print(f"[{datetime.now(JST).strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _clean_secret(v: str | None) -> str:
    """Secret の前後の空白・BOM を落とす（貼り付け時に混ざる罠）"""
    return (v or "").strip().lstrip("﻿")


def fetch(url: str) -> str | None:
    """ページを文字列で取る。失敗したらリトライし、それでも駄目なら None"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for i in range(1, FETCH_RETRY + 1):
        try:
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_SEC) as r:
                return r.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            log(f"取得失敗（{i}回目）{url}: {e}")
        time.sleep(3 * i)
    return None


def short(s: str, n: int = MAX_BULLET_CHARS) -> str:
    """リンク記法・強調記号を外して n 文字に切る"""
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)        # [文字](URL) → 文字
    s = re.sub(r"<[^>]+>", "", s).replace("**", "").replace("`", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


# ─────────────────────────────────────────────
# 1) 見張り先を読む（どれも「新しい順の節のリスト」か値を返す。読めなければ None）
#    節 = (見出し, [箇条書き])。見出しは版番号か日付で、前回の控えと比べる鍵になる
# ─────────────────────────────────────────────
def read_cli() -> dict | None:
    """Claude Code 本体：npm の latest を正とし、CHANGELOG.md の節から箇条書きを取る"""
    raw = fetch(NPM_URL)
    try:
        ver = json.loads(raw or "")["version"]
    except (ValueError, KeyError, TypeError):
        return None
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(ver)):
        return None
    sections: list[tuple[str, list[str]]] = []
    md = fetch(CHANGELOG_URL) or ""            # 箇条書きは飾り。取れなくても版の通知は出す
    for m in re.finditer(r"^## (\d+\.\d+\.\d+)\s*$(.*?)(?=^## |\Z)", md, re.M | re.S):
        bullets = [l[2:] for l in m.group(2).splitlines() if l.startswith("- ")]
        sections.append((m.group(1), bullets))
    return {"value": ver, "sections": sections}


def read_models() -> dict | None:
    """モデル一覧ページの表の「Claude API ID」行から、いま並んでいるモデルIDと名前を取る"""
    md = fetch(MODELS_URL)
    if not md:
        return None
    rows = [l for l in md.splitlines() if l.startswith("|")]
    head = next((r for r in rows if r.lstrip("| ").startswith("Feature")), None)
    idrow = next((r for r in rows if r.lstrip("| ").startswith("Claude API ID")), None)
    if not head or not idrow:
        return None                            # 表の形が変わった＝読めない（変化とは数えない）
    names = [c.strip() for c in head.strip("|").split("|")][1:]
    ids = [re.sub(r"[`\s]", "", c) for c in idrow.strip("|").split("|")][1:]
    models = {i: n for i, n in zip(ids, names) if re.fullmatch(r"claude-[a-z0-9.-]+", i)}
    return {"value": sorted(models), "names": models} if models else None


def read_api_notes() -> dict | None:
    """API のリリースノート：「### October 15, 2026」の節ごとに箇条書きを取る"""
    md = fetch(API_NOTES_URL)
    if not md:
        return None
    sections = []
    for m in re.finditer(r"^### ([A-Z][a-z]+ \d{1,2}, \d{4})\s*$(.*?)(?=^### |\Z)", md, re.M | re.S):
        bullets = [l.strip()[2:] for l in m.group(2).splitlines() if l.strip()[:2] in ("* ", "- ")]
        sections.append((m.group(1), bullets))
    return {"value": sections[0][0], "sections": sections} if sections else None


_MONTHS = {m[:3]: m for m in ("January", "February", "March", "April", "May", "June", "July",
                                "August", "September", "October", "November", "December")}


def _full_date(s: str) -> str | None:
    """「Dec 4, 2026」→「December 4, 2026」（旧ページの控えと同じ書き方にそろえ、控えとの突き合わせを崩さない）"""
    m = re.fullmatch(r"\s*([A-Z][a-z]+)\.? (\d{1,2}), (\d{4})\s*", s or "")
    if not m or m.group(1)[:3] not in _MONTHS:
        return None
    return f"{_MONTHS[m.group(1)[:3]]} {int(m.group(2))}, {m.group(3)}"


def read_app_notes() -> dict | None:
    """Claude の変更履歴（claude.com/changelog・HTML）：<article> 1つ＝1項目（日付・見出し・要約）。
    value は項目の名前（URL の slug）の一覧（並べ替え済み）。前回の控えに無い slug＝新しく載った項目。
    （日付を鍵にすると、同じ日付に後から足された項目を拾えないため。1日に何件も載るページ）
    タグでは絞らない：画面のタグは先頭3個だけで残りは「+N」の裏に隠れ、アプリの項目を黙って落とすため。
    どの項目を知らせるかは diff_source 側の「利用停止・再開」の文型だけで決める"""
    html = fetch(APP_NOTES_URL)
    if not html:
        return None
    items: dict[str, dict] = {}
    for art in re.findall(r"<article\b[^>]*>(.*?)</article>", html, re.S):
        d = re.search(r'class="[^"]*postDate[^"]*"[^>]*>([^<]+)<', art)
        t = re.search(r'<h2[^>]*>\s*<a href="/changelog/([^"?#]+)"[^>]*>(.*?)</a>', art, re.S)
        date = _full_date(d.group(1)) if d else None
        if not date or not t:
            continue                           # 形が違う項目は飛ばす（全部飛んだら下で None＝読めない）
        s = re.search(r'class="[^"]*summary[^"]*"[^>]*>(.*?)</div>', art, re.S)
        text = short(t.group(2), 10**6) + (". " + short(s.group(1), 10**6) if s else "")
        items[t.group(1)] = {"date": date, "text": html_unescape(text)}
    return {"value": sorted(items), "items": items} if items else None


def new_app_items(prev_val, cur: dict) -> list[dict]:
    """前回の控えに無い項目を、ページの並び（新しい順）で返す。
    控えが旧い形（日付の文字列＝2026-12-06 以前）のときは、今の一覧を控えるだけ（過去分を一斉に新着にしない）"""
    if not isinstance(prev_val, list):
        return []
    seen = set(prev_val)
    return [it for slug, it in cur["items"].items() if slug not in seen]


def read_resets() -> dict | None:
    """使用上限のリセットの配布：追跡サイトの JSON から Claude の「リセット」の告知だけを取る。
    kind=reset（全員の枠をその場で戻す）と resetType=banked（自分で好きなときに使う貯めておけるリセット）が対象。
    kind=policy（上限そのものを上げ下げしただけ・枠は戻らない）は対象外。
    value は告知 ID の一覧（並べ替え済み）。前回の控えに無い ID＝新しく配られたリセット"""
    raw = fetch(RESETS_URL)
    try:
        events = json.loads(raw or "")["providers"]["claude"]["events"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(events, list):
        return None
    items = {}
    for e in events:
        if not isinstance(e, dict) or e.get("kind") != "reset" or not e.get("id"):
            continue
        items[str(e["id"])] = e
    if not items:
        return None                            # 1件も無い＝形が変わった（変化とは数えない）
    return {"value": sorted(items), "items": items}


READERS = {"cli": read_cli, "models": read_models, "api": read_api_notes, "app": read_app_notes,
           "resets": read_resets}


# 2026-10-31 絞り込み（ユーザー「細かいアプデは不要。モデルのグレードが上がったときと、使えなくなったときだけ」）
#   知らせるのは「モデルそのもの」の出来事だけ：新モデルの発表／廃止予定・廃止／利用停止／利用再開。
#   値下げ・提供先（Bedrock 等）の追加・fast mode などの機能単位の廃止・試験提供の対応モデル追加は黙る。
_FAMILY = r"Claude (?:Fable|Opus|Sonnet|Haiku|Mythos)"
MODEL_EVENT_PATTERNS = {
    # 新モデル：API「We’ve launched Claude Opus 5.5 (claude-opus-5-5)」／アプリ「Claude Opus 5.5 launch」
    "new": re.compile(rf"launched {_FAMILY} [\d.]+|^{_FAMILY}[\w .]*\blaunch\s*$", re.I),
    # 使えなくなる：「deprecation of the Claude Sonnet 4.5 model」「retired the Claude Opus 4.1 model」
    #               「Access to Claude Fable 5 ... suspended」
    "stop": re.compile(rf"(?:deprecat\w*|retire\w*|discontinu\w*)(?: of)? the {_FAMILY} [\d.]+[^.]{{0,40}}? model"
                       rf"|access to {_FAMILY}[^.]{{0,60}}?\bsuspended|suspend\w* access to {_FAMILY}"
                       # 2026-12 の変更履歴の見出しの書き方：「Claude Sonnet 4.5 is now retired」
                       #   「Claude Sonnet 4.6 leaves the model selector December 8」
                       rf"|{_FAMILY} [\d.]+ (?:is (?:now )?(?:retired|deprecated|suspended|unavailable)"
                       rf"|leaves the model (?:selector|picker))", re.I),
    # また使える：「We’ve restored access to Claude Fable 5」「Access to Claude Fable 5 ... restored」
    "back": re.compile(rf"restor\w* access to {_FAMILY}|access to {_FAMILY}[^.]{{0,60}}?\brestored", re.I),
}
EVENT_MARK = {"new": "🆕", "stop": "⛔", "back": "✅"}


def model_event(bullet: str) -> str | None:
    """箇条書き1つがモデルそのものの出来事なら種類（new/stop/back）を返す。それ以外は None"""
    text = short(bullet, 10**6)              # 「**Claude Opus 5.5**」の太字記号・リンク記法を外してから見る
    for kind in ("stop", "back", "new"):     # 「後継に移行して」と書かれた廃止の文を「新」と読まないよう廃止を先に見る
        if MODEL_EVENT_PATTERNS[kind].search(text):
            return kind
    return None


def is_model_news(bullet: str) -> bool:
    return model_event(bullet) is not None


def major(ver) -> str:
    """版番号の先頭（2.1.316 → "2"）。読めなければ空文字"""
    return str(ver or "").split(".")[0]


# ─────────────────────────────────────────────
# 2) 前回の控えと比べる（新しい節を前回の鍵の手前まで集める）
# ─────────────────────────────────────────────
def _jst(iso: str | None, fmt: str = "%m/%d %H:%M") -> str:
    """「2026-11-10T21:59:58Z」→ 日本時間の「11/11 06:59」。読めなければ空文字"""
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(JST).strftime(fmt)
    except (ValueError, TypeError):
        return ""


def reset_time(e: dict) -> datetime | None:
    """リセットの告知日時。date が読めなければ X の投稿 ID から復元する。どちらも駄目なら None"""
    try:
        d = datetime.fromisoformat(str(e.get("date")).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        pass
    i = str(e.get("id") or "")
    if re.fullmatch(r"[0-9]{18,20}", i):
        return datetime.fromtimestamp(((int(i) >> 22) + 1288834974657) / 1000, timezone.utc)
    return None


def is_old_reset(e: dict, now: datetime | None = None) -> bool:
    """告知から RESET_MAX_AGE_DAYS 日を超えたか。日時が分からないものは False（黙らせず知らせる側に倒す）"""
    t = reset_time(e)
    return t is not None and (now or datetime.now(timezone.utc)) - t > timedelta(days=RESET_MAX_AGE_DAYS)


def new_resets(prev_val, cur: dict, now: datetime | None = None) -> list[dict]:
    """前回の控えに無い「全員の枠をその場で戻す」リセットの告知を古い順に返す。
    自分で使うリセット（banked）は reset_tasks.py が起票と LINE をまとめて受け持つ（2026-12-22。両方で出すと2通になる）"""
    seen = set(prev_val or [])
    fresh = [e for i, e in cur["items"].items() if i not in seen and e.get("resetType") != "banked"
             and not is_old_reset(e, now)]
    return sorted(fresh, key=lambda e: str(e.get("date", "")))


def reset_lines(e: dict) -> list[str]:
    """リセットの告知1件をカードの行にする（英語の説明は要約が日本語に置き換える）"""
    out = [f"・🔄 全員の枠をその場でリセット　告知 {_jst(e.get('date'), '%Y/%m/%d %H:%M')}"]
    if e.get("scope"):
        out.append(f"・対象：{scope_ja(e['scope'])}")
    if e.get("note"):
        out.append(f"・{short(e['note'], 160)}")
    if e.get("url"):
        out.append(f"※ 原文 {e['url']}")
    return out


def newer_sections(sections: list, prev_key: str, limit: int = 3) -> list:
    """新しい順の節から、前回の鍵より新しいものを最大 limit 個返す。前回の鍵が見当たらなければ先頭1個だけ"""
    keys = [k for k, _ in sections]
    if prev_key in keys:
        return sections[: keys.index(prev_key)][:limit]
    return sections[:1]


def diff_source(key: str, prev_val, cur: dict) -> list[str]:
    """1つの見張り先について、通知に載せる行（■見出し＋・箇条書き）を返す。変化なしなら空"""
    val = cur["value"]
    if val == prev_val:
        return []
    out: list[str] = []
    if key == "cli":
        if major(val) == major(prev_val):
            return []                          # 2.1.315→2.1.316 のような毎日の細かい版は黙って控えだけ進める
        out.append(f"■ Claude Code 本体の大きな版 {prev_val} → {val}")
        secs = newer_sections(cur["sections"], prev_val) or [(val, [])]
        for ver, bullets in secs:
            if len(secs) > 1:
                out.append(f"v{ver}")          # 版が2つ以上たまったときだけ版ごとの見出しを付ける
            out += [f"・{short(b)}" for b in bullets[:MAX_BULLETS]]
            if len(bullets) > MAX_BULLETS:
                out.append(f"・ほか{len(bullets) - MAX_BULLETS}件")
        out.append(f"※ 全文 {CHANGELOG_PAGE}")
    elif key == "models":
        names = cur.get("names", {})
        added = [m for m in val if m not in (prev_val or [])]
        removed = [m for m in (prev_val or []) if m not in val]
        out.append("■ モデルの顔ぶれが変わりました")
        out += [f"・🆕 {names.get(m, m)}（{m}）" for m in added]
        # 一覧から外れた＝最新の顔ぶれから外れただけ（後継が出た印。使えなくなる日は API 側の廃止の知らせで出る）
        out += [f"・一覧から外れた：{m}" for m in removed]
        out.append(f"※ {MODELS_PAGE}")
    elif key == "api":
        hits = [(d, [b for b in bs if is_model_news(b)]) for d, bs in newer_sections(cur["sections"], prev_val, limit=NOTES_LOOKBACK)]
        hits = [(d, bs) for d, bs in hits if bs]
        if not hits:
            return []                          # モデルの話が無い更新は黙って控えだけ進める
        out.append("■ モデルの発表・廃止（API の更新情報）")
        for d, bs in hits:
            out += [f"・{EVENT_MARK[model_event(b)]} {d}：{short(b)}" for b in bs[:MAX_BULLETS]]
        out.append(f"※ {API_NOTES_PAGE}")
    elif key == "app":
        # アプリ側は「利用停止・再開」だけ（新モデルの発表は API 側と同じ日に出るので重ねない。新機能の話は黙る）
        hits = [it for it in new_app_items(prev_val, cur) if model_event(it["text"]) in ("stop", "back")]
        if not hits:
            return []
        out.append("■ モデルの利用停止・再開（Claude の変更履歴）")
        out += [f"・{EVENT_MARK[model_event(it['text'])]} {it['date']}：{it['text']}" for it in hits[:MAX_BULLETS]]
        out.append(f"※ {APP_NOTES_PAGE}")
    elif key == "resets":
        fresh = new_resets(prev_val, cur)
        if not fresh:
            return []                          # 古い告知が消えただけ等は黙って控えだけ進める
        out.append("■ 使用上限のリセットが配られました")
        for e in fresh[:MAX_BULLETS]:
            out += reset_lines(e)
        if len(fresh) > MAX_BULLETS:
            out.append(f"・ほか{len(fresh) - MAX_BULLETS}件")
        out.append(f"※ 一覧 {RESETS_PAGE}（非公式の追跡サイト）")
    return out


def source_material(key: str, prev_val, cur: dict) -> str:
    """要約に渡す英語の原文（カード用に4件・110文字で切る前の箇条書き）。diff_source と同じ節の選び方をする"""
    if key == "models":
        return ""                              # 顔ぶれの増減はカードの行そのもので足りる
    if key == "resets":                        # 告知の英語の説明だけを渡す（種類・対象・期限はカードの行で出す）
        return "\n".join(f"- {short(e.get('note', ''), 400)}"
                         for e in new_resets(prev_val, cur)[:MAX_BULLETS] if e.get("note"))
    if key == "app":                           # カードと同じく利用停止・再開の項目だけ
        return "\n".join(f"[{it['date']}]\n- {short(it['text'], 400)}" for it in new_app_items(prev_val, cur)
                         if model_event(it["text"]) in ("stop", "back"))
    if key == "cli":
        secs = newer_sections(cur["sections"], prev_val)
    else:                                      # api：カードと同じくモデルの話だけ
        secs = [(d, [b for b in bs if is_model_news(b)])
                for d, bs in newer_sections(cur["sections"], prev_val, limit=NOTES_LOOKBACK)]
    parts = []
    for head, bullets in secs:
        if bullets:
            parts.append(f"[{head}]\n" + "\n".join(f"- {short(b, 400)}" for b in bullets[:SUMMARY_SRC_BULLETS]))
    return "\n".join(parts)


# ─────────────────────────────────────────────
# 2.5) 日本語の要約（飾り。失敗したら None を返し、呼び出し側は ja_only_block で日本語だけに組み直す）
# ─────────────────────────────────────────────
SUMMARY_PROMPT = """あなたは Claude（Anthropic の AI）の更新情報を、日本の一般ユーザー（獣医師・プログラミング初心者）向けに短く紹介する係です。
下の <block> ごとに、何が変わったかを日本語で2〜3行にまとめてください。

決まり：
- 1行は40字以内。専門用語は平易な言い換えにし、コマンド名・機能名・モデル名は原文のまま残してよい
- 利用者に関係の大きいもの（新モデル・新機能・料金・廃止・よく使う機能の不具合修正）を優先し、細かい修正は「ほか細かな修正」とまとめる
- 原文に無いことは書かない。推測で補わない
- 見出し（版番号・日付）は別に表示されるので、要約の行で繰り返さない。1行目から中身を書く
- research preview / beta は「試験提供」と訳す（研究者向けではない）
- 返事は JSON だけ。形は {"ブロック番号": ["1行目", "2行目"], ...}（行頭に「・」は付けない）

"""


def _ask_claude(api_key: str, prompt: str) -> dict | None:
    """Claude API を1回呼ぶ。戻り値は API の JSON（失敗なら None）"""
    body = json.dumps({
        "model": SUMMARY_MODEL,
        "max_tokens": SUMMARY_MAX_TOKENS,
        # Haiku 5.5 は既定で「考える」が自動でオンになり、出力の上限を考える側で使い切って本文が空になる
        # （2026-10-22 実測：出力800トークン・本文0文字）。要約は考える必要がないのでオフにする（effort 既定 medium では可）
        "thinking": {"type": "disabled"},
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(ANTHROPIC_URL, data=body, method="POST", headers={
        "x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=SUMMARY_TIMEOUT_SEC) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        log(f"要約: API が HTTP {e.code} {e.read()[:200]!r}")
    except Exception as e:  # noqa: BLE001
        log(f"要約: API 呼び出し失敗 {e}")
    return None


def summarize_ja(blocks: list[list[str]], materials: list[str], state: dict, now: datetime) -> list | None:
    """■ のまとまりごとに日本語の要約行を返す（[行のリスト or None, ...]）。全体が使えなければ None"""
    api_key = _clean_secret(os.environ.get("ANTHROPIC_API_KEY"))
    if not api_key:
        log("要約: ANTHROPIC_API_KEY が無いので要約なし（日本語だけの組み直し）で送ります")
        return None
    # 暴走の歯止め：1日の呼び出し回数を控え（state.json）で数える
    ent = state.setdefault("summary", {})
    today = now.strftime("%Y-%m-%d")
    if ent.get("date") != today:
        ent["date"], ent["calls"] = today, 0
    if int(ent.get("calls", 0)) >= SUMMARY_DAILY_CAP:
        log(f"要約: 今日はすでに{SUMMARY_DAILY_CAP}回呼んだので要約なし（日本語だけの組み直し）で送ります（上限）")
        return None
    # API クレジットの予算判定（api_budget.py は claud-code の api-budget/api_budget.py の写し・リポジトリ直下）
    budget = None
    try:
        root = os.path.dirname(BASE_DIR)
        if root not in sys.path:
            sys.path.insert(0, root)
        import api_budget
        budget = api_budget
        decision = api_budget.check_budget(SUMMARY_JOB)
        if decision.mode == "stop":
            log(f"要約: 予算が「停止」なので要約なし（日本語だけの組み直し）で送ります（{decision.reason}）")
            return None
    except Exception as e:  # noqa: BLE001  予算判定の不具合で通知を落とさない
        log(f"要約: 予算判定できず続行（{e}）")
        decision = None

    prompt = SUMMARY_PROMPT
    for i, (lines, mat) in enumerate(zip(blocks, materials), 1):
        prompt += f'<block n="{i}">\n' + "\n".join(lines) + ("\n原文:\n" + mat if mat else "") + "\n</block>\n"

    ent["calls"] = int(ent.get("calls", 0)) + 1     # 失敗しても1回と数える（失敗の連打も歯止めの対象）
    # urlopen の timeout は1回の読み取りの上限なので、別スレッドで呼んで全体の上限をかける
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        res = ex.submit(_ask_claude, api_key, prompt).result(timeout=SUMMARY_TIMEOUT_SEC + 15)
    except FutTimeout:
        log("要約: 時間切れ（要約なし（日本語だけの組み直し）で送ります）")
        res = None
    finally:
        ex.shutdown(wait=False)
    if not res:
        return None

    if res.get("stop_reason") not in ("end_turn", "stop_sequence"):
        log(f"要約: 返事が途中で止まった（stop_reason={res.get('stop_reason')}）")
    usage = res.get("usage", {})
    if budget is not None:
        budget.record_usage(SUMMARY_JOB, SUMMARY_MODEL, 1, int(usage.get("input_tokens", 0)),
                            int(usage.get("output_tokens", 0)), note=f"{len(blocks)}件のまとまり",
                            mode=getattr(decision, "mode", None))
    text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)                 # 前後に説明文や ``` が付いても JSON 部分だけ取る
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    out = []
    for i in range(1, len(blocks) + 1):
        rows = data.get(str(i))
        rows = [short(str(r), 80).lstrip("・ ") for r in rows] if isinstance(rows, list) else []
        rows = [r for r in rows if r][:4]
        out.append(rows if rows and all(JA_CHARS.search(r) for r in rows) else None)   # 日本語でなければ使わない
    if not any(out):
        log(f"要約: 使える日本語が返らなかった（要約なし（日本語だけの組み直し）で送ります）返事の先頭: {text[:200]!r}")
        return None
    return out


# ─────────────────────────────────────────────
# 2.6) 要約が無いときの日本語だけの組み直し（2026-11-15 利用者「英語ではなく日本語だけで」）
#   以前は要約に失敗すると英語の箇条書きをそのまま送っていた。いまは英語の文を出さず、
#   分類（新モデル／廃止・停止／再開）・モデル名・日付だけを日本語で出し、詳しくは ※ のページへ回す
# ─────────────────────────────────────────────
EVENT_JA = {"new": "新しいモデルの発表", "stop": "モデルの廃止・利用停止のお知らせ", "back": "モデルの利用再開"}
SCOPE_WORD_JA = {"all": "全員", "affected users": "影響を受けた利用者", "paid plans": "有料プランの全員"}
EVENT_LINE_RE = re.compile(r"^・(?P<mark>\S+) (?P<date>[^：]+)：(?P<text>.*)$")


def date_ja(s: str) -> str:
    """「October 15, 2026」→「2026/10/15」。読めなければ英字を含まないときだけそのまま、含めば空"""
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt).strftime("%Y/%m/%d")
        except ValueError:
            pass
    return "" if re.search(r"[A-Za-z]", s) else s


def scope_ja(s: str) -> str:
    """リセットの対象（"Pro, Max + Team" など）を日本語に。プラン名は固有名なので英字のまま"""
    s = str(s).strip()
    if s.lower() in SCOPE_WORD_JA:
        return SCOPE_WORD_JA[s.lower()]
    plans = [p.strip() for p in re.split(r",|\+|\band\b", s) if p.strip()]
    if plans and all(re.fullmatch(r"(?:Free|Pro|Max|Team|Enterprise|Ultra)(?: \w+)?", p) for p in plans):
        return "・".join(plans) + " プラン"
    return "告知を確認"


def ja_only_block(block: list[str]) -> list[str]:
    """要約が無いまとまりを、英語の文を含まない行だけで組み直す"""
    head, out = block[0], [block[0]]
    if head.startswith("■ 使用上限のリセット"):
        out += [l for l in block[1:] if l.startswith(RESET_KEEP_PREFIXES)]
        out += [l for l in block if l.startswith("※ 一覧")]
        return out
    if head.startswith("■ モデルの顔ぶれ"):
        return block                           # 「🆕 Claude Opus 5.5（claude-opus-5-5）」などモデル名と日本語だけ
    if head.startswith("■ Claude Code 本体"):
        n = sum(1 for l in block[1:] if l.startswith("・") and not l.startswith("・ほか"))
        out.append(f"・変更点の説明は英語のため省略しました（{n}件以上・下のページで確認）" if n
                   else "・変更点は下のページで確認")
        return out + [l for l in block if l.startswith("※")]
    for l in block[1:]:                        # API・アプリの更新情報：「・🆕 October 15, 2026：英語の文」
        m = EVENT_LINE_RE.match(l)
        if not m:
            continue
        kind = next((k for k, v in EVENT_MARK.items() if v == m.group("mark")), None) or model_event(m.group("text"))
        names = list(dict.fromkeys(re.findall(rf"{_FAMILY} [\d.]*\d", short(m.group("text"), 10**6))))
        d = date_ja(m.group("date"))
        out.append(f"・{EVENT_MARK.get(kind, '・')} {d + '：' if d else ''}{EVENT_JA.get(kind, 'モデルの更新')}"
                   + (f"（{'、'.join(names)}）" if names else ""))
    return out + [l for l in block if l.startswith("※")]


def merge_summary(block: list[str], summary: list[str] | None) -> list[str]:
    """1つの ■ のまとまりに要約を差し込む。■見出しと ※URL は残し、英語の箇条書きを日本語の要約に置き換える。
    要約が無いまとまりは英語の文を出さず ja_only_block で組み直す"""
    if not summary:
        return ja_only_block(block)
    if block[0].startswith("■ 使用上限のリセット"):
        # リセットは種類・対象・期限・使い方の行（日本語で作った行）を残し、英語の説明の行だけを要約に置き換える
        keep = [l for l in block[1:] if l.startswith(RESET_KEEP_PREFIXES)]
        return [block[0], *keep, *[f"・{s}" for s in summary], *[l for l in block if l.startswith("※ 一覧")]]
    return [block[0], *[f"・{s}" for s in summary], *[l for l in block if l.startswith("※")]]


# リセットのカードで要約に置き換えずに残す行の頭（reset_lines が作る日本語の行と原文の URL）
RESET_KEEP_PREFIXES = ("・🔄", "・対象：", "※ 原文")


# ─────────────────────────────────────────────
# 3) 控えの読み書き
# ─────────────────────────────────────────────
def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")


# ─────────────────────────────────────────────
# 4) LINE 送信（戻り値を必ず見る＝虚偽ログ防止）
# ─────────────────────────────────────────────
def _lf():
    """共通部品 line_flex（claud-code の line-accounts/line_flex.py の写し・リポジトリ直下）。読めなければ None"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        import line_flex
        return line_flex
    except Exception:  # noqa: BLE001
        return None


def _card(build, *args):
    """第2版のカードを作る（作れない・形が悪いときは None＝第1版で送る）"""
    F = _lf()
    return F.safe_card(build, F, *args) if F and hasattr(F, "safe_card") else None


def _card_release(F, blocks: list[list[str]], now: datetime) -> dict | None:
    """新しい版・モデルの更新のカード（2026-12-07 第2版）。まとまりが4つ以上なら作らない（小見出しは3つまで）"""
    if not blocks or len(blocks) > 3:
        return None
    body: list[dict] = []
    items = 0
    for b in blocks:
        body += F.heading(b[0].lstrip("■ ").strip())
        rows = [F.row(F.strip_emoji(l.lstrip("・ "))) for l in b[1:] if l.startswith("・")]
        items += len(rows)
        body += F.rows(rows)
        body += [F.note(l.lstrip("※ ")) for l in b if l.startswith("※")]
    heads = "・".join(b[0].lstrip("■ ").strip() for b in blocks)
    conclusion = blocks[0][0].lstrip("■ ").strip() if len(blocks) == 1 else f"更新 {len(blocks)}種類"
    return F.card("Claude 新版", "SYSTEM", "info", f"{now:%m/%d %H:%M}", conclusion,
                  [F.lead(f"新しい版・モデルの更新 {items}件"), F.plain(heads, F.SUB)] + body)


def _line_messages(text: str) -> list[dict]:
    """共通のカード（line_flex.py は claud-code の line-accounts/line_flex.py の写し・リポジトリ直下）。
    新版のお知らせは「報告だけ」の色にする（英語の本文に引きずられて要対応の色にならないよう level を渡す）"""
    root = os.path.dirname(BASE_DIR)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        import line_flex
        return line_flex.messages(text, "SYSTEM", level="info")
    except Exception:  # noqa: BLE001  カードの失敗で通知を落とさない
        return [{"type": "text", "text": text[:4800]}]


def send_line(text: str, flex: dict | None = None) -> bool:
    """LINE に push。成功なら True。DRY_RUN・鍵なしなら本文を出して False"""
    token = _clean_secret(os.environ.get("LINE_CHANNEL_ACCESS_TOKEN"))
    user_id = _clean_secret(os.environ.get("LINE_USER_ID"))
    if os.environ.get("DRY_RUN") == "1" or not token or not user_id:
        why = "DRY_RUN" if os.environ.get("DRY_RUN") == "1" else "LINE secrets 未設定"
        log(f"（{why}のため送信せず）本文↓\n{text}")
        return False
    F = _lf()
    if flex and F and hasattr(F, "push_tries"):
        # 第2版のカード → 断られたら（400）第1版 → 文章だけ（2026-12-07）
        ok, why = F.push_tries(token, user_id, F.tries_v2(text[:4800], flex, "SYSTEM", "info"), timeout=20)
        log(f"LINE送信: {why}" if ok else f"LINE送信失敗: {why}")
        return ok
    payload = json.dumps({"to": user_id, "messages": _line_messages(text[:4800])}).encode("utf-8")
    req = urllib.request.Request(
        LINE_API_URL, data=payload, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            log(f"LINE送信: HTTP {r.status}")
            return 200 <= r.status < 300
    except urllib.error.HTTPError as e:
        log(f"LINE送信失敗: HTTP {e.code} {e.read()[:200]!r}")
    except Exception as e:  # noqa: BLE001
        log(f"LINE送信失敗: {e}")
    return False


# ─────────────────────────────────────────────
# メイン
# ─────────────────────────────────────────────
def main() -> int:
    now = datetime.now(JST)
    prev = load_state()
    state = json.loads(json.dumps(prev))       # 書き換え用の写し（変化が無ければ保存しない）
    lines: list[str] = []                      # 通知の本文（■見出しごと）
    notes: list[str] = []                      # 取れない・戻った の知らせ
    any_fail = False

    current = {}
    for key, reader in READERS.items():
        try:
            cur = reader()
        except Exception as e:  # noqa: BLE001  1つの見張り先の不具合で全体を止めない
            log(f"{key} の読み取りで例外: {e}")
            cur = None
        ent = state.setdefault(key, {})
        if cur is None:
            any_fail = True
            ent["fail"] = int(ent.get("fail", 0)) + 1
            log(f"{SOURCE_JA[key]}：取れない（連続{ent['fail']}回）")
            if ent["fail"] == FETCH_FAIL_NOTIFY_AT:
                notes.append(f"・⚠ {SOURCE_JA[key]}が{ent['fail']}回続けて読めません（ページの形が変わった可能性）")
            continue
        if int(ent.get("fail", 0)) >= FETCH_FAIL_NOTIFY_AT:
            notes.append(f"・{SOURCE_JA[key]}がまた読めるようになりました")
        ent["fail"] = 0
        current[key] = cur
        log(f"{SOURCE_JA[key]}：{len(cur['value'])}件" if key in ("resets", "app") else f"{SOURCE_JA[key]}：{cur['value']}")

    if os.environ.get("FORCE_TEST") == "1":
        def _show(k: str, c: dict) -> str:
            if k == "resets":                  # 告知 ID の羅列は読めないので件数と最新の日付だけ
                last = max((str(e.get("date", "")) for e in c["items"].values()), default="")
                return f"{len(c['value'])}件（最新 {_jst(last, '%Y/%m/%d')}）"
            if k == "app":                     # 項目の slug の羅列は読めないので件数と最新の日付だけ
                return f"{len(c['value'])}件（最新 {next(iter(c['items'].values()))['date']}）"
            return ", ".join(c["value"]) if isinstance(c["value"], list) else str(c["value"])
        body = [f"・{SOURCE_JA[k]}：{_show(k, c)}" for k, c in current.items()]
        ok = send_line("\n".join([f"【Claude 新版の見張り】配線テスト {now:%m/%d %H:%M}", "いま控えている版", *body]))
        return 0 if ok or os.environ.get("DRY_RUN") == "1" else 1

    preview = os.environ.get("PREVIEW") == "1"
    blocks: list[list[str]] = []               # ■ のまとまりごとの行
    merged_blocks: list[list[str]] = []        # 要約を差し込んだ後のまとまり（第2版のカード用・2026-12-07）
    materials: list[str] = []                  # まとまりごとの要約用の原文
    for key, cur in current.items():
        ent = state[key]
        prev_val = ent.get("value")
        if preview:                            # 試運転：1つ前の版（節）から変わったことにする
            secs = cur.get("sections") or []
            prev_val = secs[1][0] if len(secs) > 1 else None
            if prev_val is None:
                continue
        elif "value" not in ent:               # 初回は控えるだけ（知らせない）
            log(f"{SOURCE_JA[key]}：初回なので控えるだけ")
            ent["value"] = cur["value"]
            continue
        block = diff_source(key, prev_val, cur)
        if block:
            blocks.append(block)
            materials.append(source_material(key, prev_val, cur))
        ent["value"] = cur["value"]

    if blocks:
        summaries = summarize_ja(blocks, materials, state, now) or [None] * len(blocks)
        for block, summ in zip(blocks, summaries):
            merged = merge_summary(block, summ)
            merged_blocks.append(merged)
            lines += merged

    if preview:
        text = "\n".join([f"🆕【Claude 新版】要約の試運転 {now:%m/%d %H:%M}", "", *lines]) if lines else "（試運転：材料なし）"
        ok = send_line(text)
        return 0 if ok or os.environ.get("DRY_RUN") == "1" else 1

    if lines or notes:
        only_reset = bool(blocks) and all(b[0].startswith("■ 使用上限のリセット") for b in blocks)
        recovered_only = not lines and all("また読めるように" in n for n in notes)   # 戻った知らせだけの回
        level_mark = ("🎁" if only_reset else "🆕") if lines else ("✅" if recovered_only else "⚠")
        title = "Claude 使用上限のリセット" if only_reset else "Claude 新版"
        text = "\n".join([f"{level_mark}【{title}】{now:%m/%d %H:%M}",
                          ("使用上限のリセットが配られました" if only_reset else "新しい版・モデルの更新が出ました")
                          if lines else ("見張り先がまた読めるようになりました" if recovered_only else "見張り先が読めません"),
                          "", *lines, *(([""] + notes) if notes else [])])
        flex = None
        if lines and not notes and not only_reset:
            flex = _card(_card_release, merged_blocks, now)
        if not send_line(text, flex):
            if os.environ.get("DRY_RUN") == "1" or not _clean_secret(os.environ.get("LINE_CHANNEL_ACCESS_TOKEN")):
                return 0                       # 試運転・鍵なし：控えは進めない（本番で改めて知らせる）
            return 3                           # 送れなかった：控えを進めず次の回でもう一度送る
    else:
        log("変化なし（通知なし）")

    if state != prev:
        save_state(state)
        log("控えを更新しました")
    if any_fail and not current:
        return 2                               # 全部取れなかった回は失敗にする（緑にしない）
    # 1つでも FETCH_FAIL_NOTIFY_AT 回以上続けて読めない見張り先があれば、読めるようになるまで毎回失敗にする。
    # LINE の知らせは1回きりなので、緑のままだと見張りが黙って止まっていることに誰も気づけない（2026-12-06 アプリの更新情報で実発生）。
    # 赤になればヘルス監視（GH Claude新版の見張り）が「直近の実行が失敗」として毎日拾う
    stuck = [SOURCE_JA[k] for k in READERS if int(state.get(k, {}).get("fail", 0)) >= FETCH_FAIL_NOTIFY_AT]
    if stuck:
        print(f"::error::読めない状態が続いています：{'・'.join(stuck)}（ページの形が変わった可能性）", flush=True)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
