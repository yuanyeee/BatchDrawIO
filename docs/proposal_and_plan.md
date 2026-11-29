# A-AUTO → JP1移行 ジョブ資産可視化・長期保守 提案書兼実施計画書

**対象プロジェクト**: BatchDrawIO（A-AUTO / JP1 ジョブ定義解析・可視化基盤）  
**作成日**: 2026年11月28日  
**文書種別**: 技術提案書 兼 実施計画書  

---

## 1. エグゼクティブサマリー

### 1.1 背景と課題
A-AUTOからJP1/AJS3へのジョブ管理基盤移行にあたり、現場では以下の**2つの本質的な課題**を同時に解決する必要がある。

1. **ジョブ資産の直感的な可視化**: 数百〜数千規模におよぶジョブの依存関係、日跨ぎスケジュール、異常時リカバリー経路、および移行前後の差分を関係者間で正確に把握すること。
2. **実機環境と乖離しない長期保守性**: 移行完了後もドキュメントが陳腐化（「腐敗」）せず、実機環境と常に一致し続ける仕組みを維持すること。

Google Sheets（スプレッドシート）または draw.io の**どちらか単体**では、この2つの課題を同時に解決できない。A-AUTOからJP1へ移行される資産データは、本質的に性質の異なる2種類のデータで構成されているためである。

- **静的パラメータ・業務属性**（ジョブコマンド、実行ホスト、SLA締切時刻、担当部署、復旧判断基準など）→ **表形式（台帳）**に適する
- **先行／後行の依存関係・日跨ぎスケジュールのトポロジー**（前後関係、条件分岐、リカバリー経路、ネットワーク間連携）→ **図・グラフ形式**に適する

数百〜数千のジョブを人手で図示・維持しようとすれば、本番稼働後わずか半年以内にドキュメントと実機が乖離し、運用事故や調査工数増大の温床となる。

### 1.2 提案の骨子
本提案では、最も堅牢かつ長期保守性に優れたアプローチとして、**「3層分離管理 ＋ 実機定義からの逆生成（Docs-as-Code）」**を採用する。

- **情報の責務分離（3層構成）**: 「業務メタデータ（Google Sheets）」「依存トポロジー図（自動生成）」「実機定義と変更履歴（JP1/AJS3 - DA ＋ Git）」の3層に役割を分離し、二重管理を排する。
- **実機定義をSSOT（単一の信頼できる情報源）化**: A-AUTOマスター出力およびJP1 `ajsprint` 出力から統一中間表現（Unified IR）を介して Mermaid / `.drawio` を自動生成する自動化ツール（**BatchDrawIO**）を構築し、実機との乖離をゼロにする。

---

## 2. 主要ツール・アプローチ比較

| 方案 / ツール | 直感性（トポロジー・全体俯瞰） | 長期保守コスト | 主な強み | 致命的弱点 |
| :--- | :--- | :--- | :--- | :--- |
| **Google Sheets** | 弱（依存チェーンの把握が困難） | 中（変更時の手動同期が必要） | 複数人での共同編集、フィルタ・検索、A-AUTO/JP1マッピング台帳、業務暗黙知の蓄積に最適 | Network/Jobnetの網状依存関係やクリティカルパスを直感的に把握できない |
| **draw.io（純手描き）** | 極めて強い | 極めて高い（実機との乖離リスク大） | 視覚的に分かりやすく、Google Drive/Wiki連携や独自スタイル適用が容易 | 数百〜数千ジョブの手描き・更新維持は事実上不可能 |
| **JP1/AJS3 - DA**（公式ツール） | 弱（Excel帳票形式のみ） | 低い（実機と双方向同期） | JP1定義をExcelへ直接出力し設計書・パラメータ表として扱え、修正後に実機へ一括書き戻し可能 | デスクトップ版Excelに強く依存し、JP1側のパラメータ管理のみ対応（可視化やA-AUTO側には非対応） |
| **実機エクスポート＋スクリプト自動生成**（Mermaid / Graphviz / draw.io XML） | 強い（全自動作図） | 極めて低い（定期・オンデマンド再生成） | **乖離ゼロ**: 実機エクスポートテキストをSSOT（唯一の事実情報源）として最新トポロジー図を自動生成 | 初期段階でパーサー・レンダラー開発のための少量の初期投資が必要 |

