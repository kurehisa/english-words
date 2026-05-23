#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
English Word Database Builder
英単語データベース構築スクリプト（VPS実行用）

Phase 1: wordfreq で12000語リスト生成（使用頻度順）
Phase 2: JMdict で日本語訳取得（オフライン）
Phase 3: Free Dictionary API で英英定義取得（約2時間）
Phase 4: SQLite / CSV / JSON エクスポート

Usage:
    python3 build_wordlist.py           # フル実行（約2時間）
    python3 build_wordlist.py --fast    # Phase3スキップ（約15分）
    python3 build_wordlist.py --export  # エクスポートのみ
"""

import sqlite3, json, time, csv, gzip, sys, re, argparse
import xml.etree.ElementTree as ET
from urllib import request, error
from pathlib import Path
from datetime import datetime

# ============================================================
# 設定
# ============================================================
WORK_DIR   = Path(__file__).parent
DB_PATH    = WORK_DIR / "english_words.db"
CSV_PATH   = WORK_DIR / "english_words.csv"
JSON_PATH  = WORK_DIR / "english_words.json"
JMDICT_GZ  = WORK_DIR / "JMdict_e.gz"
LOG_PATH   = WORK_DIR / "build.log"

JMDICT_URL = "http://ftp.edrdg.org/pub/Nihongo/JMdict_e.gz"
DICT_API   = "https://api.dictionaryapi.dev/api/v2/entries/en/{}"

WORD_COUNT = 12000

# 英検レベルマッピング（使用頻度順位による近似）
EIKEN_MAP = [
    (600,   "eiken5",     "英検5級",   "A1"),
    (1200,  "eiken4",     "英検4級",   "A1-A2"),
    (2000,  "eiken3",     "英検3級",   "A2"),
    (3500,  "pre_eiken2", "英検準2級", "A2-B1"),
    (5000,  "eiken2",     "英検2級",   "B1"),
    (8000,  "pre_eiken1", "英検準1級", "B2"),
    (12000, "eiken1",     "英検1級",   "C1"),
]

def get_eiken(rank):
    for threshold, code, label, cefr in EIKEN_MAP:
        if rank <= threshold:
            return code, label, cefr
    return "eiken1", "英検1級", "C1"

def log(msg):
    ts  = datetime.now().strftime("%H:%M:%S")
    out = f"[{ts}] {msg}"
    print(out, flush=True)
    with open(LOG_PATH, 'a', encoding='utf-8') as f:
        f.write(out + "\n")

# ============================================================
# DB初期化
# ============================================================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS words (
            id        INTEGER PRIMARY KEY,
            word      TEXT UNIQUE NOT NULL,
            pos       TEXT DEFAULT '',
            rank      INTEGER NOT NULL,
            eiken     TEXT NOT NULL,
            eiken_ja  TEXT NOT NULL,
            cefr      TEXT NOT NULL,
            phonetic  TEXT DEFAULT '',
            def_en    TEXT DEFAULT '',
            def_ja    TEXT DEFAULT '',
            example   TEXT DEFAULT '',
            api_done    INTEGER DEFAULT 0,
            gtrans_done INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS meanings (
            id      INTEGER PRIMARY KEY,
            word_id INTEGER REFERENCES words(id),
            ja      TEXT NOT NULL,
            en      TEXT DEFAULT '',
            is_main INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS ix_rank  ON words(rank);
        CREATE INDEX IF NOT EXISTS ix_eiken ON words(eiken);
        CREATE INDEX IF NOT EXISTS ix_wid   ON meanings(word_id);
    """)
    conn.commit()
    return conn

