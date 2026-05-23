# English Words Database

英語学習用単語データベース構築スクリプト

## 概要

- **12,000語** を使用頻度順に収録
- **英検レベル**（5級〜1級）・**CEFR**（A1〜C1）で分類
- **日本語訳**付き（Google翻訳 + JMdict）
- クイズ用の**選択肢候補**（複数の日本語訳）付き

## 英検レベル分類

| 英検 | CEFR | 頻度順位 | 語数 |
|------|------|---------|------|
| 5級  | A1   | 1–600   | 600語 |
| 4級  | A1-A2 | 601–1200 | 600語 |
| 3級  | A2   | 1201–2000 | 800語 |
| 準2級 | A2-B1 | 2001–3500 | 1,500語 |
| 2級  | B1   | 3501–5000 | 1,500語 |
| 準1級 | B2   | 5001–8000 | 3,000語 |
| 1級  | C1   | 8001–12000 | 4,000語 |

## データソース

- **単語リスト**: [wordfreq](https://github.com/rspeer/wordfreq) (SUBTLEX corpus)
- **日本語訳（主訳）**: Google翻訳（deep_translator）
- **日本語訳（選択肢）**: [JMdict](https://www.edrdg.org/jmdict/j_jmdict.html)
- **英英定義・例文**: [Free Dictionary API](https://dictionaryapi.dev/)

## 出力ファイル

```
english_words.db    - SQLite データベース
english_words.csv   - CSV（Excel対応）
english_words.json  - JSON（クイズアプリ向け）
```

## DBスキーマ

```sql
-- 単語テーブル
words (
    id, word, pos, rank, eiken, eiken_ja, cefr,
    phonetic, def_en, def_ja, example
)

-- 選択肢テーブル（4択クイズ用）
meanings (
    id, word_id, ja, en, is_main
)
```

## 使い方

```bash
pip3 install wordfreq deep_translator

# フル実行（約1時間）
python3 build_wordlist.py

# 高速版（英英定義なし・約15分）
python3 build_wordlist.py --fast

# Google翻訳で主訳を高品質化（約40分）
python3 build_wordlist.py --gtrans

# CSV/JSONを再エクスポートのみ
python3 build_wordlist.py --export
```