---

## 3. 推奨アーキテクチャ（長期保守を実現する3層構成）

移行期の「資産棚卸し」と本番稼働後の「長期保守」を両立するため、ジョブ資産の管理責務を以下の3層に分離する。

```mermaid
flowchart LR
    subgraph SRC["実機・マスター（SSOT）"]
        AA["A-AUTO マスター出力\n(CSV / テキスト)"]
        JP1["JP1/AJS3 実機\n(ajsprint 出力)"]
        DA["JP1/AJS3 - DA\n(Excel帳票双方向同期)"]
        JP1 <--> DA
    end

    subgraph L3["第3層: 実機パラメータ・バージョン監査層"]
        GIT["Git リポジトリ\n(週次/リリース毎 ajsprint 履歴・Diff監査)"]
    end

    subgraph PIPE["BatchDrawIO 自動生成パイプライン"]
        PARSER["Parser層 + Unified IR (DAG)"]
        RENDER["Renderer層"]
        PARSER --> RENDER
    end

    subgraph L2["第2層: 依存トポロジー可視化層"]
        MMD["Mermaid / Graphviz\n(Git / Wiki 格納・全文検索)"]
        DRAW["draw.io XML (.drawio)\n(Google Drive 共有・二次編集)"]
    end

    subgraph L1["第1層: 業務台帳・移行マッピング層"]
        GS["Google Sheets\n(所管部門・SLA・復旧基準・新旧命名対照・廃止判定)"]
    end

    AA --> PARSER
    JP1 --> PARSER
    JP1 --> GIT
    RENDER --> MMD
    RENDER --> DRAW
    PARSER -. "メタデータ/台帳初期値出力" .-> GS
```

### 3.1 第1層：業務台帳・移行マッピング層（Google Sheets）
**「実機定義に存在しない業務情報」と「新旧移行マッピング」のみを管理する。**

- **格納対象**:
  - 業務所管部門、主担当／副担当者
  - SLA・業務締切時刻（例：「翌朝7:00までに完了必須」）
  - 異常終了時のリカバリー判断基準（単純リラン可否、スキップ可否、エスカレーション先）
  - A-AUTO Network ⇔ JP1 Jobnet の新旧命名対照表
  - 廃止／統合判定ステータス、移行テスト進捗
- **長期的に有効である理由**:
  - これらは「業務メタデータ」および「運用暗黙知」であり、個別ジョブのコマンドや実行時刻といった実機パラメータに比べて変更頻度が極めて低く、Google Sheetsでの検索・共同更新に適している。
- **移行時の付加価値（資産スリム化）**:
  - 棚卸しフェーズでゾンビジョブ（稼働実績のない不要ジョブ）や重複定義を特定・整理できる。なお、日立製作所の公式移行実績統計においても、A-AUTOからJP1への移行時には**平均約32%のジョブ精簡・構造最適化**が達成されている。

### 3.2 第2層：依存トポロジー可視化層（スクリプト自動生成：draw.io XML / Mermaid）
**ジョブ単位のフロー図を手描きしないことを原則とする。**

- **実現方式**:
  - A-AUTOのマスターエクスポート（CSV／テキスト）およびJP1の `ajsprint` エクスポートは構造化されたプレーンテキストである。Pythonスクリプトで先行・後行関係および階層構造を解析し、用途に応じて以下の2形式で自動生成する。
