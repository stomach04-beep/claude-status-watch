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
  説明の日本語訳だけ Haiku 5.5（Max 付属の API クレジット）を、まとめて送る回に1回だけ呼ぶ（2026-12-14 ユーザー承認）。
  訳せないときは英語を出さず説明を省く（通知は日本語だけの決まり）。

  2026-12-20 改修：claude.com が「コネクタ」を「プラグイン」に統合し /marketplace/connectors/ が消えたため、
  /marketplace/plugins/<名前> 全体（コネクタ型＋従来のプラグイン・約2,190本）を見張るよう切り替えた。
  新着には個別ページの title で「コネクタ／プラグイン」の札を付け、コネクタ型を先に並べる。

【初回】控えが無いときは今の一覧を控えるだけで知らせない（1,303本を「新着」として送らない）。
【読む先の切り替え】控えの版の印（state.json の source）が SOURCE と違えば、控えだけ今日の全件で入れ直す（新着に数えない・pending は残す）。
【取得失敗】サイトマップが取れない（通信）＝連続 FETCH_FAIL_NOTIFY_AT 日で1回知らせる（1〜2日目は ::warning:: だけ）。
           読めたのに対象が無い・前回の半分未満・新着が1日 NEW_SURGE_MAX 本超（作りが変わった疑い）＝初日に知らせる。
           どちらも控えは変えず、知らせた後も読めない間は毎回ジョブを失敗（赤）にする。戻ったら1回知らせる。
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
# 2026-12-18ごろ claude.com が「コネクタ」を「プラグイン」に統合し、/marketplace/connectors/ がサイトマップから消えた
#   （旧URLは 308 で /marketplace/plugins/<名前>-connector へ転送）。以後はプラグイン全体を見張る
SOURCE = "plugins"          # 控えの版の印。これが変わったら控えを今日の全件で入れ直す（新着とは数えない）
SLUG_RE = r"<loc>\s*https://claude\.com/marketplace/plugins/([^<\s/?#]+)\s*</loc>"
DETAIL_URL = "https://claude.com/marketplace/plugins/{slug}"
LIST_PAGE = "https://claude.com/marketplace/plugins/"
LINE_API_URL = "https://api.line.me/v2/bot/message/push"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "state.json")

FETCH_RETRY = 3             # 1つのページの取得リトライ回数
FETCH_TIMEOUT_SEC = 30      # 1回あたりのタイムアウト
FETCH_FAIL_NOTIFY_AT = 3    # 毎日1回なので、連続3日読めなかったら1回知らせる
MIN_RATIO = 0.5             # 本数が前回の半分未満なら「作りが変わった」とみなして控えを変えない
MIN_COUNT = 100             # 初回でもこれ未満なら読み取りの失敗とみなす
NEW_SURGE_MAX = 150         # 1日の新着がこれを超えたら「作りが変わった」とみなす（ふだんは週に数本〜数十本）
DETAIL_CAP = 60            # 1回で個別ページを読む上限（大量に増えた日に時間切れにならないよう）。超えた分は名前だけ
DIGEST_EVERY_DAYS = 7       # まとめて送る間隔（日）
CARD_MAX_ITEMS = 12         # カードに1行ずつ載せる本数（★を優先。残りは「ほか N本」）
DESC_CHARS = 70             # 説明の長さ（LINE のカードが読みにくくならないよう切る）

# 説明の日本語訳（2026-12-14 追加・ユーザー「説明も日本語にして」→ Max 付属の API クレジットで Haiku 5.5）
#   まとめて送る回だけ、カードに載せる分をまとめて1回で訳す（週1回・1回 約$0.001）。
#   鍵なし・失敗・1日の上限超え・予算「停止」のときは英語を出さず、説明を省いて名前だけで送る（通知は日本語だけの決まり）
TRANSLATE_JOB = "コネクタ新着の訳"   # 使用ログの「ジョブ」（api_budget の選択肢に無いので「その他」＋備考に入る）
TRANSLATE_DAILY_CAP = 3             # 1日に呼ぶ上限（暴走の歯止め。送信失敗の再試行や試運転を含めて数える）
TRANSLATE_TIMEOUT_SEC = 75          # 1回の呼び出し全体の上限
JA_CHARS = re.compile(r"[぀-ヿ一-鿿]")   # ひらがな・カタカナ・漢字
TRANSLATE_PROMPT = (
    "次は Claude（AI アシスタント）に追加できる「コネクタ／プラグイン」の名前と英語の説明です。"
    "説明を、日本の利用者向けに自然な日本語1文（40字以内・です/ます調でなく体言止めか「〜できる」）に訳してください。"
    "製品名・サービス名は英語のままでかまいません。説明が空なら名前から推測せず空文字にしてください。\n"
    "返事は JSON だけ：{\"<id>\": \"<日本語の説明>\", ...}\n"
)

