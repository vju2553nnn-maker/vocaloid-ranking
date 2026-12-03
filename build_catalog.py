#!/usr/bin/env python3
"""楽曲カタログ(docs/data/catalog.json)を作る。

タグが付けられた動画(Supabase に保存されたID一覧)について、YouTube から
タイトル・サムネイル・投稿者名・再生数を取り直して、毎回まるごと作り直す。

YouTube API の規約(取得したデータは30日以内に更新または削除)に合わせた作りです。
  - 毎日取り直すので、掲載している情報はいつも最新(最大でも1日前)
  - 取り直しで動画が見つからなかった(削除・非公開)場合は、カタログから外す
  - 取り直しに失敗し続けて古くなったカタログは、27日を過ぎたら削除する
  - ボカロ関連の語を含まない動画は載せない

接続先(Supabase)は docs/config.js から読む。空のときは何もしない。

使い方:
    export YOUTUBE_API_KEY="..."
    python build_catalog.py [--out docs/data]
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import collect  # api_get / looks_like_vocaloid / 判定キーワードを再利用する

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_JS = os.path.join(ROOT, "docs", "config.js")
JST = timezone(timedelta(hours=9))
MAX_AGE_DAYS = 27
YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def read_config():
    try:
        text = open(CONFIG_JS, encoding="utf-8").read()
    except OSError:
        return None, None
    # コメント行を除いてから読む
    text = "\n".join(l for l in text.splitlines() if not l.strip().startswith("//"))
    url = re.search(r'url\s*:\s*"([^"]*)"', text)
    key = re.search(r'anonKey\s*:\s*"([^"]*)"', text)
    return (url.group(1).strip() if url else ""), (key.group(1).strip() if key else "")


def sb_post(url, key, path, body, token=None):
    req = urllib.request.Request(
        url.rstrip("/") + path, data=json.dumps(body).encode(), method="POST",
        headers={"apikey": key, "Authorization": "Bearer " + (token or key), "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def get_tagged_ids(url, key):
    """匿名ログインして、タグが付いた動画のID一覧を取得する(秘密のキーは不要)。"""
    token = sb_post(url, key, "/auth/v1/signup", {})["access_token"]
    ids = sb_post(url, key, "/rest/v1/rpc/catalog_video_ids", {}, token)
    return [i for i in dict.fromkeys(ids or []) if YT_ID.match(i)]


def fetch_info(ids):
    """YouTube から50本ずつまとめて取得。返り値: {動画ID: 情報}"""
    out = {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        data = collect.api_get("videos", part="snippet,statistics", id=",".join(chunk), maxResults=50)
        for it in data.get("items", []):
            sn = it["snippet"]
            if not collect.looks_like_vocaloid(sn):
                continue
            thumbs = sn.get("thumbnails", {})
            thumb = (thumbs.get("medium") or thumbs.get("default") or {}).get("url")
            chars = [c for c in collect.detect_characters(sn).split(",") if c]
            out[it["id"]] = {
                "title": sn.get("title"),
                "channel": sn.get("channelTitle"),
                "published_at": sn.get("publishedAt"),
                "thumbnail": thumb,
                "total_views": int(it.get("statistics", {}).get("viewCount", 0)),
                "characters": chars,
            }
    return out


def expire_if_old(path):
    """取り直しに失敗したとき、古くなりすぎたカタログは削除する(30日ルール)。"""
    try:
        gen = json.load(open(path, encoding="utf-8")).get("generated_at")
        age = datetime.now(JST) - datetime.fromisoformat(gen)
    except Exception:
        return
    if age > timedelta(days=MAX_AGE_DAYS):
        os.remove(path)
        print(f"カタログが{age.days}日前のままなので、規約に合わせて削除しました")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/data")
    args = ap.parse_args()
    path = os.path.join(args.out, "catalog.json")

    url, key = read_config()
    if not url or not key:
        print("docs/config.js が未設定のため、カタログの作成を省略します")
        return

    try:
        ids = get_tagged_ids(url, key)
    except Exception as e:  # Supabase に接続できない場合
        print(f"タグの一覧を取得できませんでした: {e}")
        expire_if_old(path)
        return
    print(f"タグが付いた動画: {len(ids)} 件")

    try:
        info = fetch_info(ids) if ids else {}
    except collect.ApiError as e:
        print(f"YouTube から取得できませんでした: {e}")
        expire_if_old(path)
        return

    os.makedirs(args.out, exist_ok=True)
    kept = [i for i in ids if i in info]
    payload = {"generated_at": datetime.now(JST).isoformat(timespec="seconds"),
               "ids": kept, "videos": {i: info[i] for i in kept}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"カタログ: {len(kept)} 件を出力(対象外・見つからない動画 {len(ids) - len(kept)} 件、API {collect.units_used} ユニット)")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # ランキングの更新を止めないため、失敗しても終了コード0で終える
        print(f"カタログの作成に失敗しました: {e}")
        sys.exit(0)