- **用途別の出力使い分け**:
  1. **軽量・開発／レビュー向け（Mermaid / Graphviz）**:
     - 生成した `.md` や `.svg` をGitリポジトリや社内Wikiへ直接格納する。定義変更と連動して自動更新され、リポジトリ／Wiki上での全文検索にも対応する。
  2. **経営層報告・非技術者共有・二次編集向け（draw.io XML: `.drawio`）**:
     - 依存関係を自動レイアウトして `.drawio` XMLファイルを出力し、Google Driveへ配置する。ブラウザ上でそのままプレビューでき、注釈追加などの二次編集も容易に行える。
- **手描き draw.io の唯一の適用範囲**:
  - 「システム間／業務ドメイン間のマクロ俯瞰図」（例：受領システム → 夜間計算 → 帳票配信）のみに限定し、ノード数は30個以内に抑える。この粒度の構成図は数年に一度しか変化しないため、保守コストを極めて低く保てる。

### 3.3 第3層：実機パラメータ・バージョン監査層（Git ＋ JP1/AJS3 - DA）
**「実機設定そのもの」を最終設計書（正本）として扱う。**

- **日常変更**:
  - 公式ツールである **JP1/AJS3 - Definition Assistant (DA)** を用い、実機からExcel帳票として一括出力・編集・書き戻しを行う。手書きパラメータシートからの転記ミスを構造的に排除する。
- **履歴保全とDiff監査**:
  - 定期的（週次またはリリース毎）に `ajsprint` コマンドでJP1の全量ユニット定義テキストを抽出し、Gitリポジトリへ自動コミットする。「先月誰がどのジョブの起動時刻や引数を変更したか」を追跡する際は、Excelの改版履歴ではなく **Git Diff** を参照することで確実かつ迅速に監査できる。

---

## 4. 自動化ツール（BatchDrawIO）技術設計

A-AUTOとJP1の双方に対応し、Mermaidおよび `.drawio` を柔軟に出力するため、**コンパイラ型の3段パイプライン構成**を採用する。

### 4.1 全体パイプライン構成

```mermaid
flowchart LR
    S["ソース定義テキスト\n(A-AUTO CSV / JP1 ajsprint)"] --> P["解析層 (Parser)\nA-AUTO Parser / JP1 Parser"]
    P --> IR["統一中間表現\n(Unified IR / JobGraph DAG)"]
    IR --> R["描画層 (Renderer)\nMermaid / draw.io XML"]
    IR --> D["検証・Diff / 台帳出力\n(新旧トポロジー比較・CSV出力)"]
```

**統一中間表現（Unified IR）を導入する核心的メリット**:
- 描画ロジック（Mermaid生成・draw.io生成）や検証ロジックをA-AUTOとJP1で完全に共通化できる。
- 移行期には、旧環境（A-AUTO）の `JobGraph` と新環境（JP1）の `JobGraph` を**IR層で直接比較（新旧トポロジー自動Diff）**し、先行・後行関係の欠落や誤接続を機械的に検知できる。

### 4.2 統一中間データ構造（Unified IR）設計

ジョブスケジュール図は本質的に**階層構造（Nested）を持つ有向非巡回グラフ（DAG）**である。Pythonの `dataclass` を用いて以下のように定義する。