# ============================================================
# Phase 1: wordfreq で単語リスト生成
# ============================================================
def phase1(conn):
    log("=== Phase 1: 単語リスト生成 (wordfreq) ===")
    try:
        from wordfreq import top_n_list
    except ImportError:
        log("ERROR: pip3 install wordfreq")
        sys.exit(1)

    raw   = top_n_list('en', WORD_COUNT + 3000)
    words = [w for w in raw if re.match(r'^[a-z]{2,}$', w)][:WORD_COUNT]

    for i, w in enumerate(words, 1):
        c, l, cefr = get_eiken(i)
        conn.execute(
            "INSERT OR IGNORE INTO words (word,rank,eiken,eiken_ja,cefr) VALUES (?,?,?,?,?)",
            (w, i, c, l, cefr)
        )
    conn.commit()
    log(f"  {len(words)} 語を登録完了")

# ============================================================
# Phase 2: JMdict で日本語訳取得（オフライン）
# ============================================================
def download_jmdict():
    if JMDICT_GZ.exists():
        log(f"  JMdict 既存: {JMDICT_GZ.stat().st_size // 1024} KB")
        return
    log(f"  JMdict ダウンロード中... ({JMDICT_URL})")
    request.urlretrieve(JMDICT_URL, JMDICT_GZ)
    log(f"  ダウンロード完了: {JMDICT_GZ.stat().st_size // 1024} KB")

def build_jmdict_index():
    log("  JMdict XML パース中 (数分かかります)...")

    with gzip.open(JMDICT_GZ, 'rb') as f:
        raw = f.read()

    # Python標準XMLパーサーはDTDエンティティを解決できないため除去
    raw = re.sub(rb'<!DOCTYPE[^[]*\[[^\]]*\]>', b'', raw, flags=re.DOTALL)
    raw = re.sub(rb'&[a-zA-Z0-9-]+;', b'', raw)

    root = ET.fromstring(raw)

    # {word: [(score, ja_word, reading, en_gloss)]}
    # score が高いほど優先（完全一致 > 冠詞+単語 > 動詞不定形 > 短いフレーズ > その他）
    index = {}

    for entry in root.findall('entry'):
        kanji   = [k.text for k in entry.findall('.//keb') if k.text]
        kana    = [k.text for k in entry.findall('.//reb') if k.text]
        ja_word = kanji[0] if kanji else (kana[0] if kana else '')
        reading = kana[0] if kana else ''

        for sense in entry.findall('sense'):
            for gloss in sense.findall('gloss'):
                lang = gloss.get('{http://www.w3.org/XML/1998/namespace}lang', 'eng')
                if lang != 'eng' or not gloss.text:
                    continue
                text = gloss.text.strip()
                tl   = text.lower()

                for w in re.findall(r'\b[a-z]{2,}\b', tl):
                    # 完全一致が最高スコア
                    if tl == w:
                        score = 100
                    elif tl in ('a ' + w, 'an ' + w, 'the ' + w, 'to ' + w):
                        score = 80
                    elif re.match(r'^' + re.escape(w) + r'(\s|$)', tl):
                        score = 50
                    elif len(tl.split()) <= 3:
                        score = 20
                    else:
                        score = 5
                    index.setdefault(w, []).append((score, ja_word, reading, text))

    # スコア降順でソート（同スコアはファイル順を維持）
    for w in index:
        index[w].sort(key=lambda x: -x[0])

    log(f"  インデックス構築完了: {len(index)} 英語キー")
    return index

def phase2(conn, overwrite=False):
    log("=== Phase 2: JMdict 日本語訳取得 ===")
    download_jmdict()
    index = build_jmdict_index()

    rows = conn.execute("SELECT id, word FROM words ORDER BY rank").fetchall()
    matched = 0

    for wid, word in rows:
        entries = index.get(word, [])
        if not entries:
            continue

        # entries: (score, ja_word, reading, en_gloss) 降順済み
        ja_main = entries[0][1] or entries[0][2]

        if overwrite:
            conn.execute("UPDATE words SET def_ja=? WHERE id=?", (ja_main, wid))
        else:
            conn.execute("UPDATE words SET def_ja=? WHERE id=? AND def_ja=''", (ja_main, wid))

        # 選択肢用に複数候補を登録（最大8件・重複除去）
        conn.execute("DELETE FROM meanings WHERE word_id=?", (wid,))
        seen, rank_m = set(), 0
        for score, ja, reading, en in entries[:15]:
            display = ja or reading
            if display and display not in seen:
                seen.add(display)
                conn.execute(
                    "INSERT INTO meanings (word_id, ja, en, is_main) VALUES (?,?,?,?)",
                    (wid, display, en, 1 if rank_m == 0 else 0)
                )
                rank_m += 1
                if rank_m >= 8:
                    break
        matched += 1

    conn.commit()
    log(f"  JMdict マッチ: {matched} / {len(rows)} 語")

