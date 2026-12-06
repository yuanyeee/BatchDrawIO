# BatchDrawIO

**A-AUTO / JP1 ジョブ定義解析・可視化・移行Diff基盤（Python標準ライブラリのみ・完全オフライン動作）**

外部パッケージのインストールや外部ネットワーク接続を一切必要とせず、社内オフライン環境・閉域網でも Python 3.10+ があれば即座に動作します。

---

## 主な特徴

- **完全ゼロ依存**: Python標準ライブラリ（`csv`, `json`, `re`, `xml.etree.ElementTree`, `pathlib`, `argparse`, `hashlib` 等）のみで動作。`pip install` 不要。
- **A-AUTO / JP1 両対応（Unified IR）**:
  - JP1/AJS3 (`ajsprint -a` 出力テキスト): `unit=`, `ty=`, `el=`（GUI座標継承）, `ar=`, `eun=`（待ち合わせ）, `ncr=`（ジョブネットコネクタ）を解析。
  - JP1/AJS3 - DA（Excelテンプレート `.xlsx`/`.xlsm`/CSV）: 双方向対応（`--source jp1-da` で図面化/Diff、`--emit-da` でA-AUTO等からDA投入用 `da_definitions.xlsx` を生成）。詳細は [docs/jp1_da_guide.md](docs/jp1_da_guide.md) 参照。
  - A-AUTO（マスターCSV）: バージョン差異（A-AUTO 50 / Ver.7・8 / `mastercsv`）を JSON カラムマッピングで吸収（英語・日本語ヘッダ標準対応）。
- **出力フォーマット選択（`--format drawio|mermaid|both`）**:
  - **draw.io XML (`.drawio`)**: 既定は `nested`（グループ＞ネット＞ジョブを入れ子の枠で1ページに表示）。ほかに `single`（タブ切替＋L1→L2ハイパーリンク）/ `group`（グループ別分割）/ `net`（ネット別分割）。1,000ジョブ以上でも軽快に閲覧・編集可能。
  - **Mermaid + AI可読Markdown**: `INDEX.md` + `L1_overview.md` + `l2/<net>.md`（500ノード超自動分割＋直下にジョブ一覧Markdownテーブル付与）。グループ単位の入れ子全体図 `nested/<group>.md`（subgraph の入れ子でグループ＞ネット＞ジョブを表現、範囲外との依存は破線ノード）も出力。
  - **Google Sheets / Excel台帳 (`ledger.csv`)**: `utf-8-sig`（BOM付きUTF-8）出力により文字化けせず即取り込み可能。孤立ジョブ候補フラグ（`Orphan_Flag`）自動付与。
  - **Unified IR (`ir.json`)**: AIや他ツールによる機械解析・差分比較用の中間データ。
- **新旧トポロジーDiff (`diff` サブコマンド)**:
  - A-AUTOとJP1の `ir.json` を比較し、ノード・先行/後行エッジの欠落や追加を `diff_report.md` / `diff_report.json` に出力。
  - 同じシステム同士（A-AUTO ⇔ A-AUTO / JP1 ⇔ JP1）は世代比較として、属性変更・所属移動も検出し、色分けした差分図 `diff_overview.drawio` と変更一覧CSVを出力。

---

## クイックスタート（GUI・インストール不要）

非エンジニアの方や対話的に調査したい場合は、**完全オフラインGUI（ブラウザ画面）**を利用できます。画面内に「6. 使い方・ガイド」タブとワンクリックのサンプル体験機能を内蔵しています。

- **Windowsダブルクリック起動**: `start_gui.bat` をダブルクリック
- **コマンド起動**:
  ```powershell
  python -m batchdrawio gui
  ```
- **社内配布用ポータブルZIP作成（Python未導入PC向け）**:
  ```powershell
  powershell -ExecutionPolicy Bypass -File scripts\build_dist.ps1 -Mode embed
  ```
  生成された `dist\BatchDrawIO_Portable_win64.zip` を配布すると、受け取った側は **ZIP解凍 → `start_gui.bat` ダブルクリック** だけで利用できます。