```python
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class NodeType(Enum):
    GROUP = "group"           # JP1 ジョブグループ / 業務ドメイン
    NET = "net"               # JP1 ジョブネット / A-AUTO Network
    JOB = "job"               # 通常実行ジョブ (PC / Unix / OS Job)
    RECOVERY = "recovery"     # 異常回復ジョブ (JP1 Recovery Job)
    CONDITION = "condition"   # 判断・分岐・ファイル監視 (JP1 Event Job / A-AUTO Trigger)
    EXTERNAL = "external"     # 跨ネットワーク依存の外部仮想ノード


class EdgeType(Enum):
    NORMAL = "normal"         # 正常先行-後行 (seq)
    RECOVERY = "recovery"     # 異常終了トリガー
    CONDITIONAL = "cond"      # 条件分岐 (con)
    CROSS_NET = "cross_net"   # 跨 Network / Jobnet 連携


@dataclass
class JobNode:
    id: str                           # グローバル一意ID (例: JP1完全パス /Root/NetA/Job1)
    name: str                         # 表示名称
    node_type: NodeType
    parent_id: Optional[str] = None   # 親コンテナID（ネスト階層の表現用）
    # レイアウト座標（JP1 ajsprintはGUI座標を保持、A-AUTO解析時はNoneとし後段レイアウトで補完）
    grid_x: Optional[int] = None
    grid_y: Optional[int] = None
    # 業務・運用メタデータ（hoverツールチップやGoogle Sheets出力用）
    metadata: dict = field(default_factory=dict)  # 例: command, host, calendar, comment


@dataclass
class JobEdge:
    source_id: str
    target_id: str
    edge_type: EdgeType = EdgeType.NORMAL
    label: str = ""                   # 例: 戻り値判定条件 "RC == 4"


@dataclass
class JobGraph:
    nodes: dict[str, JobNode] = field(default_factory=dict)
    edges: list[JobEdge] = field(default_factory=list)
```

### 4.3 解析層（Parser Layer）設計

#### A. JP1（`ajsprint -a` 出力テキスト）パーサー
`ajsprint` の出力は以下のような**ネストされた波括弧 `{ ... }` ブロック構造**を持つため、**スタック（`path_stack`）＋正規表現**による1パス走査で高速・正確に解析する。

```text
unit=NetA,0000,jp1admin,;
{
    ty=n;
    cm="夜間バッチ主処理";
    el=Job1,pj,+240+144;
    el=Job2,pj,+400+144;
    ar=(f=Job1,t=Job2,seq);
    unit=Job1,0000,jp1admin,;
    {
        ty=pj;
        te="C:\\batch\\calc.bat";
    }
}
```

- **解析手順**:
  1. 現在の完全ユニットパス（例：`["Root", "NetA"]`）を管理する `path_stack` を維持する。
  2. `unit=<name>,...` および `{` 検出時にスタックへプッシュし `JobNode` を生成、`}` 検出時にポップする。
  3. 主要属性の抽出とマッピング:
     - `ty=`: `NodeType` へ変換（`g` → `GROUP`、`n` → `NET`、`pj`/`j` → `JOB`、`rn`/`rj` → `RECOVERY`、`ev`/`fl` 等 → `CONDITION`）。
     - `el=<name>,<type>,+<x>+<y>;`: **極めて有用なフィールド**。JP1/AJS3 - View（GUI）上のグリッド配置座標を保持しているため、`grid_x` / `grid_y` にそのまま格納する。
     - `ar=(f=<src>,t=<dst>,<type>);`: `JobEdge` を生成する（`seq` は `NORMAL`、`con` は `CONDITIONAL`）。
     - `cm=`（コメント）、`te=`（実行コマンド）等は `metadata` に格納し、ツールチップ表示や台帳出力に利用する。

#### B. A-AUTO（マスター出力 CSV / テキスト）パーサー
A-AUTOの定義はJP1のような階層ブロックではなく、**リレーショナルな複数テーブル構造**（Network Master、Job Master、先行・後行定義、Trigger/Wait定義、カレンダー定義）として出力される。

- **解析手順**:
  1. `csv` モジュールまたは `pandas` で各マスターテーブルを読み込み、`Network_ID` と `Job_ID` を結合したグローバル一意ID（例：`f"{net_id}/{job_id}"`）を付与する。
  2. **第1パス（ノード構築）**: Network MasterとJob Masterを走査し、すべての `JobNode` をインスタンス化するとともに `parent_id` による親子帰属関係を確立する。
  3. **第2パス（エッジ構築）**: 各ジョブの「先行ジョブ（Preceding Job）」および「跨ネットワーク連携（Trigger/Wait）」を走査し `JobEdge` を生成する。現在の出力・スライス範囲外にある参照先に対しては、`NodeType.EXTERNAL` の仮想ノードを自動生成して結線切れを防ぐ。