# ============================================================
# Phase 2b: Google翻訳で主訳を高品質化（deep_translator）
# 推定 ~40分 / 12000語
# ============================================================
def phase2b(conn):
    try:
        from deep_translator import GoogleTranslator
    except ImportError:
        log("  WARN: deep_translator未インストール。スキップ。pip3 install deep_translator")
        return

    rows = conn.execute(
        "SELECT id, word FROM words WHERE gtrans_done=0 ORDER BY rank"
    ).fetchall()
    log(f"=== Phase 2b: Google翻訳 ({len(rows)} 語 / 推定{len(rows)//60}分) ===")

    translator = GoogleTranslator(source='en', target='ja')
    errors = 0

    for i, (wid, word) in enumerate(rows):
        try:
            ja = translator.translate(word)
            if ja and ja != word:
                conn.execute(
                    "UPDATE words SET def_ja=?, gtrans_done=1 WHERE id=?",
                    (ja, wid)
                )
            else:
                conn.execute("UPDATE words SET gtrans_done=1 WHERE id=?", (wid,))
            errors = 0
        except Exception as ex:
            errors += 1
            log(f"  ERR [{i+1}] {word}: {ex}")
            if errors >= 5:
                log("  連続エラー5回：中断。後で再実行してください。")
                break
            time.sleep(2)

        if (i + 1) % 300 == 0:
            conn.commit()
            pct = (i + 1) * 100 // len(rows)
            log(f"  進捗: {i+1}/{len(rows)} ({pct}%)")

        time.sleep(0.25)

    conn.commit()
    done = conn.execute("SELECT COUNT(*) FROM words WHERE gtrans_done=1").fetchone()[0]
    log(f"  Google翻訳完了: {done} / 12000 語")

# ============================================================
# Phase 3: Free Dictionary API で英英定義取得
# ============================================================
def phase3(conn, fast=False):
    if fast:
        log("=== Phase 3: スキップ (--fast モード) ===")
        return

    rows = conn.execute(
        "SELECT id, word FROM words WHERE api_done=0 ORDER BY rank"
    ).fetchall()
    eta_min = len(rows) * 5 // (60 * 10)
    log(f"=== Phase 3: Free Dictionary API ({len(rows)} 語 / 推定 {eta_min}分) ===")

    for i, (wid, word) in enumerate(rows):
        try:
            url = DICT_API.format(word)
            req = request.Request(url, headers={'User-Agent': 'EnWordBuilder/1.0'})
            with request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read())

            if data and isinstance(data, list):
                e       = data[0]
                phonetic = e.get('phonetic', '')
                meanings = e.get('meanings', [])
                pos = def_en = example = ''
                if meanings:
                    m       = meanings[0]
                    pos     = m.get('partOfSpeech', '')
                    d       = m.get('definitions', [{}])[0]
                    def_en  = d.get('definition', '')
                    example = d.get('example', '')

                conn.execute("""
                    UPDATE words SET
                        pos      = CASE WHEN pos=''      THEN ? ELSE pos      END,
                        phonetic = CASE WHEN phonetic='' THEN ? ELSE phonetic END,
                        def_en   = CASE WHEN def_en=''   THEN ? ELSE def_en   END,
                        example  = CASE WHEN example=''  THEN ? ELSE example  END,
                        api_done = 1
                    WHERE id=?
                """, (pos, phonetic, def_en, example, wid))
            else:
                conn.execute("UPDATE words SET api_done=1 WHERE id=?", (wid,))

        except error.HTTPError as e:
            if e.code == 404:
                conn.execute("UPDATE words SET api_done=1 WHERE id=?", (wid,))
            else:
                log(f"  HTTP{e.code}: {word}")
        except Exception as ex:
            log(f"  ERR {word}: {ex}")

        if (i + 1) % 200 == 0:
            conn.commit()
            pct = (i + 1) * 100 // len(rows)
            log(f"  進捗: {i+1}/{len(rows)} ({pct}%)")

        time.sleep(0.5)

    conn.commit()
    log("  Phase 3 完了")

