# -*- coding: utf-8 -*-
"""
connector_watch.py ― Claude のコネクタ（MCP）一覧に新しく載ったものを貯め、週1回まとめて LINE（システム見張り）に知らせる。

【何をするスクリプトか】（VBAでいうと「名簿シートを前回の控えと突き合わせ、増えた行だけ別シートに貯め、7日ごとに一覧をMsgBox」）
  2026-12-14 新設（ユーザー「MCPの追加などをLINEで知らせてほしい」→ 週1のまとめ・関係しそうなものに★）。
  1. claude.com のサイトマップ（公開・ログイン不要・1本 約0.5MB）から /marketplace/connectors/<名前> の一覧を取る
     （一覧ページは24本ずつ55ページ・計約90MBあるので読まない。サイトマップの本数は一覧ページの総数1,303本と一致を確認済み）
  2. 前回の控え（state.json の slugs）に無いものを「新着」として、個別ページから表示名と説明を取り pending に貯める
  3. 最後に送ってから DIGEST_EVERY_DAYS 日たっていて、新着が1本以上あれば1枚のカードで送る（無ければ黙る）
     医薬・研究・投資・日本・事務に関係しそうな語を含むものは★を付けて先頭に並べる
  AI は使わない（別枠クレジットの消費なし）。

【初回】控えが無いときは今の一覧を控えるだけで知らせない（1,303本を「新着」として送らない）。
【取得失敗】サイトマップが読めない・本数が前回の半分未満に減った（作りが変わった疑い）ときは控えを変えない。
           連続 FETCH_FAIL_NOTIFY_AT 日で1回知らせ、知らせた後も読めない間は毎回ジョブを失敗（赤）にする。戻ったら1回知らせる。
【送信失敗】新着は消さずに貯めたまま、ジョブを失敗にする（次の回にもう一度送る）。
【環境変数】
  LINE_CHANNEL_ACCESS_TOKEN / LINE_USER_ID … 通知先（無ければ本文を出すだけ）
  DRY_RUN=1    … 送信せず本文を標準出力（手元で試すときは必ずこれ）。控えは書き換える
  FORCE_TEST=1 … 配線テスト：いまの総数と貯まっている新着を1通送る（控えは変えない）
  PREVIEW=N    … 試運転：一覧の末尾 N 本を新着とみなしてカードを作って送る（控えは変えない）
【安全境界】読むのは claude.com の公開ページだけ。書くのは connector_watch/state.json だけ。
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

if sys.stdout is not None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

# ─────────────────────────────────────────────
# 設定（URL・しきい値はここだけ＝単一の真実の源）
# ─────────────────────────────────────────────
SITEMAP_URL = "https://claude.com/sitemap.xml"
DETAIL_URL = "https://claude.com/marketplace/connectors/{slug}"
LIST_PAGE = "https://claude.com/connectors"
LINE_API_URL = "https://api.line.me/v2/bot/message/push"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "state.json")

FETCH_RETRY = 3             # 1つのページの取得リトライ回数
FETCH_TIMEOUT_SEC = 30      # 1回あたりのタイムアウト
FETCH_FAIL_NOTIFY_AT = 3    # 毎日1回なので、連続3日読めなかったら1回知らせる
MIN_RATIO = 0.5             # 本数が前回の半分未満なら「作りが変わった」とみなして控えを変えない
MIN_COUNT = 100             # 初回でもこれ未満なら読み取りの失敗とみなす
DETAIL_CAP = 60             # 1回で個別ページを読む上限（大量に増えた日に時間切れにならないよう）。超えた分は名前だけ
DIGEST_EVERY_DAYS = 7       # まとめて送る間隔（日）
CARD_MAX_ITEMS = 12         # カードに1行ずつ載せる本数（★を優先。残りは「ほか N本」）
DESC_CHARS = 70             # 説明の長さ（LINE のカードが読みにくくならないよう切る）

# ★を付ける語（名前＋説明に対して、単語の頭で当てる）。分類名はカードに出す日本語
STAR_RULES = [
    ("医薬・研究", r"\b(pubmed|clinical|drug|pharma|fda|biomedical|medical|medicine|health|veterinar|animal|"
                  r"regulatory|literature|papers?|research|scien|genom|patent|trial)"),
    ("投資・株", r"\b(stocks?|equit|financial market|market data|invest|trading|dividend|sec filings?|edgar|"
                 r"portfolio|brokerage|securities)"),
    ("日本", r"(\bjapan|japanese|日本|東京|\bjp\b)"),
    ("事務", r"\b(excel|spreadsheet|word|powerpoint|office|pdf|line\b|outlook|onedrive)"),
]

JST = timezone(timedelta(hours=9))
UA = "claude-connector-watch/1.0 (+https://github.com/stomach04-beep/claude-status-watch)"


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
        except (urllib.error.URLError, TimeoutError, ValueError, ConnectionError) as e:
            log(f"取得失敗（{i}回目）{url}: {e}")
        time.sleep(3 * i)
    return None


# ─────────────────────────────────────────────
# 1) 読み取り
# ─────────────────────────────────────────────
def read_slugs() -> list[str] | None:
    """サイトマップからコネクタの名前（URL の末尾）の一覧を取る。読めない・少なすぎるときは None"""
    xml = fetch(SITEMAP_URL)
    if xml is None:
        return None
    slugs = sorted(set(re.findall(r"<loc>\s*https://claude\.com/marketplace/connectors/([^<\s/?#]+)\s*</loc>", xml)))
    if len(slugs) < MIN_COUNT:
        log(f"サイトマップのコネクタが {len(slugs)} 本しかない（作りが変わった疑い）")
        return None
    return slugs


def _meta(html: str, pat: str) -> str:
    """正規表現の1つ目の組を、タグと記号を外して返す（無ければ空）"""
    m = re.search(pat, html, re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", html_unescape(re.sub(r"<[^>]+>", "", m.group(1)))).strip()


def read_detail(slug: str) -> dict:
    """個別ページから表示名と説明を取る。読めなければ名前（URL の末尾）だけ"""
    html = fetch(DETAIL_URL.format(slug=slug))
    name = desc = ""
    if html:
        name = _meta(html, r"<h1[^>]*>(.*?)</h1>") or _meta(html, r"<title>([^<|]+)")
        name = re.sub(r"\s*connector\s*$", "", name, flags=re.I)
        desc = _meta(html, r'<meta[^>]+name="description"[^>]+content="([^"]*)"')
    return {"slug": slug, "name": name or slug, "desc": desc}


def star_of(item: dict) -> str:
    """★を付ける分類（日本語）。当たらなければ空"""
    text = f"{item.get('name', '')} {item.get('desc', '')}".lower()
    for label, pat in STAR_RULES:
        if re.search(pat, text):
            return label
    return ""


# ─────────────────────────────────────────────
# 2) 控えの読み書き
# ─────────────────────────────────────────────
def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
        f.write("\n")


# ─────────────────────────────────────────────
# 3) 通知の本文とカード
# ─────────────────────────────────────────────
def short(s: str, n: int = DESC_CHARS) -> str:
    """n 文字に切る"""
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def ordered(items: list[dict]) -> list[dict]:
    """★の付くものを先、その中は分類の順、残りは名前の順"""
    order = {label: i for i, (label, _) in enumerate(STAR_RULES)}
    return sorted(items, key=lambda x: (order.get(star_of(x), 99), x.get("name", "").lower()))


def digest_text(items: list[dict], since: str, total: int) -> str:
    """第1版（文章）の本文。カードが断られたときもこれが届く"""
    its = ordered(items)
    stars = [x for x in its if star_of(x)]
    lines = [f"■ Claude コネクタの新着 {len(its)}本（{since}〜・全{total}本）"]
    if stars:
        lines.append(f"★ 関係しそうなもの {len(stars)}本")
    for x in its[:CARD_MAX_ITEMS]:
        mark = f"★{star_of(x)}｜" if star_of(x) else ""
        lines.append(f"・{mark}{x['name']}")
        if x.get("desc"):
            lines.append(f"　{short(x['desc'])}")
    if len(its) > CARD_MAX_ITEMS:
        lines.append(f"ほか {len(its) - CARD_MAX_ITEMS}本")
    lines.append(f"※ 一覧と追加: {LIST_PAGE}")
    lines.append("※ 説明は公式ページの英語のまま")
    return "\n".join(lines)


def _lf():
    """共通部品 line_flex（claud-code の line-accounts/line_flex.py の写し・リポジトリ直下）。読めなければ None"""
    root = os.path.dirname(BASE_DIR)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        import line_flex
        return line_flex
    except Exception:  # noqa: BLE001
        return None


def _card_digest(F, items: list[dict], since: str, total: int, now: datetime) -> dict:
    """新着のカード（第2版）。★を先に、1本1行（名前の下に説明）"""
    its = ordered(items)
    stars = [x for x in its if star_of(x)]
    rows = [F.row(x["name"], f"★{star_of(x)}" if star_of(x) else "", right_pill=bool(star_of(x)),
                  sub=short(x.get("desc", ""))) for x in its[:CARD_MAX_ITEMS]]
    body = [F.lead(f"新着 {len(its)}本"),
            F.plain(f"{since}〜 ・ 全{total}本 ・ ★関係しそうなもの {len(stars)}本", F.SUB)]
    body += F.heading("新しく載ったコネクタ") + F.rows(rows)
    if len(its) > CARD_MAX_ITEMS:
        body.append(F.note(f"ほか {len(its) - CARD_MAX_ITEMS}本は一覧のページで"))
    body.append(F.note(f"一覧と追加: {LIST_PAGE}（説明は公式ページの英語のまま）"))
    conclusion = f"新着 {len(its)}本" + (f"（★{len(stars)}）" if stars else "")
    return F.card("Claude コネクタ", "SYSTEM", "info", f"{now:%m/%d}", conclusion, body)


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
        # 第2版のカード → 断られたら（400）第1版 → 文章だけ
        ok, why = F.push_tries(token, user_id, F.tries_v2(text[:4800], flex, "SYSTEM", "info"), timeout=20)
        log(f"LINE送信: {why}" if ok else f"LINE送信失敗: {why}")
        return ok
    msgs = F.messages(text[:4800], "SYSTEM", level="info") if F else [{"type": "text", "text": text[:4800]}]
    payload = json.dumps({"to": user_id, "messages": msgs}).encode("utf-8")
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


def send_digest(items: list[dict], since: str, total: int, now: datetime) -> bool:
    """新着のまとめを1通送る（カードが作れなければ文章で）"""
    text = digest_text(items, since, total)
    F = _lf()
    flex = F.safe_card(_card_digest, F, items, since, total, now) if F and hasattr(F, "safe_card") else None
    return send_line(text, flex)


# ─────────────────────────────────────────────
# メイン
# ─────────────────────────────────────────────
def _fail_or_recover(state: dict, ok: bool, now: datetime) -> int:
    """読めた／読めないの連続回数を数え、知らせる回だけ送る。戻り値は終了コード（読めない状態を知らせた後は 1）"""
    fails = int(state.get("fail_count", 0))
    if ok:
        if state.get("fail_notified"):
            send_line(f"■ Claude コネクタの見張り\n・一覧がまた読めるようになりました（{fails}日ぶり）")
        state["fail_count"] = 0
        state["fail_notified"] = False
        return 0
    fails += 1
    state["fail_count"] = fails
    log(f"一覧が読めない（連続 {fails} 回目）。控えは変えない")
    if fails >= FETCH_FAIL_NOTIFY_AT:
        if not state.get("fail_notified"):
            if send_line(f"■ Claude コネクタの見張り\n・{fails}日続けて一覧（{SITEMAP_URL}）が読めません\n"
                         f"・ページの作りが変わった疑い。新着の知らせは止まっています"):
                state["fail_notified"] = True
        return 1     # 知らせた後も、読めない間は毎回赤にする（緑のまま黙って止まらないように）
    return 0


def main() -> int:
    now = datetime.now(JST)
    today = now.strftime("%Y-%m-%d")
    prev = load_state()
    state = json.loads(json.dumps(prev))      # 書き換え用の写し
    force = os.environ.get("FORCE_TEST") == "1"
    preview = int(os.environ.get("PREVIEW") or 0)

    slugs = read_slugs()
    old = prev.get("slugs") or []
    # 前回の半分未満に減った＝作りが変わった疑い（全部消えた扱いにして、戻ったときに全部を新着と数えないように）
    if slugs is not None and old and len(slugs) < len(old) * MIN_RATIO:
        log(f"本数が {len(old)} → {len(slugs)} に急減。読み取りの失敗とみなす")
        slugs = None

    # 配線テスト：いまの総数と貯まっている新着を1通（控えは変えない）
    if force:
        pend = prev.get("pending") or []
        text = (f"■ Claude コネクタの見張り（配線テスト）\n・いまの総数 {len(slugs) if slugs else '読めず'}本\n"
                f"・貯まっている新着 {len(pend)}本（前回のまとめ {prev.get('last_digest') or 'まだ'}）\n"
                f"・次のまとめは前回から{DIGEST_EVERY_DAYS}日後以降の最初の回")
        return 0 if send_line(text) else 1

    # 試運転：一覧の末尾 N 本を「新着」とみなしてカードを作る（控えは変えない）
    if preview:
        if not slugs:
            log("一覧が読めないので試運転できない")
            return 1
        items = [read_detail(s) for s in slugs[-preview:]]
        return 0 if send_digest(items, f"{now:%m/%d}（試運転）", len(slugs), now) else 1

    rc = _fail_or_recover(state, slugs is not None, now)
    if slugs is None:
        if state != prev:
            save_state(state)
        return rc

    # 初回：控えるだけで知らせない
    if not old:
        state["slugs"] = slugs
        state["pending"] = []
        state["last_digest"] = today
        state["baseline"] = today
        save_state(state)
        log(f"初回：{len(slugs)} 本を控えた（知らせない）")
        return 0

    # 新着を貯める（同じものを二重に貯めない）。消えたものは控えから外すだけ
    pending = state.get("pending") or []
    have = {p["slug"] for p in pending}
    new = [s for s in slugs if s not in set(old) and s not in have]
    gone = [s for s in old if s not in set(slugs)]
    for i, s in enumerate(new):
        item = read_detail(s) if i < DETAIL_CAP else {"slug": s, "name": s, "desc": ""}
        item["first_seen"] = today
        pending.append(item)
        log(f"新着: {item['name']}（{s}）{('★' + star_of(item)) if star_of(item) else ''}")
    if gone:
        log(f"一覧から消えた: {len(gone)} 本（知らせない）{gone[:10]}")
    state["slugs"] = slugs
    state["pending"] = pending
    state["total"] = len(slugs)

    # 前回のまとめから DIGEST_EVERY_DAYS 日たっていて、新着があれば送る
    last = prev.get("last_digest") or prev.get("baseline") or today
    days = (datetime.strptime(today, "%Y-%m-%d") - datetime.strptime(last, "%Y-%m-%d")).days
    log(f"総数 {len(slugs)} 本・今回の新着 {len(new)} 本・貯まっている新着 {len(pending)} 本・前回のまとめから {days} 日")
    if pending and days >= DIGEST_EVERY_DAYS:
        since = datetime.strptime(last, "%Y-%m-%d").strftime("%m/%d")
        if send_digest(pending, since, len(slugs), now):
            state["pending"] = []
            state["last_digest"] = today
        elif os.environ.get("DRY_RUN") != "1":
            log("送れなかったので新着は貯めたまま（次の回にもう一度送る）")
            rc = 1
    elif not pending and days >= DIGEST_EVERY_DAYS:
        state["last_digest"] = today        # 新着ゼロの週は黙って区切りだけ進める

    if state != prev:
        save_state(state)
    return rc


if __name__ == "__main__":
    sys.exit(main())