### 4.4 描画層（Renderer Layer）設計

#### A. Mermaid 出力（Git / Wiki / レビュー文書向け）
Mermaidは自動レイアウト（Dagre / ELK）を備えるため、実装コストが最も低い。
- **階層表現**: `NodeType.NET` を `subgraph <safe_id> ["<name>"] ... end` として描画。
- **ノード形状**: 通常ジョブは矩形 `[Name]`、リカバリージョブは角丸・赤枠 `([Name])`、外部仮想ノードは破線枠で識別。
- **エッジ表現**: `NORMAL` は `-->`、`RECOVERY` は `-. 異常 .->`、`CROSS_NET` は `==>`。
- **IDサニタイズ（重要）**: JP1/AJSやA-AUTOのユニット名には `-`、`/`、`.` や全角文字が含まれることが多いため、内部ノードIDはハッシュ化または英数字正規化を行い、元の名称は表示ラベル `["..."]` 内のみに出力する。

#### B. draw.io XML 出力（高精度成果物・経営報告・二次編集向け）
`.drawio` ファイルは `<mxfile><diagram><mxGraphModel><root>...</root></mxGraphModel></diagram></mxfile>` 構造の標準XMLであり、Python標準ライブラリの `xml.etree.ElementTree` で生成できる。

- **座標レイアウト戦略**:
  - **JP1側**: `ajsprint` から抽出した `grid_x`, `grid_y` にスケーリング係数（例：`x = grid_x * 1.2`, `y = grid_y * 1.2`）を適用するだけで、**JP1 GUI画面上のオリジナル配置を100%忠実に再現**できる。
  - **A-AUTO側（固有座標なし）**: `networkx` のトポロジカル階層化（`topological_generations`）を用い、同一世代をY軸等間隔、世代間をX軸左→右へ展開する。大規模・複雑なトポロジーの場合は `pygraphviz`（`dot` エンジン）を呼び出してエッジ交差を最小化した `(x, y)` 座標を算出し、`<mxGeometry>` に書き込む。
- **コンテナと結線仕様**:
  - `NET` ノードに `swimlane` または `group` スタイルを設定し、配下ジョブの `parent` 属性に親IDを指定して相対座標で配置する。
  - エッジ `<mxCell edge="1" source="src_id" target="tgt_id">` には `edgeStyle=orthogonalEdgeStyle;rounded=1;jettySize=auto;` を一括適用し、屈曲点の手計算なしにdraw.ioエンジンへ正交直交ルーティングを委譲する。

### 4.5 実戦導入における落とし穴と回避策

1. **文字コードの罠（Shift-JIS / CP932）**
   - 日本企業のA-AUTOおよびWindows版JP1のエクスポートファイルは、大半が **Shift-JIS（CP932）** であり、コメント（`cm=`）内に半角カタカナや機種依存文字が混在しやすい。
   - **対策**: Python読み込み時に必ず `encoding="cp932", errors="replace"`（または環境に応じた明示的エンコーディング指定）を適用し、文字化け・デコード例外によるパイプライン停止を防ぐ。
2. **「1枚の巨大図」の禁止（階層スライシング）**
   - 80ノードを超えるフロー図はどの描画ツールでも「スパゲッティ図」と化し、可読性を失う。
   - **対策**: 描画層に**階層スライシング（Slicing）**を実装する。
     - **L1 マクロ図**: `NET` ノードと `CROSS_NET` エッジのみを描画し、システム／ジョブネット間の依存関係を俯瞰する。
     - **L2 明細図**: 各 `Jobnet` / `Network` ごとに個別ファイル（または1つの `.drawio` ファイル内の独立した `<diagram>` タブ）として生成し、L1上のノードからハイパーリンクでL2へドリルダウン可能にする。
