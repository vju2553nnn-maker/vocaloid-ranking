#!/usr/bin/env python3
"""最新スナップショットと直前のスナップショットの差分から、日次ランキングJSONを出力する。

出力:
    docs/data/latest.json         最新のランキング
    docs/data/YYYY-MM-DD.json     日付別のランキング(直近 --keep-days 日分だけ残す)
    docs/data/index.json          利用可能な日付の一覧

使い方:
    python build_ranking.py [--top 100] [--out docs/data] [--keep-days 28]
"""
import argparse
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

DB_PATH = os.environ.get("VOCA_DB", "data/vocaloid.db")
JST = timezone(timedelta(hours=9))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--out", default="docs/data")
    ap.add_argument("--keep-days", type=int, default=28,
                    help="日付別JSONを残す日数(YouTube API規約の30日ルールに余裕を持たせて28日)")
    args = ap.parse_args()

    conn = sqlite3.connect(DB_PATH)
    latest = conn.execute("SELECT MAX(date) FROM snapshots").fetchone()[0]
    if latest is None:
        raise SystemExit("スナップショットがありません。先に collect.py を実行してください。")
    prev = conn.execute("SELECT MAX(date) FROM snapshots WHERE date < ?", (latest,)).fetchone()[0]
    if prev is None:
        print(f"{latest} の記録しかないため、ランキングはまだ作れません。次回以降の実行で作成されます。")
        return

    rows = conn.execute(
        """
        SELECT v.video_id, v.title, v.channel_title, v.published_at, v.thumbnail,
               a.view_count, a.view_count - b.view_count AS delta
        FROM snapshots a
        JOIN snapshots b ON b.video_id = a.video_id AND b.date = ?
        JOIN videos v ON v.video_id = a.video_id
        WHERE a.date = ? AND v.ignored = 0
        ORDER BY delta DESC
        LIMIT ?
        """,
        (prev, latest, args.top),
    ).fetchall()

    items = [
        {
            "rank": i,
            "video_id": r[0],
            "title": r[1],
            "channel": r[2],
            "published_at": r[3],
            "thumbnail": r[4],
            "total_views": r[5],
            "daily_views": r[6],
            "url": f"https://www.youtube.com/watch?v={r[0]}",
        }
        for i, r in enumerate(rows, start=1)
    ]
    # 例: 12/03 0:30 の記録 − 12/02 0:30 の記録 = 12/02 の1日分の再生数 → ランキング日付は 12/02
    latest_d = datetime.strptime(latest, "%Y-%m-%d").date()
    span_days = (latest_d - datetime.strptime(prev, "%Y-%m-%d").date()).days
    ranking_date = (latest_d - timedelta(days=1)).isoformat()
    payload = {
        "date": ranking_date,
        "snapshot_date": latest,
        "previous_date": prev,
        "span_days": span_days,  # 1 以外なら欠測日があり、複数日分の差分になっている
        "generated_at": datetime.now(JST).isoformat(timespec="seconds"),
        "items": items,
    }

    os.makedirs(args.out, exist_ok=True)
    for name in ("latest.json", f"{ranking_date}.json"):
        with open(os.path.join(args.out, name), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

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
    with open(os.path.join(args.out, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"dates": dates}, f, ensure_ascii=False)

    print(f"{prev} → {latest}: 上位 {len(items)} 件を {args.out} に出力(古いJSONを {removed} 件削除)")


if __name__ == "__main__":
    main()