# ★を付ける語（名前＋説明に対して、単語の頭で当てる）。分類名はカードに出す日本語
STAR_RULES = [
    # research 単独は「Research accounts（取引先を調べる）」のような営業の文にも出るので当てない（2026-12-14 ZoomInfo で誤判定）
    ("医薬・研究", r"\b(pubmed|clinical|drug|pharma|fda|biomedical|medical|medicine|health|veterinar|animal|"
                  r"regulatory|literature|research papers?|scientific|scholar|genom|patents?\b|trials?\b)"),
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
        except urllib.error.HTTPError as e:
            log(f"取得失敗（{i}回目）{url}: HTTP {e.code}")
            if e.code == 404:                        # ページが無い＝取り直しても同じ
                return None
        except (urllib.error.URLError, TimeoutError, ValueError, ConnectionError) as e:
            log(f"取得失敗（{i}回目）{url}: {e}")
        time.sleep(3 * i)
    return None


# ─────────────────────────────────────────────
# 1) 読み取り
# ─────────────────────────────────────────────
def _section_counts(xml: str) -> str:
    """/marketplace/ 以下の区分ごとの本数（作りが変わった日に、どこへ移ったかをログで見えるように）"""
    secs = re.findall(r"<loc>\s*https://claude\.com/(marketplace[^/<\s]*(?:/[^/<\s]+)?)/", xml)
    cnt: dict[str, int] = {}
    for s in secs:
        cnt[s] = cnt.get(s, 0) + 1
    return "、".join(f"{k} {v}" for k, v in sorted(cnt.items(), key=lambda kv: -kv[1])[:8]) or "なし"


def read_slugs() -> tuple[list[str] | None, str]:
    """サイトマップからプラグインの名前（URL の末尾）の一覧を取る。
    戻り値は (一覧, 読めなかった理由)。理由は "net"＝取得できない（通信・一時障害）／
    "shape"＝サイトマップは読めたのに対象が少なすぎる（作りが変わった＝待っても直らない）"""
    xml = fetch(SITEMAP_URL)
    if xml is None:
        return None, "net"
    slugs = sorted(set(re.findall(SLUG_RE, xml)))
    if len(slugs) < MIN_COUNT:
        total = len(re.findall(r"<loc>", xml))
        log(f"サイトマップ（全{total}件）に対象が {len(slugs)} 本しかない（作りが変わった疑い）。"
            f"/marketplace の区分: {_section_counts(xml)}")
        # URL がほとんど無い＝中身が壊れて返った（一時障害扱い）。たくさんあるのに対象だけ無い＝作りの変更
        return None, ("shape" if total >= MIN_COUNT else "net")
    return slugs, ""


def _meta(html: str, pat: str) -> str:
    """正規表現の1つ目の組を、タグと記号を外して返す（無ければ空）"""
    m = re.search(pat, html, re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", html_unescape(re.sub(r"<[^>]+>", "", m.group(1)))).strip()


def read_detail(slug: str) -> dict:
    """個別ページから表示名・説明・種別を取る。読めなければ名前（URL の末尾）だけ
    種別 kind: "コネクタ"＝旧コネクタ型（title が「<名前> plugin | Claude by Anthropic」）／"プラグイン"＝それ以外。
    見分けは2026-12-20に10ページで確かめただけなので、並べ順と札にだけ使い、除外には使わない"""
    html = fetch(DETAIL_URL.format(slug=slug))
    name = desc = kind = ""
    if html:
        name = _meta(html, r"<h1[^>]*>(.*?)</h1>") or _meta(html, r"<title>([^<|]+)")
        name = re.sub(r"\s*connector\s*$", "", name, flags=re.I)
        desc = _meta(html, r'<meta[^>]+name="description"[^>]+content="([^"]*)"')
        title = _meta(html, r"<title>([^<]*)</title>")
        kind = "コネクタ" if re.search(r"\bplugin\s*\|", title, re.I) else "プラグイン"
    return {"slug": slug, "name": name or slug, "desc": desc, "kind": kind}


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
# 2.5) 説明の日本語訳（Haiku 5.5・まとめて1回）
# ─────────────────────────────────────────────
def translate_ja(items: list[dict], state: dict, now: datetime) -> dict:
    """{slug: 日本語の説明} を返す。訳せなかったものは入らない（呼べないときは空の dict）"""
    todo = [x for x in items if x.get("desc")]
    if not todo:
        return {}
    api_key = _clean_secret(os.environ.get("ANTHROPIC_API_KEY"))
    if not api_key:
        log("訳: ANTHROPIC_API_KEY が無いので説明を省いて送ります")
        return {}
    # 暴走の歯止め：1日の呼び出し回数を控え（state.json）で数える
    ent = state.setdefault("translate", {})
    today = now.strftime("%Y-%m-%d")
    if ent.get("date") != today:
        ent["date"], ent["calls"] = today, 0
    if int(ent.get("calls", 0)) >= TRANSLATE_DAILY_CAP:
        log(f"訳: 今日はすでに{TRANSLATE_DAILY_CAP}回呼んだので説明を省いて送ります（上限）")
        return {}
    root = os.path.dirname(BASE_DIR)
    if root not in sys.path:
        sys.path.insert(0, root)
    # API クレジットの予算判定（api_budget.py は claud-code の api-budget/api_budget.py の写し・リポジトリ直下）
    budget = decision = None
    try:
        import api_budget
        budget = api_budget
        decision = api_budget.check_budget(TRANSLATE_JOB)
        if decision.mode == "stop":
            log(f"訳: 予算が「停止」なので説明を省いて送ります（{decision.reason}）")
            return {}
    except Exception as e:  # noqa: BLE001  予算判定の不具合で通知を落とさない
        log(f"訳: 予算判定できず続行（{e}）")
    try:
        sys.path.insert(0, os.path.join(root, "release_watch"))
        from release_watch import SUMMARY_MODEL, _ask_claude   # 呼び出し部品は新版の見張りと共用（考える機能オフ・時間切れつき）
    except Exception as e:  # noqa: BLE001
        log(f"訳: 呼び出し部品を読めず説明を省いて送ります（{e}）")
        return {}

    prompt = TRANSLATE_PROMPT + "\n".join(
        json.dumps({"id": x["slug"], "name": x["name"], "desc": x["desc"]}, ensure_ascii=False) for x in todo)
    ent["calls"] = int(ent.get("calls", 0)) + 1     # 失敗しても1回と数える（失敗の連打も歯止めの対象）
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        res = ex.submit(_ask_claude, api_key, prompt).result(timeout=TRANSLATE_TIMEOUT_SEC)
    except FutTimeout:
        log("訳: 時間切れ（説明を省いて送ります）")
        res = None
    finally:
        ex.shutdown(wait=False)
    if not res:
        return {}
    usage = res.get("usage", {})
    if budget is not None:
        try:
            budget.record_usage(TRANSLATE_JOB, SUMMARY_MODEL, 1, int(usage.get("input_tokens", 0)),
                                int(usage.get("output_tokens", 0)), note=f"{len(todo)}本",
                                mode=getattr(decision, "mode", None))
        except Exception as e:  # noqa: BLE001  使用ログの失敗で通知を落とさない
            log(f"訳: 使用ログに書けず（{e}）")
    text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)             # 前後に説明文や ``` が付いても JSON 部分だけ取る
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    out = {}
    for x in todo:
        ja = short(str(data.get(x["slug"]) or ""), DESC_CHARS)
        if ja and JA_CHARS.search(ja):               # 日本語が入っていないもの（英語のまま返った等）は使わない
            out[x["slug"]] = ja
    log(f"訳: {len(out)}/{len(todo)} 本を日本語にした（入力 {usage.get('input_tokens')}・出力 {usage.get('output_tokens')} トークン）")
    return out


# ─────────────────────────────────────────────
# 3) 通知の本文とカード
# ─────────────────────────────────────────────
def short(s: str, n: int = DESC_CHARS) -> str:
    """n 文字に切る"""
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def ordered(items: list[dict]) -> list[dict]:
    """★の付くものを先、その中は分類の順。同じ段ではコネクタ型を先、残りは名前の順"""
    order = {label: i for i, (label, _) in enumerate(STAR_RULES)}
    return sorted(items, key=lambda x: (order.get(star_of(x), 99), x.get("kind") != "コネクタ",
                                        x.get("name", "").lower()))


def digest_text(items: list[dict], since: str, total: int) -> str:
    """第1版（文章）の本文。カードが断られたときもこれが届く"""
    its = ordered(items)
    stars = [x for x in its if star_of(x)]
    lines = [f"■ Claude コネクタ・プラグインの新着 {len(its)}本（{since}〜・全{total}本）"]
    if stars:
        lines.append(f"★ 関係しそうなもの {len(stars)}本")
    for x in its[:CARD_MAX_ITEMS]:
        mark = f"★{star_of(x)}｜" if star_of(x) else ""
        kind = f"（{x['kind']}）" if x.get("kind") else ""
        lines.append(f"・{mark}{x['name']}{kind}")
        if x.get("desc_ja"):                         # 英語の説明は出さない（訳せたものだけ）
            lines.append(f"　{x['desc_ja']}")
    if len(its) > CARD_MAX_ITEMS:
        lines.append(f"ほか {len(its) - CARD_MAX_ITEMS}本")
    lines.append(f"※ 一覧と追加: {LIST_PAGE}")
    lines.append(f"※ {desc_note(its[:CARD_MAX_ITEMS])}")
    return "\n".join(lines)


def desc_note(shown: list[dict]) -> str:
    """説明の出どころの注記（全部訳せた／一部だけ／訳せなかった）"""
    has = sum(1 for x in shown if x.get("desc"))
    ja = sum(1 for x in shown if x.get("desc_ja"))
    if not has or ja == has:
        return "説明は公式ページの英語を自動翻訳"
    if ja == 0:
        return "説明は訳せなかったので省略（一覧のページで）"
    return f"説明は自動翻訳（{has - ja}本は訳せず省略）"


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
    rows = [F.row(x["name"], f"★{star_of(x)}" if star_of(x) else x.get("kind", ""), right_pill=bool(star_of(x)),
                  sub=x.get("desc_ja", "")) for x in its[:CARD_MAX_ITEMS]]
    body = [F.lead(f"新着 {len(its)}本"),
            F.plain(f"{since}〜 ・ 全{total}本 ・ ★関係しそうなもの {len(stars)}本", F.SUB)]
    body += F.heading("新しく載ったコネクタ・プラグイン") + F.rows(rows)
    if len(its) > CARD_MAX_ITEMS:
        body.append(F.note(f"ほか {len(its) - CARD_MAX_ITEMS}本は一覧のページで"))
    body.append(F.note(f"一覧と追加: {LIST_PAGE}（{desc_note(its[:CARD_MAX_ITEMS])}）"))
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


def send_digest(items: list[dict], since: str, total: int, now: datetime, state: dict) -> bool:
    """新着のまとめを1通送る（カードに載せる分の説明を日本語にしてから。カードが作れなければ文章で）"""
    items = [dict(x) for x in items]                  # 訳は控えに残さない（写しに付ける）
    ja = translate_ja(ordered(items)[:CARD_MAX_ITEMS], state, now)
    for x in items:
        if x["slug"] in ja:
            x["desc_ja"] = ja[x["slug"]]
    text = digest_text(items, since, total)
    F = _lf()
    flex = F.safe_card(_card_digest, F, items, since, total, now) if F and hasattr(F, "safe_card") else None
    return send_line(text, flex)


# ─────────────────────────────────────────────
# メイン
# ─────────────────────────────────────────────
def _fail_or_recover(state: dict, ok: bool, now: datetime, why: str = "net") -> int:
    """読めた／読めないの連続回数を数え、知らせる回だけ送る。戻り値は終了コード（知らせる段に入ったら 1）
    why="net"（取得できない）は一時障害のことが多いので3日待つ。
    why="shape"（読めたのに対象が無い・半減）は待っても直らないので初日に知らせて赤にする
    （2026-12-18〜20：作りの変更を3日待ちにしたため、2日間緑のまま止まっていた）"""
    fails = int(state.get("fail_count", 0))
    if ok:
        if state.get("fail_notified"):
            send_line(f"■ Claude コネクタの見張り\n・一覧がまた読めるようになりました（{fails}日ぶり）")
        state["fail_count"] = 0
        state["fail_notified"] = False
        return 0
    fails += 1
    state["fail_count"] = fails
    log(f"一覧が読めない（連続 {fails} 回目・{'作りの変更の疑い' if why == 'shape' else '取得できない'}）。控えは変えない")
    if why == "shape" or fails >= FETCH_FAIL_NOTIFY_AT:
        if not state.get("fail_notified"):
            reason = ("一覧は読めたのに対象のURLがほとんど無い＝ページの作りが変わった疑い（待っても直らない）"
                      if why == "shape" else "ページの作りが変わったか、サイトの障害の疑い")
            if send_line(f"■ Claude コネクタの見張り\n・一覧（{SITEMAP_URL}）が読めません（{fails}日目）\n"
                         f"・{reason}\n・新着の知らせは止まっています。見張りの読み方の手直しが要ります"):
                state["fail_notified"] = True
        return 1     # 知らせた後も、読めない間は毎回赤にする（緑のまま黙って止まらないように）
    print(f"::warning::コネクタ一覧が読めない（連続 {fails} 回目。{FETCH_FAIL_NOTIFY_AT} 回目で LINE と赤）", flush=True)
    return 0


def main() -> int:
    now = datetime.now(JST)
    today = now.strftime("%Y-%m-%d")
    prev = load_state()
    state = json.loads(json.dumps(prev))      # 書き換え用の写し
    force = os.environ.get("FORCE_TEST") == "1"
    preview = int(os.environ.get("PREVIEW") or 0)

    slugs, why = read_slugs()
    old = prev.get("slugs") or []
    # 前回の半分未満に減った＝作りが変わった疑い（全部消えた扱いにして、戻ったときに全部を新着と数えないように）
    if slugs is not None and old and len(slugs) < len(old) * MIN_RATIO:
        log(f"本数が {len(old)} → {len(slugs)} に急減。読み取りの失敗とみなす")
        slugs, why = None, "shape"

    # 新着の割り出し（読めた・控えあり・読む先が同じときだけ）。急増の判定は「読めた／読めない」の判定より前に置く
    #   （後に置くと、急増が続く日に毎回「また読めるようになりました」を送ってから赤になる＝2026-12-20 助言で修正）
    have = {p["slug"] for p in (prev.get("pending") or [])}
    new: list[str] = []
    if slugs is not None and old and prev.get("source") == SOURCE:
        known = set(old)
        new = [s for s in slugs if s not in known and s not in have]
        # 同じ名前のプラグインが後から載ると、既存のコネクタが「<名前>-connector」へ移る（2026-12 に155本）。
        #   移った側は新顔ではないので新着から外し、空いた「<名前>」に載った別物（新しいプラグイン）を新着に回す
        renamed = [s for s in new if s.endswith("-connector") and s[: -len("-connector")] in known]
        if renamed:
            log(f"改名の疑い（<名前>-connector へ移っただけ）: {len(renamed)} 本 {renamed[:10]}。"
                f"空いた名前に載ったものを新着に回す")
            stems = [s[: -len("-connector")] for s in renamed]
            new = [s for s in new if s not in set(renamed)] + [s for s in stems if s in set(slugs) and s not in have]
        # 1日で新着が多すぎる＝URL の付け方が変わった疑い。個別ページの大量取得と訳を走らせず、作りの変更として止めて知らせる
        if len(new) > NEW_SURGE_MAX:
            log(f"新着が1日で {len(new)} 本（上限 {NEW_SURGE_MAX}）。作りの変更とみなし控えは変えない {new[:10]}")
            slugs, why, new = None, "shape", []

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
        ok = send_digest(items, f"{now:%m/%d}（試運転）", len(slugs), now, state)
        if prev and state.get("translate") != prev.get("translate"):
            # 控えは変えないが、訳の呼び出し回数（暴走の歯止め）だけは残す
            kept = json.loads(json.dumps(prev))
            kept["translate"] = state["translate"]
            save_state(kept)
        return 0 if ok else 1

    rc = _fail_or_recover(state, slugs is not None, now, why)
    if slugs is None:
        if state != prev:
            save_state(state)
        return rc

    # 初回：控えるだけで知らせない
    if not old:
        state["slugs"] = slugs
        state["source"] = SOURCE
        state["pending"] = []
        state["last_digest"] = today
        state["baseline"] = today
        save_state(state)
        log(f"初回：{len(slugs)} 本を控えた（知らせない）")
        return 0

    # 読む先が変わった（版の印が違う）：控えだけ今日の全件で入れ直す。新着とは数えない。
    #   貯めてある新着（pending）と前回のまとめの日（last_digest）は残す（初回扱いにすると消えるため）
    if prev.get("source") != SOURCE:
        state["slugs"] = slugs
        state["source"] = SOURCE
        state["rebaseline"] = today
        state["total"] = len(slugs)
        save_state(state)
        log(f"読む先を {SOURCE} に切り替え：控えを {len(old)} → {len(slugs)} 本に入れ直した（新着とは数えない）")
        return rc

    # 新着を貯める（同じものを二重に貯めない・新着は冒頭で割り出し済み）。消えたものは控えから外すだけ
    pending = state.get("pending") or []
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
        if send_digest(pending, since, len(slugs), now, state):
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