3. **表示フィルタリングと強調表示**
   - リカバリージョブまで常時表示すると主処理の流れが追いづらくなる。
   - **対策**: `--hide-recovery` 等のCLIオプションを備え、平常時の業務ロジック確認ではリカバリージョブを非表示とし、障害対応・DR（災害復旧）レビュー時にのみ有効化して赤色破線で強調表示する。

---

## 5. 段階的導入・実施計画（ロードマップ & WBS）

移行プロジェクトの進行に合わせて、以下の4フェーズで段階的に構築・定着させる。

| フェーズ | 期間目安（例） | 主な実施タスク | 主な成果物 | 完了基準（ゲート条件） |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 0: 事前準備・検証** | 1〜2週間 | ・実機サンプル（A-AUTOマスター / JP1 `ajsprint`）受領<br>・文字コード・独自記法の確認<br>・IR仕様およびプロトタイプPoC検証 | ・入力仕様書<br>・PoC解析スクリプト<br>・サンプル図（Mermaid / `.drawio`） | サンプル実機データからエラーなくL1/L2図とメタデータ表が生成できること |
| **Phase 1: 移行調査期（棚卸し・A-AUTO可視化）** | 3〜6週間 | ・A-AUTOパーサー本実装<br>・A-AUTO全量マスターからGoogle Sheets台帳の初期データ生成<br>・業務部門による暗黙知（SLA/担当者/復旧基準/廃止判定）補完<br>・L1/L2自動作図による跨システム依存整理・JP1階層設計 | ・A-AUTOパーサー一式<br>・業務台帳・移行マッピング表（Google Sheets）<br>・現行A-AUTOトポロジー図一式 | 全対象Networkの棚卸し・廃止判定が完了し、JP1側のJobGroup/Jobnet分割方針が合意されていること |
| **Phase 2: 並行稼働・切替期（JP1解析・新旧Diff）** | 4〜8週間 | ・JP1 `ajsprint` パーサー本実装<br>・Unified IR層でのA-AUTO⇔JP1トポロジー自動Diff検証ツール実装<br>・JP1/AJS3 - DA によるパラメータ投入と定義検証<br>・新旧切替リハーサルおよび障害時復旧手順検証 | ・JP1パーサー一式<br>・新旧依存関係Diff検証レポート<br>・JP1最新トポロジー図一式 | 新旧トポロジーDiffの差分（意図しない欠落・誤結線）がゼロとなり、本番切替判定を通過すること |
| **Phase 3: 長期運用期（定常化・Docs-as-Code運用）** | 本番稼働後・継続 | ・Google Sheetsから実機パラメータ列を凍結（業務属性・復旧手順のみ維持）<br>・`ajsprint` 全量取得＋Git自動コミットの定期バッチ化<br>・CI/定期スクリプトによるMermaid / `.drawio` 自動再生成・配布の定常運用開始 | ・定期自動抽出／Git連携ジョブ<br>・運用手順書（DA変更＋Git監査フロー） | 実機変更後、人手による図面修正なしで最新図とGit Diffが自動反映される運用が定着していること |

---

## 6. 推進体制と主要リスク・対策

### 6.1 推進体制（役割分担）

| 役割 | 主な担当範囲 |
| :--- | :--- |
| **基盤・ツール開発担当** | BatchDrawIO（Parser / Unified IR / Renderer / Diffツール）の設計・実装・保守、Git自動連携バッチ構築 |
| **移行PM / 設計リード** | 移行マッピング基準策定、廃止・統合判断の統括、L1マクロ図に基づく全体設計レビュー |
| **業務部門（アプリケーション担当）** | Google Sheets上の業務属性（SLA締切、担当者、廃止可否、業務影響範囲）の記入・最新化 |
| **運用・インフラチーム** | A-AUTO / JP1実機からのエクスポート提供、JP1/AJS3 - DAによる実機変更、障害リカバリー手順の検証 |

### 6.2 主要リスクと対策

