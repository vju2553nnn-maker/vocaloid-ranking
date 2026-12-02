#!/usr/bin/env python3
"""再生数の記録から、日間・週間・月間のランキングJSONを出力する。

ランキングは「総合」と、docs/characters.json に定義した各キャラクターごとに作る。
それぞれに「すべて」と「新曲(投稿から --new-days 日以内)」の2種類を作る。

出力:
    docs/data/latest.json         最新の日間ランキング
    docs/data/YYYY-MM-DD.json     日付別の日間ランキング(直近 --keep-days 日分だけ残す)
    docs/data/index.json          利用可能な日付の一覧
    docs/data/weekly.json         週間ランキング(直近7日間の増加数)
    docs/data/monthly.json        月間ランキング(直近28日間の増加数)

JSONの形:
    videos:        {動画ID: {title, channel, published_at, thumbnail, total_views, daily_views}}
                   (週間・月間は daily_views の代わりに period_views)
    rankings:      {"all": [動画ID, ...], "miku": [...], ...}   # 増加数の多い順
    rankings_new:  同じ形。投稿から --new-days 日以内の動画だけ

使い方:
    python build_ranking.py [--top 100] [--out docs/data] [--keep-days 28]
"""
import argparse
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

DB_PATH = os.environ.get("VOCA_DB", "data/vocaloid.db")
CHARACTERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "characters.json")
JST = timezone(timedelta(hours=9))
UTC = timezone.utc


def character_ids():
    with open(CHARACTERS_FILE, encoding="utf-8") as f:
        groups = json.load(f)["groups"]
    return [c["id"] for g in groups for c in g["characters"]]


def jst_midnight_utc(d):
    """日付(date)の日本時間 0:00 を、YouTube形式のUTC文字列にする。"""
    dt = datetime(d.year, d.month, d.day, tzinfo=JST).astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_payload(rows, top, new_cutoff, gain_key, extra):
    """rows: (video_id, title, channel, published_at, thumbnail, total_views, gain, characters) を増加数の多い順に並べたもの"""
    cids = character_ids()
    rankings = {"all": [], **{c: [] for c in cids}}
    rankings_new = {"all": [], **{c: [] for c in cids}}
    for r in rows:
        tags = r[7]
        is_new = (r[3] or "") >= new_cutoff
        for target, ok in ((rankings, True), (rankings_new, is_new)):
            if not ok:
                continue
            if len(target["all"]) < top:
                target["all"].append(r[0])
            for cid in cids:
                if f",{cid}," in tags and len(target[cid]) < top:
                    target[cid].append(r[0])

    used = {vid for t in (rankings, rankings_new) for ids in t.values() for vid in ids}
    videos = {
        r[0]: {
            "title": r[1],
            "channel": r[2],
            "published_at": r[3],
            "thumbnail": r[4],
            "total_views": r[5],
            gain_key: r[6],
        }
        for r in rows
        if r[0] in used
    }
    return {**extra, "generated_at": datetime.now(JST).isoformat(timespec="seconds"),
            "videos": videos, "rankings": rankings, "rankings_new": rankings_new}


def write_json(path, payload):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))


def daily_rows(conn, prev, latest):
    return conn.execute(
        """
        SELECT v.video_id, v.title, v.channel_title, v.published_at, v.thumbnail,
               a.view_count, a.view_count - b.view_count AS delta, COALESCE(v.characters, '')
        FROM snapshots a
        JOIN snapshots b ON b.video_id = a.video_id AND b.date = ?
        JOIN videos v ON v.video_id = a.video_id
        WHERE a.date = ? AND v.ignored = 0
        ORDER BY delta DESC
        """,
        (prev, latest),
    ).fetchall()


