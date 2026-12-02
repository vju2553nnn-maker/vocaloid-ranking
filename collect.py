#!/usr/bin/env python3
"""ボカロ動画を自動で見つけ、累計再生数を SQLite に日次スナップショットとして保存する。

収集は3段構えです。
  1. キーワード検索(時間帯を細かく区切って新着動画を網羅的に拾う)  ... search.list 1日100回の専用枠
  2. 見つけた動画のチャンネルのうち、再生数が閾値を超えたものを自動登録(スノーボール方式)
     登録済みチャンネルの最新動画は安価に取得できる                 ... playlistItems.list 1ユニット/回
  3. 追跡中の全動画の再生数を50本ずつまとめて取得                    ... videos.list 1ユニット/回

使い方:
    export YOUTUBE_API_KEY="あなたのAPIキー"
    python collect.py                 # 通常実行(1日1回を想定)
    python collect.py --no-discover   # 検索を行わない(クォータ節約・テスト用)

channels.txt に書いたチャンネルは「ボカロ専門」とみなし、キーワード判定なしで追跡します(任意)。
"""
import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://www.googleapis.com/youtube/v3"
JST = timezone(timedelta(hours=9))
DB_PATH = os.environ.get("VOCA_DB", "data/vocaloid.db")
CHANNELS_FILE = "channels.txt"

# API の消費ユニット(指定のないものは 1)。search.list は「1日100回」の専用枠で、1万ユニットの枠には含まれない。
COST = {"search": 0}
units_used = 0
search_calls = 0


class ApiError(Exception):
    def __init__(self, code, endpoint, body):
        super().__init__(f"YouTube API エラー {code} ({endpoint}): {body[:300]}")
        self.code, self.endpoint, self.body = code, endpoint, body

CHARACTERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "characters.json")


def load_characters():
    """[(id, [キーワード(小文字)])] を返す。"""
    with open(CHARACTERS_FILE, encoding="utf-8") as f:
        groups = json.load(f)["groups"]
    return [(c["id"], [k.lower() for k in c["keywords"]]) for g in groups for c in g["characters"]]


CHARACTERS = load_characters()

# ボカロ関連かどうかの判定に使うキーワード(小文字で比較)。タイトル・概要欄・タグが対象。
KEYWORDS = [
    "ボカロ", "vocaloid", "ボーカロイド", "裏命", "星界", "synthesizer v", "cevio", "utau",
    "voiceroid", "ボイスロイド", "voicevox", "ボイボ",
] + [k for _, kws in CHARACTERS for k in kws]

# 検索クエリ (クエリ, 音楽カテゴリに絞るか)。1つにつき「時間帯の数」だけ search.list を呼ぶ。
# VOICEROID系の動画は音楽以外のカテゴリ(ゲーム・エンタメ等)に入ることが多いので絞らない。
DISCOVER_QUERIES = [
    ("ボカロ", True), ("VOCALOID", True), ("初音ミク", True), ("重音テト", True),
    ("オリジナル曲 ボカロ", True), ("feat. 初音ミク", True),
    ("VOICEROID", False), ("VOICEVOX ずんだもん", False), ("結月ゆかり", False), ("可不 CeVIO", False),
]


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def api_get(endpoint, **params):
    global units_used, search_calls
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        sys.exit("環境変数 YOUTUBE_API_KEY を設定してください")
    params["key"] = key
    url = f"{API}/{endpoint}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as res:
            units_used += COST.get(endpoint, 1)
            if endpoint == "search":
                search_calls += 1
            return json.load(res)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise ApiError(e.code, endpoint, body) from None
    except urllib.error.URLError as e:
        raise ApiError(0, endpoint, str(e.reason)) from None