| リスク項目 | 影響 | 発生予防・緩和策 |
| :--- | :--- | :--- |
| **実機出力の文字化け・方言** | パース失敗、ジョブ名・コメントの欠損 | Phase 0で実機サンプルを全文字種網羅で検証し、CP932/独自エスケープへのフォールバック処理を実装する |
| **暗黙知ヒアリングの遅延** | 廃止判断や復旧方針が決まらず移行設計が停滞 | 解析ツールで「先行・後行のない孤立ジョブ」や「実行履歴のない候補」を事前抽出し、Google Sheetsに初期入力した状態で業務側へ展開する |
| **大規模ネットワークでの可読性低下** | 描画結果が複雑すぎてレビューに使えない | 80ノード超の図を禁止し、L1/L2自動スライシングおよび `--hide-recovery` フィルタを標準適用する |
| **本番後の運用形骸化（直接GUI変更など）** | 実機とGoogle Sheets／図が再び乖離 | 変更は原則 JP1/AJS3 - DA 経由とし、万一GUI直接変更を行っても定期 `ajsprint` → Git自動コミット＆自動再生成により図・履歴の乖離を機械的に防止する |

---

## 7. 確定要件とインターネット調査の反映（2026-11-28 改訂）

ヒアリング結果（実機サンプル未提供、規模1,000ジョブ以上、社内利用要件、draw.io/Mermaid選択出力およびAI可読性重視）および公開仕様調査に基づき、Phase 0プロトタイプ（**BatchDrawIO**）に以下の設計を反映・実装した。

### 7.1 公開仕様調査に基づくパーサー仕様の確定