def period_rows(conn, latest, days):
    """直近 days 日間の増加数。

    基準は latest の days 日前の記録(なければ、それ以降で最も古い記録の日)。
    基準の日に記録がない動画は、次のように扱う。
      - 基準の日より後に投稿された動画: 0 からの増加(= 現在の再生数すべて)
      - それ以前に投稿された動画: その動画の最初の記録からの増加(追跡開始前の分は含まれない)
    返り値: (rows, 実際の基準日 または None)
    """
    latest_d = datetime.strptime(latest, "%Y-%m-%d").date()
    want = (latest_d - timedelta(days=days)).isoformat()
    start = conn.execute("SELECT MIN(date) FROM snapshots WHERE date >= ? AND date < ?", (want, latest)).fetchone()[0]
    if start is None:
        return [], None
    start_d = datetime.strptime(start, "%Y-%m-%d").date()
    boundary = jst_midnight_utc(start_d)
    raw = conn.execute(
        """
        WITH first AS (
            SELECT video_id, MIN(date) AS d0 FROM snapshots WHERE date >= ? AND date < ? GROUP BY video_id
        )
        SELECT v.video_id, v.title, v.channel_title, v.published_at, v.thumbnail,
               a.view_count, b.view_count, f.d0, COALESCE(v.characters, '')
        FROM snapshots a
        JOIN first f ON f.video_id = a.video_id
        JOIN snapshots b ON b.video_id = f.video_id AND b.date = f.d0
        JOIN videos v ON v.video_id = a.video_id
        WHERE a.date = ? AND v.ignored = 0
        """,
        (start, latest, latest),
    ).fetchall()
    rows = []
    for vid, title, ch, pub, th, now_v, base_v, d0, tags in raw:
        if d0 != start and (pub or "") >= boundary:
            base_v = 0
        gain = now_v - base_v
        if gain > 0:
            rows.append((vid, title, ch, pub, th, now_v, gain, tags))
    rows.sort(key=lambda r: r[6], reverse=True)
    return rows, start


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=100, help="総合・各キャラクターそれぞれの掲載件数")
    ap.add_argument("--out", default="docs/data")
    ap.add_argument("--keep-days", type=int, default=28,
                    help="日付別JSONを残す日数(YouTube API規約の30日ルールに余裕を持たせて28日)")
    ap.add_argument("--new-days", type=int, default=7, help="「新曲」とみなす、投稿からの日数")
    args = ap.parse_args()

    conn = sqlite3.connect(DB_PATH)
    latest = conn.execute("SELECT MAX(date) FROM snapshots").fetchone()[0]
    if latest is None:
        raise SystemExit("スナップショットがありません。先に collect.py を実行してください。")
    prev = conn.execute("SELECT MAX(date) FROM snapshots WHERE date < ?", (latest,)).fetchone()[0]
    if prev is None:
        print(f"{latest} の記録しかないため、ランキングはまだ作れません。次回以降の実行で作成されます。")
        return

    # 例: 12/03 0:30 の記録 − 12/02 0:30 の記録 = 12/02 の1日分の再生数 → ランキング日付は 12/02
    latest_d = datetime.strptime(latest, "%Y-%m-%d").date()
    ranking_date = (latest_d - timedelta(days=1)).isoformat()
    new_cutoff = jst_midnight_utc(latest_d - timedelta(days=args.new_days))
    os.makedirs(args.out, exist_ok=True)

    # ---- 日間 ----
    rows = daily_rows(conn, prev, latest)
    payload = build_payload(rows, args.top, new_cutoff, "daily_views", {
        "date": ranking_date,
        "snapshot_date": latest,
        "previous_date": prev,
        "span_days": (latest_d - datetime.strptime(prev, "%Y-%m-%d").date()).days,  # 1 以外なら欠測日あり
    })
    for name in ("latest.json", f"{ranking_date}.json"):
        write_json(os.path.join(args.out, name), payload)

    # ---- 週間・月間 ----
    for name, days in (("weekly", 7), ("monthly", 28)):
        prows, start = period_rows(conn, latest, days)
        if not prows:
            continue
        actual = (latest_d - datetime.strptime(start, "%Y-%m-%d").date()).days
        pp = build_payload(prows, args.top, new_cutoff, "period_views", {
            "date": ranking_date,
            "period": name,
            "period_start": start,        # この日から
            "period_end": ranking_date,   # この日まで(両端を含む)
            "period_days": actual,        # 実際に集計できた日数(記録が足りないと days より短い)
            "target_days": days,
        })
        write_json(os.path.join(args.out, f"{name}.json"), pp)
        print(f"{name}: {start} 〜 {ranking_date}({actual}日分) 総合 {len(pp['rankings']['all'])} 件")

    # YouTube API の規約(取得データは30日以内に更新または削除)に合わせ、古い日付別JSONを削除する
    cutoff = (latest_d - timedelta(days=args.keep_days)).isoformat()
    removed = 0
    for f in os.listdir(args.out):
        if f.endswith(".json") and f[0].isdigit() and f[:-5] < cutoff:
            os.remove(os.path.join(args.out, f))
            removed += 1

    dates = sorted(
        f[:-5] for f in os.listdir(args.out)
        if f.endswith(".json") and f[0].isdigit()
    )
    write_json(os.path.join(args.out, "index.json"), {"dates": dates})

    filled = sum(1 for k, v in payload["rankings"].items() if k != "all" and v)
    new_n = len(payload["rankings_new"]["all"])
    print(f"{prev} → {latest}: 総合 {len(payload['rankings']['all'])} 件 / 新曲 {new_n} 件 / キャラ別 {filled} 種類を {args.out} に出力"
          f"(古いJSONを {removed} 件削除)")


if __name__ == "__main__":
    main()
