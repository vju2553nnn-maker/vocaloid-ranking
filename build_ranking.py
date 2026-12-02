#!/usr/bin/env python3
"""最新スナップショットと直前のスナップショットの差分から、日次ランキングJSONを出力する。

ランキングは「総合」と、docs/characters.json に定義した各キャラクターごとに作る。

出力:
    docs/data/latest.json         最新のランキング
    docs/data/YYYY-MM-DD.json     日付別のランキング(直近 --keep-days 日分だけ残す)
    docs/data/index.json          利用可能な日付の一覧

JSONの形:
    videos:   {動画ID: {title, channel, published_at, thumbnail, total_views, daily_views}}
    rankings: {"all": [動画ID, ...], "miku": [動画ID, ...], ...}   # 日間再生数の多い順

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


def character_ids():
    with open(CHARACTERS_FILE, encoding="utf-8") as f:
        groups = json.load(f)["groups"]
    return [c["id"] for g in groups for c in g["characters"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=100, help="総合・各キャラクターそれぞれの掲載件数")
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

    # 差分のある動画をすべて取得(キャラクター別に上位を取るため、ここでは件数を絞らない)
    rows = conn.execute(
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

    rankings = {"all": [], **{cid: [] for cid in character_ids()}}
    for r in rows:
        tags = r[7]
        if len(rankings["all"]) < args.top:
            rankings["all"].append(r[0])
        for cid in rankings:
            if cid != "all" and f",{cid}," in tags and len(rankings[cid]) < args.top:
                rankings[cid].append(r[0])

    used = {vid for ids in rankings.values() for vid in ids}
    videos = {
        r[0]: {
            "title": r[1],
            "channel": r[2],
            "published_at": r[3],
            "thumbnail": r[4],
            "total_views": r[5],
            "daily_views": r[6],
        }
        for r in rows
        if r[0] in used
    }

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
        "videos": videos,
        "rankings": rankings,
    }

    os.makedirs(args.out, exist_ok=True)
    for name in ("latest.json", f"{ranking_date}.json"):
        with open(os.path.join(args.out, name), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))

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

    filled = sum(1 for k, v in rankings.items() if k != "all" and v)
    print(f"{prev} → {latest}: 総合 {len(rankings['all'])} 件 / キャラ別 {filled} 種類を {args.out} に出力"
          f"(古いJSONを {removed} 件削除)")


if __name__ == "__main__":
    main()