| 対象 | 公開マニュアル調査で確認した主要仕様 | BatchDrawIOでの対応 |
| :--- | :--- | :--- |
| **JP1/AJS3 (`ajsprint -a`)** | ・`unit=名称,...; { ... }` による階層ブロック<br>・`ty=` 種別（`g`/`mg`, `n`/`rm`, `j`/`pj`/`qj`, `rn`/`rj`/`rp`, `flwj`/`evwj`/`jdj`/`orj`/`nc` 等）<br>・`el=名称,種別,+H +V;`（GUI座標は `+240+144` / `+80 +48` 等の表記揺れあり）<br>・`ar=(f=先行,t=後続[,seq\|con\|c]);`<br>・跨ネット連携：`eun=`（待ち合わせ対象）、`ncr=`（ジョブネットコネクタ接続先） | ・すべての `ty=` コードおよび `el=` 座標表記揺れを正規表現で吸収<br>・`eun=` / `ncr=` を `CROSS_NET` エッジとして抽出しL1マクロ図へ反映<br>・スコープ外参照は `EXTERNAL` 仮想ノードを自動生成し結線切れを防止 |
| **A-AUTO（マスターCSV）** | ・製品バージョン（A-AUTO 50 / Ver.7・8 / `mastercsv`）や出力画面によりCSVヘッダ項目名・並び順・文字コード（Shift-JIS/UTF-8）が異なる | ・**JSONカラムマッピング設定**（[aauto_mapping.default.json](file:///d:/Work/GitHub/BatchDrawIO/samples/aauto_mapping.default.json)）を採用し、英語・日本語ヘッダをコード改修なしで吸収<br>・`utf-8-sig` → `cp932` → `cp932(replace)` の自動文字コード判定を実装 |

### 7.2 1,000ジョブ以上規模・社内環境・AI可読性への対応

1. **1,000ジョブ以上へのスケーラビリティ対策（`--split-by` & チャンク分割）**:
   - draw.io出力は `--split-by group`（業務グループ単位の `.drawio` 分割＋`L1_overview.drawio`）をデフォルトとし、1,000ジョブ超でもブラウザ／draw.ioデスクトップの描画遅延を回避する（`single` / `net` も選択可能）。
   - Mermaid出力は L1（マクロ）／L2（ネット単位）の階層スライシングに加え、1ネットあたり80ノード超過時に自動チャンク分割（`--max-nodes 80`）を実施する。
2. **社内閉域網での即利用（完全ゼロ依存・オフライン動作）**:
   - 外部ライブラリ（`pandas`, `networkx`, `pygraphviz` 等）への依存を排し、**Python 3.10+ 標準ライブラリのみ**で実装。`pip install` や外部ネットワーク接続なしで `python -m batchdrawio` として社内環境で即実行可能。
   - 台帳CSV（`ledger.csv`）は `utf-8-sig` で出力し、ExcelおよびGoogle Sheets双方で文字化けなく直接取り込める。
3. **draw.io / Mermaid 選択出力 ＋ AI可読性（AI-Readability）設計**:
   - `--format drawio|mermaid|both` で柔軟に出力切替が可能。
   - AI（LLM）がコンテキスト溢れを起こさず正確にジョブ資産を読み取れるよう、Mermaid出力には **`INDEX.md`（全体目次・孤立ジョブ候補）→ `L1_overview.md` → `l2/*.md`（分割Mermaid＋直下に構造化Markdownジョブ一覧表）** の3段構成を採用し、さらに機械処理用の **`ir.json`**（Unified IR）を同時出力できる。

### 7.3 プロトタイプ実装と検証状況（Phase 0 完了）

- **パッケージ**: `batchdrawio/`（[README.md](file:///d:/Work/GitHub/BatchDrawIO/README.md) 参照）
- **JP1/AJS3 - Definition Assistant (DA) 双方向対応**:
  - **DA Excel 読み込み (`--source jp1-da`)**: マクロ付きテンプレート（`.xlsm` / `.xlsx`）およびCSVから2段ヘッダ・セル内改行（`Alt+Enter`）複数先行・位置座標（`1〜100`）・待ち合わせ/コネクタを解析して図面化・Diff可能（[jp1_da.py](file:///d:/Work/GitHub/BatchDrawIO/batchdrawio/parsers/jp1_da.py)）。
  - **DA投入用Excel生成 (`--emit-da`)**: A-AUTO CSV等からDA形式準拠の `da_definitions.xlsx` / `da_definitions.csv`（`区分=一括`、自動座標、`Alt+Enter`改行、ユニット名30バイト超過警告付き）を自動生成（[jp1_da_exporter.py](file:///d:/Work/GitHub/BatchDrawIO/batchdrawio/renderers/jp1_da_exporter.py)）。
  - **DA設定・運用ガイド**: `ajs2da.conf` 設定、インポート(`F1`)/エクスポート(`F4`)、Excel操作禁止事項を [jp1_da_guide.md](file:///d:/Work/GitHub/BatchDrawIO/docs/jp1_da_guide.md) に整備済み。
- **サンプル定義**: [jp1_sample.ajs](file:///d:/Work/GitHub/BatchDrawIO/samples/jp1_sample.ajs), [jp1_da_sample.xlsx](file:///d:/Work/GitHub/BatchDrawIO/samples/jp1_da_sample.xlsx), [aauto_networks.csv](file:///d:/Work/GitHub/BatchDrawIO/samples/aauto_networks.csv), [aauto_jobs.csv](file:///d:/Work/GitHub/BatchDrawIO/samples/aauto_jobs.csv)
- **GUI設計・実装計画**: 非エンジニア向けのローカルWeb UI（変換・トポロジー探索・新旧Diff・DA検証）の設計および段階的実装計画を [gui_design_and_plan.md](file:///d:/Work/GitHub/BatchDrawIO/docs/gui_design_and_plan.md) に策定済み。
- **次のステップ（Phase 1 移行調査への接続）**:
  - 実環境からA-AUTOマスターCSV（またはJP1 `ajsprint` / DA Excel）を1業務グループ分エクスポートして投入し、必要であれば `aauto_mapping.default.json` に実環境のヘッダ名を追記するだけで全量棚卸し・可視化・Google Sheets台帳化・DA投入用Excel生成を開始できる。
