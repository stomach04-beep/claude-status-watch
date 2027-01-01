# -*- coding: utf-8 -*-
"""reset_tasks.py の試験（通信なし・Notion なし・LINE なし）。実行：python release_watch/test_reset_tasks.py"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import release_watch as rw  # noqa: E402
import reset_tasks as rt  # noqa: E402

NOW = datetime.now(timezone.utc)


def pt_text(days: int) -> str:
    """今から days 日後の 11:59pm PT を公式の書き方で"""
    d = NOW.astimezone(rt.PT) + timedelta(days=days)
    return f"{d.strftime('%B')} {d.day}, {d.year} at 11:59pm PT"


def art(body: str) -> str:
    return f"<html><article><p>{body}</p></article></html>"


HOLIDAY = "Plans that started before December 21 at 10am PT also get one limit reset to use. Use your reset by {}. Fable's included."


class Base(unittest.TestCase):
    """にせの公式ヘルプ・追跡サイト・生活タスクボードを用意する"""

    def setUp(self):
        self.old = [str(i) for i in range(100, 120)]
        self.pages = {"100": art("old article")}
        self.listed = list(self.old)
        self.events = {"e0": {"id": "e0", "kind": "reset"}}
        self.rows, self.lines, self.fail_notion = [], [], False
        self.state = os.path.join(tempfile.mkdtemp(), "s.json")
        rt.STATE_FILE = self.state
        self.write({"articles": list(self.old), "watch": ["100"], "done": ["tracker:e0"]})
        os.environ["NOTION_TOKEN"] = "x"
        os.environ.pop("DRY_RUN", None)
        os.environ.pop("TASK_TEST", None)
        rw.fetch = self.fetch
        rw.read_resets = lambda: {"value": [], "items": self.events} if self.events is not None else None
        rw.send_line = lambda text, flex=None: self.lines.append(text) or True
        rt.notion = self.notion

    def write(self, s):
        with open(self.state, "w", encoding="utf-8") as f:
            json.dump(s, f)

    def fetch(self, url):
        if url == rt.HELP_LIST_URL:
            return None if self.listed is None else " ".join(f"/en/articles/{i}-x" for i in self.listed)
        return self.pages.get(url.rsplit("/", 1)[1])

    def notion(self, method, path, body):
        if self.fail_notion:
            raise RuntimeError("Notion HTTP 503")
        if path == "/pages":
            self.rows.append(body["properties"])
            return {"id": "p"}
        conds = body["filter"]["and"]
        lo = next((c["date"]["on_or_after"] for c in conds if "on_or_after" in c.get("date", {})), "0")
        hi = next((c["date"]["on_or_before"] for c in conds if "on_or_before" in c.get("date", {})), "9")
        return {"results": [{"properties": {"タスク名": {"title": [{"plain_text": r["タスク名"]["title"][0]["text"]["content"]}]}}}
                            for r in self.rows if lo <= r["期限日"]["date"]["start"] <= hi]}

    def add(self, aid, body):
        self.listed.append(aid)
        self.pages[aid] = art(body)

    def banked(self, days, **kw):
        t = (NOW.astimezone(rt.PT) + timedelta(days=days)).replace(hour=23, minute=59).astimezone(timezone.utc)
        return {"id": "e1", "kind": "reset", "resetType": "banked", "usableUntil": t.strftime("%Y-%m-%dT%H:%M:%SZ"), **kw}


class TestFlow(Base):
    def test_official_creates_once(self):
        self.add("200", HOLIDAY.format(pt_text(3)))
        self.assertEqual([rt.main(), rt.main()], [0, 0])
        self.assertEqual((len(self.rows), len(self.lines)), (1, 1))
        self.assertEqual(self.rows[0]["タスク名"]["title"][0]["text"]["content"], "Claude無料リセットを使う")

    def test_official_then_tracker_and_reverse(self):
        self.add("200", HOLIDAY.format(pt_text(3)))
        rt.main()
        self.events["e1"] = self.banked(3, scope="Pro, Max + Team")
        rt.main()
        self.assertEqual((len(self.rows), len(self.lines)), (1, 1))

    def test_tracker_first(self):
        self.events["e1"] = self.banked(3, scope="Pro, Max + Team")
        rt.main()
        self.add("200", HOLIDAY.format(pt_text(3)))
        rt.main()
        self.assertEqual((len(self.rows), len(self.lines)), (1, 1))   # 2本の情報源でも LINE は1通

    def test_already_filed_by_hand_still_tells(self):
        self.add("200", HOLIDAY.format(pt_text(3)))
        with open(self.state, encoding="utf-8") as f:
            saved = json.load(f)
        rt.main()
        self.write(saved)
        self.lines.clear()
        self.assertEqual([rt.main(), rt.main()], [0, 0])              # 行はもうある・まだ知らせていない
        self.assertEqual((len(self.rows), len(self.lines)), (1, 1))
        self.assertIn("登録済み", self.lines[0])

    def test_two_kinds_two_lines_and_later_grant(self):
        self.events["e1"] = self.banked(9, resetCoverage="fable")
        self.add("200", HOLIDAY.format(pt_text(9)))
        rt.main()
        self.events["e2"] = {**self.banked(40), "id": "e2"}           # 別の配布は改めて知らせる
        rt.main()
        self.assertEqual((len(self.rows), len(self.lines)), (3, 3))

    def test_release_watch_leaves_banked_to_us(self):
        cur = {"value": ["e1", "e2"], "items": {"e1": self.banked(3), "e2": {"id": "e2", "kind": "reset"}}}
        self.assertEqual([e["id"] for e in rw.new_resets([], cur)], ["e2"])
        self.assertEqual(rw.diff_source("resets", ["e2"], cur), [])

    def test_plan_deadline(self):
        far = self.banked(80)["usableUntil"]
        self.events["e1"] = self.banked(3, resetCoverage="fable", usableUntil=None, bankedDeadlines=[
            {"scope": "Pro + Team", "usableUntil": self.banked(5)["usableUntil"]}, {"scope": "Max, Ultra", "usableUntil": far}])
        rt.main()
        due = datetime.fromisoformat(far.replace("Z", "+00:00")).astimezone(rw.JST).date() - timedelta(days=1)
        self.assertEqual(self.rows[0]["期限日"]["date"]["start"], due.isoformat())
        self.assertIn("Fable", self.rows[0]["タスク名"]["title"][0]["text"]["content"])

    def test_fable_and_full_same_deadline_are_two(self):
        self.add("200", HOLIDAY.format(pt_text(9)))
        self.events["e1"] = self.banked(9, resetCoverage="fable")
        rt.main()
        self.assertEqual(len(self.rows), 2)

    def test_not_filed(self):
        self.events["e1"] = self.banked(-2)                                    # 期限切れ
        self.events["e2"] = {"id": "e2", "kind": "reset"}                      # その場のリセット
        self.add("200", "Your weekly limits still reset on their usual day. Limit resets are given occasionally.")
        self.add("201", "How to export your data by December 24.")
        self.assertEqual(rt.main(), 0)
        self.assertEqual(self.rows, [])

    def test_unknown_deadline(self):
        self.add("200", "Eligible users get one free limit reset to use.")
        rt.main()
        self.assertEqual(len(self.rows), 1)
        self.assertIn("読み取れなかった", self.rows[0]["概要"]["rich_text"][0]["text"]["content"])

    def test_known_article_updated(self):
        self.pages["100"] = art(HOLIDAY.format(pt_text(6)))
        rt.main()
        self.assertEqual(len(self.rows), 1)


class TestFailure(Base):
    def test_notion_down_then_recovers(self):
        self.add("200", HOLIDAY.format(pt_text(3)))
        self.fail_notion = True
        self.assertEqual(rt.main(), 4)
        self.fail_notion = False
        self.assertEqual(rt.main(), 0)
        self.assertEqual((len(self.rows), len(self.lines)), (1, 1))            # LINE は落ちている間に出て、後で重ねない
        self.assertIn("まだ入れられていません", self.lines[0])

    def test_line_down_then_recovers(self):
        self.add("200", HOLIDAY.format(pt_text(3)))
        good, rw.send_line = rw.send_line, lambda text, flex=None: False
        self.assertEqual(rt.main(), 4)                                         # 送れなければ赤
        rw.send_line = good
        self.assertEqual([rt.main(), rt.main()], [0, 0])
        self.assertEqual((len(self.rows), len(self.lines)), (1, 1))

    def test_state_lost_push(self):
        self.add("200", HOLIDAY.format(pt_text(3)))
        with open(self.state, encoding="utf-8") as f:
            saved = json.load(f)
        rt.main()
        self.write(saved)                                                      # 控えの push が失敗したのと同じ
        rt.main()
        self.assertEqual(len(self.rows), 1)

    def test_article_unreadable_retried(self):
        self.listed.append("200")
        rt.main()
        self.pages["200"] = art(HOLIDAY.format(pt_text(3)))
        rt.main()
        self.assertEqual(len(self.rows), 1)

    def test_shape_and_read_failure(self):
        self.listed = []
        self.assertEqual([rt.main(), rt.main(), rt.main()], [0, 4, 4])         # 形の変化は2回目から赤
        self.assertEqual(len(self.lines), 1)                                   # LINE は1回だけ
        self.listed = None
        self.assertEqual([rt.main() for _ in range(6)], [0] * 5 + [4])         # 通信の失敗は6回目から赤

    def test_broken_state_is_red(self):
        for bad in ("", "{}", '{"articles": [], "watch": ["1"], "done": ["1"]}'):
            with open(self.state, "w", encoding="utf-8") as f:
                f.write(bad)
            self.assertEqual(rt.main(), 1)

    def test_dry_run_writes_nothing(self):
        self.add("200", HOLIDAY.format(pt_text(3)))
        with open(self.state, encoding="utf-8") as f:
            before = f.read()
        os.environ["DRY_RUN"] = "1"
        rt.main()
        with open(self.state, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.rows, [])


class TestParse(unittest.TestCase):
    def test_real_sentences(self):
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        g = rt.grant_from_article(HOLIDAY.format("December 24 at 11:59pm PT"), now)
        self.assertEqual([d.astimezone(rw.JST).strftime("%Y-%m-%d %H:%M") for d in g["deadlines"]], ["2026-12-25 16:59"])
        self.assertFalse(g["fable"])
        g = rt.grant_from_article("You get one reset. Use the reset by January 5 at 2:00 pm PT.", now)
        self.assertEqual(g["deadlines"][0].year, 2027)                         # 年またぎ


def utc(s: str) -> datetime:
    return datetime.fromisoformat(s + ":00+00:00")


class TestReread(Base):
    """2027-01-01 の誤報：年の無い期限「by December 24」を年明けに読み直し、翌年の配布と取り違えた"""
    BODY = HOLIDAY.format("December 24 at 11:59pm PT")
    FIRST = utc("2026-12-22T00:00")
    LATER = ("2026-12-26T00:00", "2027-01-01T07:59", "2027-01-01T08:01", "2027-01-11T00:00", "2027-03-08T00:00",
             "2027-06-20T00:00", "2027-07-02T00:00", "2027-12-20T00:00", "2028-01-01T09:00")

    def page(self, body, modified):
        stamp = f'<script>{{"dateModified":"{modified}"}}</script>' if modified else ""
        return stamp + art(body)

    def test_same_article_rings_once_forever(self):
        # 最初に読んだ後、更新日が：そのまま／読めない／本文は同じまま年明け・夏に直された
        for later in ("2026-12-21T18:30:42Z", None, "2027-01-10T00:00:00Z", "2027-07-01T00:00:00Z"):
            for first in ("2026-12-21T18:30:42Z", None):
                with self.subTest(first=first, later=later):
                    self.setUp()
                    self.listed.append("200")
                    self.pages["200"] = self.page(self.BODY, first)
                    self.assertEqual(rt.main(self.FIRST), 0)
                    for t in self.LATER:
                        if later is None or utc(t) >= datetime.fromisoformat(later.replace("Z", "+00:00")):
                            self.pages["200"] = self.page(self.BODY, later)
                        self.assertEqual(rt.main(utc(t)), 0)
                    self.assertEqual((len(self.rows), len(self.lines)), (1, 1))
                    self.assertIn("2026/12/25 16:59", self.lines[0])

    def test_first_read_after_new_year_is_expired(self):
        for stamp in ("2026-12-21T18:30:42Z", None):
            self.setUp()
            self.listed.append("200")
            self.pages["200"] = self.page(self.BODY, stamp)
            rt.main(utc("2027-01-01T11:52"))
            self.assertEqual((self.rows, self.lines), ([], []))

    def test_rewritten_article_rings_again(self):
        """止めが効きすぎて本物の配布を黙らせないこと"""
        cases = [("by January 20 at 11:59pm PT", "2027-01-10T00:00:00Z", "2027-01-10T05:00"),      # 新しい期限に書き換え
                 ("by January 20 at 11:59pm PT", None, "2027-01-10T05:00"),                        # 更新日が読めなくても
                 ("by December 24 at 11:59pm PT", "2027-12-21T00:00:00Z", "2027-12-21T05:00")]     # 翌年に同じ文で使い回し
        for body, stamp, t in cases:
            with self.subTest(body=body, stamp=stamp):
                self.setUp()
                self.listed.append("200")
                self.pages["200"] = self.page(self.BODY, "2026-12-21T18:30:42Z")
                rt.main(self.FIRST)
                self.pages["200"] = self.page(self.BODY.replace("by December 24 at 11:59pm PT", body), stamp)
                self.assertEqual([rt.main(utc(t)), rt.main(utc(t))], [0, 0])
                self.assertEqual((len(self.rows), len(self.lines)), (2, 2))

    def test_new_article_read_late_still_rings(self):
        """見張りが10日止まった後に初めて読んだ記事でも、期限が残っていれば知らせる"""
        self.listed.append("200")
        self.pages["200"] = self.page(HOLIDAY.format("January 20 at 11:59pm PT"), "2026-12-21T18:30:42Z")
        rt.main(utc("2027-01-01T11:52"))
        self.assertEqual((len(self.rows), len(self.lines)), (1, 1))
        self.assertIn("2027/01/21 16:59", self.lines[0])

    def test_modified_formats(self):
        want = utc("2026-12-21T18:30")
        for s in ('"dateModified":"2026-12-21T18:30:00Z"', '{\\"lastUpdatedDate\\":\\"2026-12-21T18:30:00Z\\"}'):
            self.assertEqual(rt.article_modified(s), want)
        for s in ("", None, '"dateModified":"Updated over a week ago"'):
            self.assertIsNone(rt.article_modified(s))


class TestOldResets(unittest.TestCase):
    NOW = datetime(2026, 12, 31, 7, 25, tzinfo=timezone.utc)

    def ids(self, *events):
        cur = {"items": {e["id"]: e for e in events}}
        return [e["id"] for e in rw.new_resets([], cur, self.NOW)]

    def test_backfilled_are_silent(self):
        """2026-12-31 の誤報：過去の告知2件が後から載った"""
        a, b = "2003558482931597413", "2027232172810416493"
        self.assertEqual(self.ids({"id": a, "date": "2025-12-23T20:09:01Z"}, {"id": b}), [])   # b は ID から復元

    def test_late_but_recent_is_told(self):
        self.assertEqual(self.ids({"id": "n1", "date": "2026-12-25T07:25:00Z"}), ["n1"])       # 6日前
        self.assertEqual(self.ids({"id": "n2", "date": "2026-12-23T07:25:00Z"}), [])           # 8日前

    def test_unknown_time_is_told(self):
        self.assertEqual(self.ids({"id": "observed-1"}), ["observed-1"])

    def test_year_is_shown(self):
        self.assertIn("2025/12/24 05:09", rw.reset_lines({"date": "2025-12-23T20:09:01Z"})[0])

    def test_old_banked_without_deadline(self):
        def run(date):
            st = {"articles": ["1"], "watch": [], "done": []}
            e = {"id": "b1", "kind": "reset", "resetType": "banked", "date": date}
            with mock.patch.object(rw, "fetch", return_value=None), \
                 mock.patch.object(rw, "read_resets", return_value={"value": ["b1"], "items": {"b1": e}}):
                return len(rt.collect(st, self.NOW, [], [])), st["done"]
        self.assertEqual(run("2026-02-27T03:59:48Z"), (0, ["tracker:b1"]))
        self.assertEqual(run("2026-12-30T03:59:48Z"), (1, []))


if __name__ == "__main__":
    unittest.main(verbosity=1)