# ============================================================
# Phase 4: CSV / JSON エクスポート
# ============================================================
def phase4(conn):
    log("=== Phase 4: エクスポート ===")

    # JOIN で一括取得（クイズ用に複数の日本語訳も含める）
    rows = conn.execute("""
        SELECT w.word, w.pos, w.rank, w.eiken, w.eiken_ja, w.cefr,
               w.phonetic, w.def_en, w.def_ja, w.example,
               GROUP_CONCAT(m.ja, '|') AS meanings_ja
        FROM words w
        LEFT JOIN meanings m ON m.word_id = w.id
        GROUP BY w.id
        ORDER BY w.rank
    """).fetchall()

    # --- CSV ---
    with open(CSV_PATH, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow([
            'word', 'pos', 'rank', 'eiken', 'eiken_ja', 'cefr',
            'phonetic', 'definition_en', 'definition_ja', 'example', 'meanings_ja'
        ])
        w.writerows(rows)
    log(f"  CSV:  {CSV_PATH} ({len(rows)} 行)")

    # --- JSON（クイズアプリ向け） ---
    data = []
    for r in rows:
        meanings = [m.strip() for m in (r[10] or '').split('|') if m.strip()]
        data.append({
            "word":       r[0],
            "pos":        r[1],
            "rank":       r[2],
            "eiken":      r[3],
            "eiken_ja":   r[4],
            "cefr":       r[5],
            "phonetic":   r[6],
            "def_en":     r[7],
            "def_ja":     r[8],
            "example":    r[9],
            "meanings_ja": meanings   # クイズの選択肢用
        })

    with open(JSON_PATH, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    log(f"  JSON: {JSON_PATH} ({len(data)} 語)")

# ============================================================
# メイン
# ============================================================
def main():
    ap = argparse.ArgumentParser(description='English Word Database Builder')
    ap.add_argument('--fast',         action='store_true', help='Phase3(API定義)をスキップ（高速）')
    ap.add_argument('--export',       action='store_true', help='エクスポートのみ（DB→CSV/JSON）')
    ap.add_argument('--redo-jmdict',  action='store_true', help='JMdict日本語訳を強制上書き再実行')
    ap.add_argument('--gtrans',       action='store_true', help='Phase2b: Google翻訳で主訳を高品質化（~40分）')
    args = ap.parse_args()

    log("=" * 50)
    log(f"English Word DB Builder 開始: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    log(f"DB:   {DB_PATH}")
    log("=" * 50)

    conn = init_db()
    # DB列追加（既存DBへの後付け対応）
    try:
        conn.execute("ALTER TABLE words ADD COLUMN gtrans_done INTEGER DEFAULT 0")
        conn.commit()
    except Exception:
        pass

    if args.export:
        phase4(conn)
    elif args.redo_jmdict:
        phase2(conn, overwrite=True)
        phase4(conn)
    elif args.gtrans:
        phase2b(conn)
        phase4(conn)
    else:
        phase1(conn)
        phase2(conn)
        phase3(conn, fast=args.fast)
        phase4(conn)

    conn.close()
    log("=" * 50)
    log("完了！")
    log(f"  DB:   {DB_PATH}")
    log(f"  CSV:  {CSV_PATH}")
    log(f"  JSON: {JSON_PATH}")
    log("=" * 50)

if __name__ == '__main__':
    main()