def init_db(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS videos (
            video_id      TEXT PRIMARY KEY,
            title         TEXT,
            channel_id    TEXT,
            channel_title TEXT,
            published_at  TEXT,
            thumbnail     TEXT,
            source        TEXT,            -- 'channel'(手動登録) / 'auto'(自動登録チャンネル) / 'search'(検索)
            ignored       INTEGER DEFAULT 0,
            first_seen    TEXT,
            characters    TEXT             -- 該当キャラクターIDのカンマ区切り (例: ",miku,gumi,")
        );
        CREATE TABLE IF NOT EXISTS snapshots (
            video_id   TEXT,
            date       TEXT,               -- JST の日付 (YYYY-MM-DD)
            view_count INTEGER,
            PRIMARY KEY (video_id, date)
        );
        CREATE TABLE IF NOT EXISTS channels (
            channel_id   TEXT PRIMARY KEY,
            source       TEXT,             -- 'auto'
            added_at     TEXT,
            last_checked TEXT
        );
        """
    )
    cols = [r[1] for r in conn.execute("PRAGMA table_info(videos)")]
    if "characters" not in cols:  # 以前のバージョンで作られたDBを移行
        conn.execute("ALTER TABLE videos ADD COLUMN characters TEXT")


def load_manual_channels():
    if not os.path.exists(CHANNELS_FILE):
        return []
    ids = []
    for line in open(CHANNELS_FILE, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if line:
            ids.append(line.split()[0])
    return ids


def fetch_channel_uploads(channel_id, max_items):
    """チャンネルの最新アップロード動画IDを返す(アップロード再生リストは UC を UU に置換)。"""
    if not channel_id.startswith("UC"):
        return []
    try:
        data = api_get(
            "playlistItems",
            part="contentDetails",
            playlistId="UU" + channel_id[2:],
            maxResults=min(max_items, 50),
        )
    except ApiError as e:
        if e.code in (403, 429, 0):
            raise
        return []  # 削除・非公開のチャンネルなど。この1件だけ飛ばす
    return [it["contentDetails"]["videoId"] for it in data.get("items", [])]


def discover_by_search(window_hours, slice_hours, max_calls):
    """直近 window_hours 時間を slice_hours ごとに区切り、各区間 × 各クエリで検索する。

    1回の検索で取れるのは最大50件なので、時間を細かく区切って取りこぼしを減らす。
    検索は1日100回の専用枠なので、max_calls 回に達したら打ち切る。割り当て超過などで失敗したときも、取得済みの結果で続行する。
    """
    now = datetime.now(timezone.utc)
    t = now - timedelta(hours=window_hours)
    slices = []
    while t < now:
        end = min(t + timedelta(hours=slice_hours), now)
        slices.append((t, end))
        t = end

    ids, calls, saturated = [], 0, 0
    for start, end in slices:
        for q, music_only in DISCOVER_QUERIES:
            if calls >= max_calls:
                print(f"  検索の上限({max_calls}回)に達したため打ち切り")
                return list(dict.fromkeys(ids)), saturated
            params = dict(
                part="id",
                q=q,
                type="video",
                order="date",
                publishedAfter=iso(start),
                publishedBefore=iso(end),
                regionCode="JP",
                maxResults=50,
            )
            if music_only:
                params["videoCategoryId"] = "10"  # 音楽。ボカロ曲の大半はここに入る
            try:
                data = api_get("search", **params)
            except ApiError as e:
                print(f"  検索を中断します(取得済みの結果で続行): {e}")
                return list(dict.fromkeys(ids)), saturated
            calls += 1
            items = data.get("items", [])
            if len(items) >= 50:
                saturated += 1  # 50件ちょうど = その区間はまだ取りこぼしがある可能性
            ids += [it["id"]["videoId"] for it in items if it.get("id", {}).get("videoId")]
    return list(dict.fromkeys(ids)), saturated


def register(conn, video_ids, source, today):
    new = 0
    for vid in video_ids:
        cur = conn.execute(
            "INSERT OR IGNORE INTO videos (video_id, source, first_seen) VALUES (?, ?, ?)",
            (vid, source, today),
        )
        new += cur.rowcount
        if source == "channel":  # 手動登録チャンネルの動画は無条件で追跡対象にする
            conn.execute("UPDATE videos SET source='channel', ignored=0 WHERE video_id=?", (vid,))
    return new


def looks_like_vocaloid(snippet):
    text = " ".join(
        [snippet.get("title", ""), snippet.get("description", "")] + snippet.get("tags", [])
    ).lower()
    return any(k in text for k in KEYWORDS)


def detect_characters(snippet):
    """タイトル・タグ・概要欄の冒頭から該当キャラクターを判定する(概要欄の末尾のクレジット欄による誤判定を避ける)。"""
    text = " ".join(
        [snippet.get("title", ""), snippet.get("description", "")[:300]] + snippet.get("tags", [])
    ).lower()
    found = [cid for cid, kws in CHARACTERS if any(k in text for k in kws)]
    return "," + ",".join(found) + "," if found else ""


def snapshot(conn, today, track_days):
    cutoff = iso(datetime.now(timezone.utc) - timedelta(days=track_days))
    rows = conn.execute(
        "SELECT video_id, source FROM videos "
        "WHERE ignored = 0 AND (published_at IS NULL OR published_at >= ?)",
        (cutoff,),
    ).fetchall()
    sources = dict(rows)
    ids = list(sources)
    saved = ignored = 0
    for i in range(0, len(ids), 50):
        chunk = ids[i : i + 50]
        data = api_get("videos", part="snippet,statistics", id=",".join(chunk), maxResults=50)
        for it in data.get("items", []):
            vid, sn = it["id"], it["snippet"]
            # 手動登録チャンネル以外は、キーワード判定を通ったものだけ残す
            if sources[vid] != "channel" and not looks_like_vocaloid(sn):
                conn.execute("UPDATE videos SET ignored = 1 WHERE video_id = ?", (vid,))
                ignored += 1
                continue
            thumbs = sn.get("thumbnails", {})
            thumb = (thumbs.get("medium") or thumbs.get("default") or {}).get("url")
            conn.execute(
                "UPDATE videos SET title=?, channel_id=?, channel_title=?, published_at=?, thumbnail=?, "
                "characters=? WHERE video_id=?",
                (sn.get("title"), sn.get("channelId"), sn.get("channelTitle"),
                 sn.get("publishedAt"), thumb, detect_characters(sn), vid),
            )
            views = int(it.get("statistics", {}).get("viewCount", 0))  # 非公開設定だと欠落する
            conn.execute(
                "INSERT OR REPLACE INTO snapshots (video_id, date, view_count) VALUES (?, ?, ?)",
                (vid, today, views),
            )
            saved += 1
    return saved, ignored


def promote_channels(conn, today, min_views):
    """再生数が閾値以上のボカロ動画を持つチャンネルを、自動追跡チャンネルとして登録する。"""
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO channels (channel_id, source, added_at)
        SELECT DISTINCT v.channel_id, 'auto', ?
        FROM videos v JOIN snapshots s ON s.video_id = v.video_id AND s.date = ?
        WHERE v.ignored = 0 AND v.channel_id IS NOT NULL AND s.view_count >= ?
        """,
        (today, today, min_views),
    )
    return cur.rowcount


