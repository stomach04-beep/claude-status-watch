# -*- coding: utf-8 -*-
"""
reset_tasks.py ― Claude の「無料リセット（自分で使う・期限つき）」が新しく配られたら、Notion の生活タスクボードに1行入れる。

2026-12-22 新設（ユーザー「無料チケットが入ったら自動でライフタスクに入る仕組みに」）。AI 不使用・標準ライブラリだけ。

【情報源は2本】どちらか片方だけでは取りこぼすため重ねる
  1. 公式ヘルプ support.claude.com の新しい記事 … 配布と同時に載る（12/22 の配布は 1 だけに載っていた）
  2. 非公式の追跡サイト claude-resets.com       … 公式の X だけで告知された配布も載る（11/10 の配布）。ただし遅れることがある
【二重防止】起票の直前に生活タスクボードを検索し、同じ種類・期限日が前後1日以内の行があれば作らない（完了・見送りの行も数える）。
  控え（reset_tasks_state.json）だけに頼らないので、手で入れた行・2本の情報源の重なり・控えの push 失敗でも二重にならない
【LINE】自分で使うリセットの通知はこのファイルだけが出す（release_watch 本体は「全員の枠をその場で戻す」分だけ）。
  手で先に起票してあっても1回は知らせる。知らせた配布は控えの told に残し、2本の情報源で2通にしない
【取りこぼし防止】起票できなかった配布・LINE に送れなかった配布・読めなかった記事は「見た」ことにしない（次の回でもう一度試す）。その回は赤にする
【控えが無い・壊れている】初回扱いにせず赤で止める（黙って「全部見たことにする」と配布を飲み込むため）
【同じ記事を読み直しても鳴らさない】記事の期限には年が書かれないことがある。年を「読んだ日」で補うと、年が明けた瞬間に
  同じ記事が別の配布に見える（2027-01-01 の誤報）。年は記事の更新日で決め、さらに repeated() で独立に二重に止める
【公開リポの注意】ログにタスクの中身・ページの URL・Notion の応答本文を出さない

環境変数：NOTION_TOKEN（必須）／DRY_RUN=1（書かない・送らない・控えも変えない）／TASK_TEST=1（試験の行を1つ作ってすぐゴミ箱へ）
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import release_watch as rw   # 取得・LINE・ログの部品は同じフォルダの release_watch.py を使い回す

# ───── 設定（ここだけ）─────
HELP_LIST_URL = "https://support.claude.com/en/collections/5953830-pro-max-and-ultra-plans"  # 全記事の ID が HTML に入っている
HELP_ARTICLE_URL = "https://support.claude.com/en/articles/"
STATE_FILE = os.path.join(rw.BASE_DIR, "reset_tasks_state.json")
MY_PLAN = "Max"              # 期限がプラン別のときに選ぶプラン
LIFE_DB_ID = "2b9084c99d634cf5ae25ec170b39cbb1"   # 📝 生活タスクボード（morning-reminder と同じ REST 用の ID）
NOTION_API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
MAX_ARTICLES = 15            # 1回に読む新しい記事の数（残りは次の回）
KEEP_RATIO = 0.8             # 前に見た記事のうち、これ未満しか一覧に無ければ「ページの形が変わった」とみなす
READ_FAIL_AT = 6             # 通信の失敗は6回続いたら知らせて赤
SHAPE_FAIL_AT = 2            # 形が変わったのは待っても直らないので2回で知らせて赤
REUSE_DAYS = 60              # 年なしの期限が前と同じ月日でも、更新日からこの日数以内の期限なら「翌年の新しい配布」とみなす
PT = ZoneInfo("America/Los_Angeles")

MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
# 「by December 24 at 11:59pm PT」「expires on March 8, 2027 at 11:59 pm PT」（"before …" は対象者の条件なので含めない）
DEADLINE_RE = re.compile(rf"\b(?:by|until|through|expir\w+(?: on)?)\s+({MONTHS}) (\d{{1,2}})(?:, (\d{{4}}))?"
                         r"(?:,? at (\d{1,2})(?::(\d{2}))? ?(am|pm) PT)?", re.I)
# 「also get one limit reset」「plus one Fable reset」＝配っている文
GRANT_RE = re.compile(r"\b(?:get|gets|receive|receives|giving|give|gives|offering|plus|includes?)\b[^.]{0,60}?"
                      r"\b(?:one|two|three|an?|free|extra|\d+)\b[^.]{0,40}?\bresets?\b", re.I)
FABLE_RE = re.compile(r"\bFable (?:\S+ )?(?:limit )?resets?\b", re.I)


# ───── 読み取り ─────
def article_text(page: str) -> str | None:
    """記事の HTML から本文だけを取り出す。<article> が無ければ None"""
    m = re.search(r"<article\b.*?</article>", page or "", re.S)
    if not m:
        return None
    t = re.sub(r"<(script|style)\b.*?</\1>", " ", m.group(0), flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"\b([ap])\.m\.", r"\1m", t)            # 「p.m.」の点で文が切れないように
    return re.sub(r"\s+", " ", t).strip()


def article_modified(page: str) -> datetime | None:
    """記事の更新日時。HTML に埋め込まれた dateModified（無ければ lastUpdatedDate）を読む。読めなければ None"""
    for name in ("dateModified", "lastUpdatedDate"):
        m = re.search(name + r'\\?"\s*:\s*\\?"([^"\\]+)', page or "")
        try:
            d = datetime.fromisoformat(m.group(1).replace("Z", "+00:00")) if m else None
        except ValueError:
            d = None
        if d:
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return None


def to_deadline(m: re.Match, base: datetime) -> datetime:
    """期限の書き方1つを日時に。年が無ければ base（記事の更新日）に一番近い年、時刻が無ければその日の終わり（太平洋時間）"""
    mon = MONTHS.lower().split("|").index(m.group(1).lower()) + 1
    hour, minute = 23, 59
    if m.group(4):
        hour = int(m.group(4)) % 12 + (12 if m.group(6).lower() == "pm" else 0)
        minute = int(m.group(5) or 0)
    day = int(m.group(2))
    if m.group(3):
        return datetime(int(m.group(3)), mon, day, hour, minute, tzinfo=PT)
    # 前の年・同じ年・次の年のうち一番近いもの（12月に出た「by January 5」も、1月に直された「by December 24」も正しく読める）
    y = base.astimezone(PT).year
    near = []
    for year in (y - 1, y, y + 1):
        try:
            near.append(datetime(year, mon, day, hour, minute, tzinfo=PT))
        except ValueError:                             # 2月29日が無い年
            pass
    return min(near, key=lambda d: abs(d - base))      # 1つも無い（2月30日など）なら ValueError


def grant_from_article(text: str, base: datetime) -> dict | None:
    """記事が無料リセットの配布なら {fable, deadlines, yearless} を返す。リセットの話が無い・説明だけの記事は None。
    base は年の書かれていない期限の年を決める基準（記事の更新日。読めないときだけ今）"""
    dls, yearless = set(), False
    for s in re.split(r"(?<=[.!?]) ", text):
        if re.search(r"\bresets?\b", s, re.I):
            for m in DEADLINE_RE.finditer(s):
                try:
                    dls.add(to_deadline(m, base))
                    yearless = yearless or not m.group(3)
                except ValueError:
                    pass
    if not dls and not GRANT_RE.search(text):
        return None
    return {"fable": bool(FABLE_RE.search(text)), "deadlines": sorted(dls), "yearless": yearless}


def repeated(aid: str, grant: dict, modified: datetime | None, state: dict, now: datetime) -> bool:
    """前に知らせた記事を読み直しただけか（新しい配布ではないか）。年の読み取りが狂っても鳴らさないための独立した止め。
    初めて読む記事には効かせない（見張りが何日か止まった後でも、本物の配布を黙らせない）"""
    if aid not in state["watch"]:
        return False
    # 止め1：記事が最近書き換えられていないなら、中身は前に知らせたときのまま
    if modified and now - modified > timedelta(days=rw.RESET_MAX_AGE_DAYS):
        return True
    # 止め2：年の無い期限が、前に済ませた月日と同じ。更新日の近くの期限（翌年に同じ記事を使い回した配布）だけは通す
    told = {d[5:] for k in state["done"] if k.startswith(f"help:{aid}:") for d in k.split(":", 2)[2].split(",") if d}
    if grant["yearless"] and {d.date().isoformat()[5:] for d in grant["deadlines"]} <= told:
        return not (modified and grant["deadlines"][-1] - modified <= timedelta(days=REUSE_DAYS))
    return False


def grant_from_event(e: dict) -> dict | None:
    """追跡サイトの告知1件。自分で使うリセット（banked）だけが対象"""
    if e.get("kind") != "reset" or e.get("resetType") != "banked":
        return None
    rows = [r for r in e.get("bankedDeadlines") or [] if re.search(rf"\b{MY_PLAN}\b", str(r.get("scope", "")))]
    raw = [r.get("usableUntil") for r in rows] or [e.get("usableUntil")]
    dls = []
    for v in raw:
        try:
            d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            dls.append(d if d.tzinfo else d.replace(tzinfo=timezone.utc))
        except ValueError:
            pass
    return {"fable": e.get("resetCoverage") == "fable", "deadlines": sorted(dls)}


# ───── Notion ─────
def notion(method: str, path: str, body: dict) -> dict:
    """Notion を1回呼ぶ。失敗は例外（応答本文はログに出さない）"""
    req = urllib.request.Request(NOTION_API + path, data=json.dumps(body).encode("utf-8"), method=method, headers={
        "Authorization": "Bearer " + rw._clean_secret(os.environ.get("NOTION_TOKEN")),
        "Notion-Version": NOTION_VERSION, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Notion HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise RuntimeError(f"Notion 通信失敗 {type(e).__name__}") from None


def title_of(page: dict) -> str:
    return "".join(x.get("plain_text", "") for x in page["properties"]["タスク名"]["title"])


def already_filed(fable: bool, due: date, known: bool) -> bool:
    """同じ種類（Fable だけ／全部）のリセットの行が、期限日の前後1日以内にあるか。
    期限が読めない配布は、直近5日に作られた同じ種類の行があれば同じ配布とみなす"""
    cond = [{"property": "タスク名", "title": {"contains": "Claude"}},
            {"property": "タスク名", "title": {"contains": "リセット"}}]
    if known:
        cond += [{"property": "期限日", "date": {"on_or_after": (due - timedelta(days=1)).isoformat()}},
                 {"property": "期限日", "date": {"on_or_before": (due + timedelta(days=1)).isoformat()}}]
    else:
        since = datetime.now(timezone.utc) - timedelta(days=5)
        cond.append({"timestamp": "created_time", "created_time": {"on_or_after": since.isoformat()}})
    res = notion("POST", f"/databases/{LIFE_DB_ID}/query", {"filter": {"and": cond}, "page_size": 100})
    return any(("Fable" in title_of(p)) == fable for p in res["results"])


def task_props(fable: bool, due: date, deadlines: list[datetime], url: str, today: date) -> dict:
    """生活タスクの1行の中身。優先度「高」・期限日は日付だけ（決め方の正本は Notion「生活タスク管理」）"""
    def rt(s: str) -> dict:
        return {"rich_text": [{"type": "text", "text": {"content": s[:1900]}}]}
    what = "Fable の使用分と5時間枠を戻す" if fable else "使用上限を空に戻す"
    if deadlines:
        until = "、".join(d.astimezone(rw.JST).strftime("%Y-%m-%d %H:%M") for d in deadlines)
        note = "プランによって期限が違うので設定画面で確認。" if len(deadlines) > 1 else ""
        summary = f"Claude の無料リセット（{what}）。有効期限 {until}（日本時間）。{note}使わずに過ぎると消える"
    else:
        summary = f"Claude の無料リセット（{what}）が配られた。期限を自動で読み取れなかったので、設定画面で期限を見て期限日を直す"
    return {
        "タスク名": {"title": [{"type": "text", "text": {"content": "Claude Fableリセットを使う" if fable else "Claude無料リセットを使う"}}]},
        "期限日": {"date": {"start": due.isoformat()}},
        "ステータス": {"select": {"name": "未対応"}},
        "優先度": {"select": {"name": "高"}},
        "カテゴリ": {"select": {"name": "支払い・契約"}},
        "繰り返し": {"select": {"name": "なし"}},
        "概要": rt(summary),
        "アクション": rt("Claude の 設定 > 使用状況 を開き、枚数と期限を確かめてリセットのボタンを押す。使ったら完了にする。画面に出ていなければ対象外なので見送りにする"),
        "関連先": rt("Claude 設定 > 使用状況"),
        "メモ": rt(f"{today.isoformat()} 自動で起票（リセットの配布の見張り）。告知 {url}"),
    }


def file_task(grant: dict, url: str, now: datetime) -> str:
    """配布1件を起票する。戻り値：created（作った）／exists（もうある）／expired（期限切れ）"""
    alive = [d for d in grant["deadlines"] if d > now]
    if grant["deadlines"] and not alive:
        return "expired"
    today = now.astimezone(rw.JST).date()
    # 期限日は実際の期限の1日前。期限が読めないときは明日。どちらも今日より前にはしない
    due = max(today, alive[0].astimezone(rw.JST).date() - timedelta(days=1)) if alive else today + timedelta(days=1)
    if already_filed(grant["fable"], due, bool(alive)):
        return "exists"
    if os.environ.get("DRY_RUN") != "1":
        notion("POST", "/pages", {"parent": {"database_id": LIFE_DB_ID},
                                  "properties": task_props(grant["fable"], due, alive, url, today)})
    return "created"


# ───── LINE ─────
def tell(state: dict, item: dict, result: str, now: datetime) -> bool:
    """配布1件を LINE に1回だけ知らせる。知らせ済み（前の回・もう1本の情報源）か送れたら True、送れなければ False。
    同じ配布かどうかは「種類が同じ・期限が前後1日以内」。どちらかの期限が読めないときは、直近5日に知らせた同じ種類なら同じとみなす"""
    fable = item["grant"]["fable"]
    alive = [d for d in item["grant"]["deadlines"] if d > now]
    until = alive[0].astimezone(rw.JST) if alive else None
    sent = state.setdefault("told", [])
    for t in sent:
        if t["fable"] != fable:
            continue
        if until and t["until"]:
            if abs((date.fromisoformat(t["until"]) - until.date()).days) <= 1:
                return True
        elif now - datetime.fromisoformat(t["at"]) <= timedelta(days=5):
            return True
    task = {"created": "生活タスクに入れました", "exists": "生活タスクには登録済みです"}.get(
        result, "生活タスクにはまだ入れられていません（次の回でもう一度入れます）")
    if not rw.send_line("\n".join([
            "🎁【Claude 無料リセット】", "無料リセット（無料チケット）が配られました", "",
            f"・種類：{'Fable の使用分と5時間枠だけ' if fable else '使用上限を空に戻す'}",
            *([f"・対象：{rw.scope_ja(item['scope'])}"] if item.get("scope") else []),
            f"・使える期限：{until:%Y/%m/%d %H:%M}（日本時間）まで" if until else "・使える期限：設定画面で確認",
            "・使い方：Claude の 設定 → 使用状況 のリセットのボタン",
            f"・{task}",
            f"※ {'公式の説明' if item['official'] else '告知'} {item['url']}"])):
        return False
    sent.append({"fable": fable, "until": until.date().isoformat() if until else None, "at": now.isoformat(timespec="seconds")})
    del sent[:-20]                                     # 控えが増え続けないように
    return True


# ───── 本体 ─────
def bump(state: dict, src: str, kind: str, problems: list[str], alerts: list[str]) -> None:
    """読めなかった回数を数え、決めた回数で知らせる（赤は続いている間ずっと・LINE は1回だけ）"""
    f = state.setdefault("fail", {}).setdefault(src, {"read": 0, "shape": 0})
    f[kind] += 1
    limit = SHAPE_FAIL_AT if kind == "shape" else READ_FAIL_AT
    word = "ページの形が変わりました" if kind == "shape" else "読めません"
    rw.log(f"{src}：{word}（連続{f[kind]}回）")
    if f[kind] >= limit:
        problems.append(f"{src}：{word}")
    if f[kind] == limit:
        alerts.append(f"・{src}：{word}（{f[kind]}回続けて）")


def collect(state: dict, now: datetime, problems: list[str], alerts: list[str]) -> list[dict]:
    """2本の情報源から、まだ済んでいない配布を集める。done は起票できた後に控えへ書く印"""
    out: list[dict] = []
    ok = {"read": 0, "shape": 0}

    # 1) 公式ヘルプ
    src, seen = "公式ヘルプの記事一覧", state["articles"]
    page = rw.fetch(HELP_LIST_URL)
    ids = sorted(set(re.findall(r"/en/articles/(\d+)", page or "")), key=int)
    if page is None:
        bump(state, src, "read", problems, alerts)
    elif len(set(ids) & set(seen)) < len(seen) * KEEP_RATIO:
        bump(state, src, "shape", problems, alerts)
    else:
        state.setdefault("fail", {})[src] = dict(ok)
        new = [i for i in ids if i not in seen][-MAX_ARTICLES:]
        # 前に配布が載っていた記事は、期限の書き換え（次の配布の追記）を拾うため毎回読み直す
        unread = 0
        for aid in new + [w for w in state["watch"] if w not in new]:
            body = rw.fetch(HELP_ARTICLE_URL + aid) or ""
            text, modified = article_text(body), article_modified(body)
            if text is None:
                unread += 1                            # 「見た」ことにしない
                continue
            g = grant_from_article(text, modified or now)
            key = f"help:{aid}:" + ",".join(d.date().isoformat() for d in g["deadlines"]) if g else ""
            if g and key not in state["done"] and not repeated(aid, g, modified, state, now):
                out.append({"key": key, "article": aid, "grant": g, "url": HELP_ARTICLE_URL + aid, "official": True})
            elif aid not in seen:
                seen.append(aid)
        rw.log(f"{src}：{len(ids)}本・新しい記事{len(new)}本・読めない記事{unread}本")
        if unread:
            bump(state, "公式ヘルプの記事", "read", problems, alerts)
        else:
            state["fail"]["公式ヘルプの記事"] = dict(ok)

    # 2) 追跡サイト（読めないときの通知と赤は release_watch 本体が受け持つので、ここでは飛ばすだけ）
    cur = rw.read_resets()
    if cur:
        for i, e in cur["items"].items():
            key = f"tracker:{i}"
            if key in state["done"]:
                continue
            g = grant_from_event(e)
            # 期限が読めない古い告知は、後から載った過去分とみなして知らせない（期限が読めるものは file_task が判定する）
            if g and not (not g["deadlines"] and rw.is_old_reset(e, now)):
                out.append({"key": key, "grant": g, "url": str(e.get("url") or rw.RESETS_PAGE), "official": False,
                            "scope": e.get("scope")})
            else:
                state["done"].append(key)
    return out


def main(now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)            # 試験では時計を進めた日時を渡す
    if not rw._clean_secret(os.environ.get("NOTION_TOKEN")):
        print("::error::NOTION_TOKEN が無いので生活タスクに入れられません", flush=True)
        return 1
    if os.environ.get("TASK_TEST") == "1":             # 書き込みの配線テスト：作ってすぐゴミ箱へ
        props = task_props(False, now.astimezone(rw.JST).date(), [], "（配線テスト）", now.astimezone(rw.JST).date())
        props["タスク名"]["title"][0]["text"]["content"] = "【試験】自動起票の配線テスト"
        p = notion("POST", "/pages", {"parent": {"database_id": LIFE_DB_ID}, "properties": props})
        r = notion("PATCH", f"/pages/{p['id']}", {"archived": True})
        rw.log(f"配線テスト：作成できた・ゴミ箱へ移した={r.get('archived')}")
        return 0 if r.get("archived") else 1
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            before = f.read()
        state = json.loads(before)
        for k in ("articles", "watch", "done"):
            if not isinstance(state[k], list) or not state[k]:
                raise ValueError(k)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"::error::reset_tasks_state.json が無いか壊れています（{type(e).__name__}）。初回扱いにせず止めます", flush=True)
        return 1

    problems: list[str] = []
    alerts: list[str] = []
    dry = os.environ.get("DRY_RUN") == "1"
    for item in collect(state, now, problems, alerts):
        try:
            result = file_task(item["grant"], item["url"], now)
        except RuntimeError as e:
            problems.append(f"起票できません（{e}）")
            result = "failed"
        rw.log(f"{item['key']}：{result}")
        # LINE は起票の成否と切り離して送る（Notion が落ちていても、配られたことは知らせる）
        told = result == "expired" or tell(state, item, result, now)
        if not told and not dry:
            problems.append("LINE に送れません")
        if result == "failed" or not told:
            continue                                   # done に入れない＝次の回でもう一度（済んだ方は二重にならない）
        state["done"].append(item["key"])
        if item.get("article"):
            for lst in ("articles", "watch"):
                if item["article"] not in state[lst]:
                    state[lst].append(item["article"])
    state["watch"] = state["watch"][-5:]

    if alerts:
        rw.send_line("\n".join(["⚠【Claude 無料リセットの見張り】", "自動で生活タスクに入れる見張りが読めません", "", *alerts]))
    after = json.dumps(state, ensure_ascii=False, indent=1) + "\n"
    if after != before and not dry:
        with open(STATE_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write(after)
    if problems:
        print("::error::" + "／".join(problems), flush=True)
        return 4
    rw.log("無料リセットの起票：完了")
    return 0


if __name__ == "__main__":
    sys.exit(main())