- **出力先とデータの後片付け**: 出力先を空欄にした変換・Diffの結果は `ドキュメント\BatchDrawIO_output`（環境変数 `BATCHDRAWIO_OUTPUT_DIR` で変更可）の下に、実行ごとの日時付きフォルダ（例: `20261201_153012_H6.261129_run_3fa9`）として残ります。複数タブで同時に実行しても同じフォルダにはなりません。出力先を指定した場合、そのフォルダに前回の出力があると、上書きするか日時付きサブフォルダに出すかを確認します。アップロードした定義ファイルは一時フォルダに置かれ、GUIを Ctrl+C で終了すると削除されます（コマンドプロンプトを閉じて終了した場合は、次回起動時に1日以上前の残りを削除）。
- **出力履歴（「5. 出力履歴」タブ）**: 出力先を空欄にして実行した変換・Diff・DA出力を一覧します。各実行フォルダには実行記録 `manifest.json`（日時・入力ファイルとそのSHA-256・オプション・件数・出力一覧）が残ります。一覧から主要ファイルのダウンロード、フォルダを開く、`ir.json` を **探索で開く**（再変換不要）、2件を選んで **比較**（古い方→新しい方で世代比較）、Diffの行は **Diffで開く** でDiff画面（集計・一覧・ダウンロード・差分図）を復元、**ごみ箱へ移動**（Windows、元に戻せます）ができます。各行には **メモ** と **ピン留め（★）** を付けられ（フォルダ内の `history_meta.json` に保存）、メモでの検索と「ピン留めのみ」表示ができます。**古い出力を整理…** では、ピン留めしていない指定日数（既定90日）より前の出力を、対象一覧を確認したうえでまとめてごみ箱へ移動します。記録のない以前のフォルダは「旧形式」と表示されます。
- **タブを閉じた場合**: コマンドプロンプトに表示される `#token=...` 付きのURLを開き直してください。

---

## クイックスタート（CLI・インストール不要）

リポジトリ直下でそのまま `python -m batchdrawio` を実行できます。

### 1. JP1 `ajsprint` サンプルから draw.io・Mermaid・台帳・IR を一括生成

```powershell
python -m batchdrawio convert --source jp1 --input samples/jp1_sample.ajs --out demo_output/jp1 --format both --split-by single --emit-ir --emit-ledger
```

### 2. A-AUTO マスターCSV（CP932 / Shift-JIS）から可視化＋DA投入用Excelを一括生成

```powershell
python -m batchdrawio convert --source aauto --input samples/aauto_networks.csv --jobs samples/aauto_jobs.csv --out demo_output/aauto --format both --split-by group --emit-ir --emit-ledger --emit-da
```

### 2b. JP1/AJS3 - DA Excelテンプレート（`.xlsx` / `.xlsm`）から図面・IRを生成

```powershell
python -m batchdrawio convert --source jp1-da --input samples/jp1_da_sample.xlsx --out demo_output/jp1_da --format both --split-by single --emit-ir --emit-ledger
```

### 2c. 全階層を1枚の入れ子図にする（既定の draw.io 出力）

`--split-by` を省略したときの draw.io 出力です。A-AUTOのネットフロー図にジョブも含め、JP1のグループ／ネット／ジョブ階層も1ページで俯瞰できます。

```powershell
python -m batchdrawio convert --source aauto --input samples/aauto_networks.csv --jobs samples/aauto_jobs.csv --out demo_output/nested --format drawio
```

GUIの「2. トポロジー探索」でもツールバーの **入れ子全体図** で同じ図を表示できます（枠のダブルクリックでそのグループ／ネットだけに絞り込み、「Mermaid表示」でその範囲の入れ子Mermaidコードをコピー可能）。影響範囲ハイライトと「関連のみ抽出」（影響ノードとその所属グループ／ネットだけで再配置）も利用できます。

数千ジョブ規模では1ページが大きくなり draw.io での表示が重くなるため、`--split-by single` / `group` との使い分けを推奨します（枠は draw.io 上で折りたたみ可能）。

### 3. 大規模環境（1,000ジョブ以上）向け推奨オプション

1,000ジョブ以上の環境では `--split-by group`（業務グループ単位で `.drawio` を分割）を推奨します。

```powershell
python -m batchdrawio convert --source jp1 --input prod_all.ajs --out out_prod --format both --split-by group --max-nodes 80 --emit-ir --emit-ledger
```

### 4. 新旧トポロジー Diff（A-AUTO ⇔ JP1）

```powershell
python -m batchdrawio diff --old demo_output/aauto/ir.json --new demo_output/jp1/ir.json --out demo_output/diff
```

### 4b. 世代比較（A-AUTO ⇔ A-AUTO / JP1 ⇔ JP1）

同じシステムの新旧 `ir.json` を渡すと（JP1 ajsprint と JP1-DA の組み合わせも同じシステムとして扱います）自動で世代比較になり、ID完全一致で照合したうえで **追加・削除・変更（コマンド等の属性）・移動（所属グループ／ネットの変更）** を検出します。

```powershell
python -m batchdrawio diff --old ir_1129.json --new ir_1201.json --out demo_output/gen_diff
```

出力: `diff_report.md` / `diff_report.json` に加え、変更一覧 `diff_changes.csv`（Excel用）と、差分を色分けした入れ子1枚図 `diff_overview.drawio`（追加=緑、削除=赤破線、変更=橙、移動=青）。

比較対象: グループ／ネット／ジョブ／外部参照の有無と所属、名前・種別、すべての属性（A-AUTO: JCL/コマンド・実行区分・環境・スケジュール・起動条件・コメント・旧マスタ状態など、JP1: `ty`・コマンド・ホスト・スケジュール・`eun`/`ncr` 等の追加属性を1項目ずつ）、依存エッジの有無とラベル。JP1の `el=` 座標（配置のみの変更）と表示用の説明項目は比較しません。差分図の変更ユニットには変わった項目名（例: `変更: command, host`）、移動ユニットには移動元が表示され、GUIのDiffタブでは変更前後の値の違う部分を色付けします。