def prune(conn, today, keep_days):
    """ランキングに必要なのは直近の記録だけなので、古いスナップショットを削除する。"""
    cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    cur = conn.execute("DELETE FROM snapshots WHERE date < ?", (cutoff,))
    return cur.rowcount


def purge_stale(conn, track_days):
    """追跡期間を過ぎた動画のタイトル・投稿者名・サムネイルを消す(YouTube API規約: 30日以内に更新または削除)。

    行そのものは残し ignored=1 にする(再び追跡対象へ戻らないようにするため)。
    """
    cutoff = iso(datetime.now(timezone.utc) - timedelta(days=track_days))
    cur = conn.execute(
        "UPDATE videos SET title=NULL, channel_title=NULL, thumbnail=NULL, characters=NULL, ignored=1 "
        "WHERE published_at IS NOT NULL AND published_at < ? AND (title IS NOT NULL OR ignored = 0)",
        (cutoff,),
    )
    conn.execute("DELETE FROM snapshots WHERE video_id IN (SELECT video_id FROM videos WHERE ignored = 1)")
    return cur.rowcount


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-discover", action="store_true", help="キーワード検索を行わない")
    ap.add_argument("--search-calls", type=int, default=40, help="検索の最大回数(1日100回の専用枠。手動実行の余裕を残すため40)")
    ap.add_argument("--search-window-hours", type=int, default=32, help="何時間前までの新着を検索するか")
    ap.add_argument("--slice-hours", type=int, default=8, help="検索時間帯の区切り幅(時間)")
    ap.add_argument("--channel-budget", type=int, default=2000, help="1回に確認する自動登録チャンネル数の上限")
    ap.add_argument("--promote-views", type=int, default=5000, help="この再生数以上の動画の投稿者を自動登録")
    ap.add_argument("--uploads-per-channel", type=int, default=20, help="チャンネルごとに確認する最新動画数")
    ap.add_argument("--track-days", type=int, default=28, help="投稿から何日間の動画を追跡するか(30日ルールのため28日)")
    ap.add_argument("--keep-snapshot-days", type=int, default=28, help="再生数の記録を何日分残すか(月間ランキングに28日分必要。API規約の30日以内)")
    args = ap.parse_args()

    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    init_db(conn)
    today = datetime.now(JST).strftime("%Y-%m-%d")
    print(f"[{today}] 収集開始")

    new = 0

    # 1) キーワード検索で新着を発見
    if not args.no_discover:
        ids, saturated = discover_by_search(args.search_window_hours, args.slice_hours, args.search_calls)
        new += register(conn, ids, "search", today)
        print(f"検索で {len(ids)} 本を発見(取りこぼしの可能性がある時間帯: {saturated} 件)")

    # 2) 登録済みチャンネル(手動 + 自動)の最新動画を確認
    manual = load_manual_channels()
    try:
        for ch in manual:
            new += register(conn, fetch_channel_uploads(ch, args.uploads_per_channel), "channel", today)
    except ApiError as e:
        print(f"  手動登録チャンネルの確認を中断します: {e}")
    auto = [
        r[0]
        for r in conn.execute(
            "SELECT channel_id FROM channels ORDER BY COALESCE(last_checked, '') ASC LIMIT ?",
            (args.channel_budget,),
        )
        if r[0] not in set(manual)
    ]
    try:
        for ch in auto:
            new += register(conn, fetch_channel_uploads(ch, args.uploads_per_channel), "auto", today)
            conn.execute("UPDATE channels SET last_checked = ? WHERE channel_id = ?", (today, ch))
    except ApiError as e:
        print(f"  自動登録チャンネルの確認を中断します: {e}")
    print(f"チャンネル確認: 手動 {len(manual)} 件 / 自動 {len(auto)} 件")
    print(f"新規に追跡対象へ追加: {new} 本")

    # 3) 追跡中の全動画の再生数を保存
    saved, ignored = snapshot(conn, today, args.track_days)
    print(f"再生数を保存: {saved} 本 / ボカロ以外として除外: {ignored} 本")

    # 4) 人気動画の投稿者を自動登録(次回以降、チャンネル経由で安価に追える)
    promoted = promote_channels(conn, today, args.promote_views)
    print(f"自動登録チャンネルを追加: {promoted} 件")

    purged = purge_stale(conn, args.track_days)
    print(f"追跡期間を過ぎた動画の情報を削除: {purged} 本")

    pruned = prune(conn, today, args.keep_snapshot_days)
    print(f"{args.keep_snapshot_days}日より前の記録を削除: {pruned} 行")

    conn.commit()
    conn.execute("VACUUM")  # 削除した分だけファイルサイズを縮める
    conn.close()
    print(f"今回のAPI消費: 約 {units_used} ユニット(1日の上限は通常 10,000) / 検索 {search_calls} 回(1日の上限は100回)")


if __name__ == "__main__":
    try:
        main()
    except ApiError as e:
        sys.exit(str(e))