### 4c. 複数ウィンドウで並べて比較（GUI）

ヘッダーの **＋新しいウィンドウ** で、別のデータを読み込んだウィンドウを並べて開けます（ウィンドウごとに独立したデータ）。

- 「3. 新旧Diff検証」で **別ウィンドウ: …** や **このウィンドウの前回読込分** を選ぶと、ファイルを読み直さずに比較できます。
- 世代比較の結果は **差分を図で見る（新しいウィンドウ）** で、色分けした入れ子全体図として開けます。色分け済みの `diff_overview.drawio` もダウンロードできます。
- 変更一覧の行をクリックすると、差分ウィンドウでそのユニットを選択して表示します。差分ウィンドウの左ツリーでは **差分あり** で追加・削除・変更・移動のあるユニットだけを一覧できます。
- 「2. トポロジー探索」の **他ウィンドウと連動** がONのとき、あるウィンドウでジョブを選ぶと他のウィンドウでも同じジョブが選択されます。

### 5. 大規模デモデータの生成（ベンチマーク・検証用）

```powershell
python -m batchdrawio gen-demo --out demo_1200 --nets 40 --jobs-per-net 30
```

---

## 全CLIオプション一覧（`convert`）

| オプション | 説明 | デフォルト |
| :--- | :--- | :--- |
| `--source` | 入力種別（`jp1` / `jp1-da` / `aauto`） | 必須 |
| `--input` | 入力ファイルパス（JP1は `.ajs` テキスト、JP1-DAは `.xlsx`/`.xlsm`/`.csv`、A-AUTOはCSV） | 必須 |
| `--jobs` | A-AUTO用ジョブマスターCSVパス（ネットワークCSVと分離している場合） | なし |
| `--sheet` | JP1-DA用Excelシート名（省略時は先頭シート） | 先頭シート |
| `--mapping` | カラムマッピングJSONファイルパス | 内蔵デフォルト |
| `--out` | 出力ディレクトリパス | 必須 |
| `--format` | 出力形式（`drawio` / `mermaid` / `both`） | `both` |
| `--split-by` | draw.io分割単位（`single` / `group` / `net` / `nested`）。`nested` はグループ＞ネット＞（子ネット）＞ジョブを入れ子の枠で1ページに描く（`drawio/nested_overview.drawio`）。8層を超える長いジョブ列は折り返して配置 | `nested` |
| `--hide-recovery` | リカバリージョブおよび異常時エッジを非表示にする | 無効 |
| `--exclude-old-master` | A-AUTOの旧マスタ（`(*)`）行を除外する | 無効 |
| `--max-nodes` | Mermaid L2図の1ブロックあたり最大ノード数（超過時は自動分割） | `500` |
| `--encoding` | 入力文字コード（`auto` / `cp932` / `utf-8` / `utf-8-sig`） | `auto` |
| `--emit-ir` | 統一中間表現 `ir.json` を出力する | 無効 |
| `--emit-ledger` | Google Sheets/Excel用台帳 `ledger.csv` を出力する | 無効 |
| `--emit-da` | JP1/AJS3-DA投入用 `jp1_da/da_definitions.xlsx` と `.csv` を出力する | 無効 |

### `diff` オプション

| オプション | 説明 | デフォルト |
| :--- | :--- | :--- |
| `--old` / `--new` | 比較する旧／新環境の `ir.json` | 必須 |
| `--id-map` | `old_id,new_id` 形式のID対照CSV（名称変更があるノードの突き合わせ用） | なし |
| `--mode` | `auto`（同じシステム同士なら世代比較）/ `same`（世代比較）/ `cross`（移行比較: 末尾ユニット名で照合） | `auto` |
| `--out` | 差分レポート出力ディレクトリ | 必須 |

### `gui` オプション

| オプション | 説明 | デフォルト |
| :--- | :--- | :--- |
| `--port` | 待受ポート番号（使用中の場合は空きポートを自動割当） | `8765` |
| `--no-browser` | 起動時にブラウザを自動で開かない | 無効 |

---

## pip でのインストール（任意）

```powershell
pip install .
batchdrawio --help
```

---

## A-AUTO カラムマッピングの調整方法

実環境のA-AUTOマスターCSVのヘッダ名が異なる場合は、`samples/aauto_mapping.default.json` をコピーして項目名リストを追記し、`--mapping` で指定してください（Pythonコードの修正は不要です）。

---

## テストの実行

```powershell
python -m unittest discover -s tests -v
```

---

## 関連ドキュメント・設計書

- [提案書兼実施計画書](docs/proposal_and_plan.md)
- [JP1/AJS3 - DA 設定・運用ガイド](docs/jp1_da_guide.md)
- [GUI設計・実装計画書](docs/gui_design_and_plan.md)
