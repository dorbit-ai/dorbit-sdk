# Managed Runs APIリファレンス

Dorbit Compute SDK 0.2.0a2 · Python 3.11+ · HTTP API 0.7.0 · dev · [English](MANAGED_RUNS_REFERENCE.md)

Dorbit devにGPU実行を依頼し、後からUUIDで結果を取得するPython SDKの仕様です。対象は `Client.runs`、`Run`、SSHの `Node` です。直接のGPU契約と推論エンドポイントは別APIです。

[接続と認証](#client) · [見積もりと実行依頼](#submit) · [共通引数 · preview と submit](#parameters) · [コマンドと予算](#job) · [配置と並列度](#placement) · [ファイルと実行環境](#environment) · [出力と保存期間](#artifacts) · [状態確認・停止・削除](#control) · [ログとSSHデバッグ](#logs) · [ファイルとチェックポイントの取得](#files) · [見積もり · runs.preview()](#quote) · [状態と実績 · run.status() と run.wait()](#receipt) · [復旧とエラー](#recovery) · [HTTPエンドポイント](#http)

<a id="client"></a>

## 接続と認証

Dorbitとデータを配置するGPUホストはファイルを読めます。試用には合成データを使い、キーをソース、イメージ、コマンド、ログに含めないでください。

```python
import os
from dorbit import Client

client = Client("https://dev.dorbit.ai/api", os.environ["DORBIT_API_KEY"])
runs = client.runs
```

<a id="fn-client"></a>

### `Client`

```text
Client(url: str, api_key: str, *, timeout: float = 30)
```

**戻り値** `Client`

`https://dev.dorbit.ai/api` と `leases` 権限のキーを指定。末尾の `/compute/v1` は必要に応じて自動で付く。`timeout` はHTTP通信用の正の秒数。`client.runs` は `Runs` オブジェクト。

<a id="fn-client-from_env"></a>

### `Client.from_env`

```text
Client.from_env()
```

**戻り値** `Client`

必須の `DORBIT_API_KEY` と `DORBIT_COMPUTE_URL` を読む。URLの既定値は `https://dorbit.ai/api`。**試用時はdevのURLを明示する。** キー未設定時は `KeyError`。

<a id="submit"></a>

## 見積もりと実行依頼

次の呼び出しは見積もりだけを取得します。実行見込みと予算の3引数は、シグネチャの `**options` に含まれる必須項目です。

```python
quote = runs.preview(
    command=["python", "-m", "torch.utils.collect_env"],
    image="dorbitai/run-base:pytorch-2.8.0-cu128-r1",
    expected_seconds=300,
    max_hourly_usd="1.50",
    max_total_usd="0.80",
)
```

<a id="fn-runs-preview_files"></a>

### `runs.preview_files`

```text
runs.preview_files(project, *, inputs=None)
```

**戻り値** `dict`

ローカルのみ。除外規則と安全チェック適用後のパスを `included` と `excluded` に分けてソートして返す。除外ディレクトリは中を列挙しない。送信前に確認する。ルートのシンボリックリンクや重複パスは `ValueError`。

<a id="fn-runs-preview"></a>

### `runs.preview`

```text
runs.preview(
    command=None, *, commands=None, inputs=None, project=None, image=None,
    setup=None, requirements=None, env=None, debug_seconds=None,
    checkpoint_output=None, checkpoint_retention_seconds=None, name=None,
    **options
)
```

**戻り値** `dict`

無料。コマンド、`env`、入力名、サイズ、SHA-256を送信。ファイル本体、`secrets`、`registry_auth` は送らない。予算が1契約分に足りないと `DorbitError`（400、`no_affordable_plan`）が発生する場合がある。成功応答でも `admission_blocker` を確認する。[引数](#parameters)と[見積もりの項目](#quote)を参照。

<a id="fn-runs-submit"></a>

### `runs.submit`

```text
runs.submit(
    command=None, *, commands=None, inputs=None, run_id=None, project=None,
    image=None, setup=None, requirements=None, env=None, debug_seconds=None,
    checkpoint_output=None, checkpoint_retention_seconds=None, name=None,
    **options
)
```

**戻り値** `Run`

**有料実行を許可する。** 入力を転送し、受付後（HTTP 202）にハンドルを返す。クライアント終了後もサーバーで続行する。`run.id` を保存し、通信断時は[元のIDで確認](#recovery)する。[引数](#parameters)を参照。

<a id="fn-runs-get"></a>

### `runs.get`

```text
runs.get(run_id)
```

**戻り値** `Run`

UUIDまたはその文字列から手元でハンドルを作る。不正なUUIDは `ValueError`。実在と所有権は `run.status()` で確認。

<a id="fn-runs-list"></a>

### `runs.list`

```text
runs.list()
```

**戻り値** `list[dict]`

自分のアカウントのRunを作成日時の新しい順に返す。一覧は `items=[]`。詳細は `runs.get(row["id"]).status()` で取得。

<a id="parameters"></a>

## 共通引数 · preview と submit

`command` か `commands` に加えて `expected_seconds`、`max_hourly_usd`、`max_total_usd` が必須です。位置引数にできるのは `command` だけです。オプションは `max_parallel=1` のように直接キーワードで指定します。`run_id` は `submit` 専用です。表にはサーバー側の既定値も含みます。

**2種類の並列度**　`max_parallel=1, max_launch_width=3` の場合、独立ジョブは1件ずつ実行します。新規契約の際にはVastで最大3台を同時に試し、採用した1台でそのジョブを実行します。

<a id="job"></a>

## コマンドと予算

| 引数 | 型 | 既定値 | 動作・制約 |
| --- | --- | --- | --- |
| `command` | `str / list[str] / tuple` | — | 単一コマンド。引数をそのまま渡すには配列を使う。文字列は `sh -ec` で解釈するため信頼できるものに限る。`commands` とどちらか一方が必須。 |
| `commands` | `list / tuple` | — | 上記形式のコマンドを1〜8件。各argvは1〜128要素、各文字列は8,192文字まででNUL不可。実行ファイル名は空にできない。 |
| `expected_seconds` | `int` | **必須** | 各ジョブの実行見込みを1〜86,400秒で指定。実際に確保する時間はセットアップも含めて見積もりの `lease_ttl_seconds` を確認する。 |
| `max_hourly_usd` | `str` | **必須** | 1契約あたりの時間単価の上限。例は `"1.50"`。複数GPUをまとめて借りる場合は合計単価で指定。 |
| `max_total_usd` | `str` | **必須** | 全ジョブを含むRun全体の上限。両方のUSD値は整数部6桁、小数部2桁までの正の十進文字列。予約額も収まるように指定。 |
| `run_id` | `UUID / str` | `uuid4()` | `submit` 専用。送信前にUUIDを保存。送信中断の再試行は同じID、同じ入力、同じ引数で行う。別IDでは新たに課金され得る。 |
| `name` | `str` | `None` | 表示名。1〜128文字で制御文字、空白だけの名前は不可。再送の識別には使われない。 |

<a id="placement"></a>

## 配置と並列度

| 引数 | 型 | 既定値 | 動作・制約 |
| --- | --- | --- | --- |
| `max_parallel` | `int` | `3` | このRunで同時に処理する独立ジョブの上限を1〜3で指定。予算で減る場合あり。1では条件が合えば同じ契約とセットアップを順に再利用できる。別Runの実行環境は引き継げない。 |
| `max_launch_width` | `int` | `None` | 新規契約1件あたり、Vastで同時に起動を試す候補数の上限。1〜3で、サーバー上限も適用。省略時はサーバー設定に従う。1でも失敗後に別候補を順次試せる。 |
| `gpu_count` | `int` | `1` | 1台に確保するGPU数は1〜8。1では各コマンドが独立ジョブ。N枚なら全GPUを使うコマンド1件またはGPUごとに計N件。セットアップと作業場所を共有するため出力名を分ける。 |
| `startup_premium_pct` | `int / "fastest"` | 自動 | 安い候補の見積額を基準に、早い起動のため許容する割増率は0〜1,000%。300秒以下なら70、それ以外は5。`"fastest"` は相対上限を外す。金額上限は有効。 |
| `require_full_probe` | `bool / "consecutive"` | 自動 | 通常検査に合格した機体に限定。`"consecutive"` は連続合格を要求。`clouds=["vast"]` のときだけ既定で `True`、それ以外は `False`。 |
| `clouds` | `list[str]` | `[]` | `vast`、`runpod`、`lambda` から最大3件。空の絞り込み条件は利用可能な在庫から選択を任せる。 |
| `models` | `list[str]` | `[]` | 正規のGPU識別子を重複なしで最大32件。例は `RTX5090_PCIE_32GB`。 |
| `countries` | `list[str]` | `[]` | 英大文字2文字の国コードを最大64件。例は `US`。 |
| `regions` | `list[str]` | `[]` | プロバイダーのリージョン名を最大64件。 |
| `min_vram_gib` | `int` | `1` | GPUごとの最低メモリ。1〜4,096 GiB。 |
| `min_disk_gib` | `int` | `0` | 必要なディスク容量の下限。0〜65,536 GiB。 |

<a id="environment"></a>

## ファイルと実行環境

| 引数 | 型 | 既定値 | 動作・制約 |
| --- | --- | --- | --- |
| `project` | `str / Path` | `None` | ローカルのプロジェクトディレクトリ。`inputs` 込みで128ファイル、320 MiBまで。同じアカウントの同一ファイルは精算開始から最大24時間、再送を省ける。新しいホストへの配置は必要。 |
| `inputs` | `dict[str, bytes]` | `None` | 相対パスからバイト列への辞書。`project` なしなら128ファイル、64 MiBまで。プロジェクト内のパスと重複・親子関係を作らない。 |
| `image` | `str` | `None` | Docker HubまたはGHCRの公開タグ。例は `dorbitai/run-base:pytorch-2.8.0-cu128-r1`。見積もり時と送信時に個別に解決。`runtime_image` と併用不可。 |
| `runtime_image` | `str` | `None` | リポジトリ名に `@sha256:` と小文字の16進64桁を付けて固定。DorbitのSSHサービスが動くLinux/amd64イメージを使う。 |
| `requirements` | `str` | `None` | 送信する依存ファイルの相対パス。`python -m pip install -r FILE` を実行。`requirements`、`setup`、`setup_command` はいずれか1つまで。 |
| `setup` | `str / list[str] / tuple` | `None` | 学習前に同じ契約内の別プロセスで実行。形式は `command` と同じ。共通の環境変数は `env` に指定。 |
| `setup_command` | `list[str]` | `[]` | セットアップの引数配列を直接指定。最大128要素。 |
| `env` | `dict[str, str]` | `None` | 公開可能な設定を32組まで。見積もり時にも送信。名前は `[A-Za-z_][A-Za-z0-9_]{0,63}`。`DORBIT_*`、`CUDA_VISIBLE_DEVICES`、認証情報用の名前や接尾辞は使えない。値はNULなしのUTF-8で4,096バイトまで。 |
| `secrets` | `dict[str, str]` | `{}` | 最大16件。名前は `[A-Z][A-Z0-9_]{0,63}_(TOKEN\|SECRET\|PASSWORD\|KEY)`。値はNULなしのUTF-8で1〜4,096バイト。指定時はログ取得とSSHが無効。 |
| `registry_auth` | `dict[str, str]` | `None` | イメージ取得用の `username` と `password`。固定イメージと、対象リポジトリに限定した短期の読み取りトークンを推奨。起動候補はすべてイメージを読める。ログ取得とSSHは無効。 |
| `debug_seconds` | `int` | 無効 | 1〜600秒。認証情報のない単一コマンド・単一GPUのみ。実行中のSSHと、失敗後の**追加課金される調査時間**を有効化。成功時は通常どおり解放。 |

`.gitignore`、`.dorbitignore` と組み込みの除外規則が適用されます。`preview_files` で対象を確認してください。パスは英数字と `._+/-` を使った256文字以内の相対パスで、空の要素、`.`、`..` を含めません。

<a id="artifacts"></a>

## 出力と保存期間

| 引数 | 型 | 既定値 | 動作・制約 |
| --- | --- | --- | --- |
| `outputs` | `list[str]` | `[]` | 相対パスを最大64件。ディレクトリは末尾に `/`。通常出力はジョブごとに512ファイル、合計16 MiBまで。パスの重なりは不可。残り容量を超えるファイルは回収されず、指定出力が欠けると終了コード0でも成功扱いにならない。`items[].missing_outputs` を確認。 |
| `checkpoint` | `str` | `None` | 定期保存ファイルは4 MiBまで。アトミックに置き換える。約5秒おきに取得を試みる。再開には保存済みバイト列を明示的に渡す。 |
| `checkpoint_output` | `str` | `None` | 終了時に回収を試みる独立した1ファイル。ジョブごとに512 MiBまで、独立ジョブは最大4件。`outputs` の対象外に置く。 |
| `checkpoint_retention_seconds` | `int` | `86400` | 精算開始から86,400〜604,800秒。`checkpoint_output` 指定時のみ。通常出力と定期保存の期間は24時間のまま。 |

<a id="control"></a>

## 状態確認・停止・削除

<a id="fn-run-status"></a>

### `run.status`

```text
run.status()
```

**戻り値** `dict`

`run.id`（UUID）の[状態と実績](#receipt)を1回取得。進行に応じて項目が増える。存在しないRunでは `DorbitError` が発生し、コードは `run_not_found`。

<a id="fn-run-wait"></a>

### `run.wait`

```text
run.wait(*, timeout=None, interval=3)
```

**戻り値** `dict`

`completed`、`failed`、`cancelled` まで照会。正常に戻っても `state` を確認。`interval` は正の秒数、`timeout` は0以上の秒数か省略。`TimeoutError` は手元の待機だけを終了する。タイムアウト未指定では一時的な照会失敗が5回続くと最後の `DorbitError` または `httpx.TransportError` が発生。指定時は期限まで再試行する。一時的でないHTTPエラーは即時に例外となる。

<a id="fn-run-cancel"></a>

### `run.cancel`

```text
run.cancel()
```

**戻り値** `dict`

停止を要求する（HTTP 202）。ファイル回収が中断することがある。課金停止の確認には終了状態まで待ち、`cleanup` と `billing` を確認する。

<a id="fn-run-retire"></a>

### `run.retire`

```text
run.retire()
```

**戻り値** `dict`

**取り消し不可。** 精算後に状態と保存済み出力を削除し、IDを永久に使用済みにする。`id` と `state="retired"` を返す。実行中は `DorbitError` が発生し、コードは `run_active`。先に必要なファイルを保存する。

<a id="logs"></a>

## ログとSSHデバッグ

`index` は独立ジョブ、`task` はその中のコマンドを0から数えます。2件目のログは、独立ジョブなら `run.logs(1)`、同じ複数GPU機で同時実行したコマンドなら `run.logs(0, task=1)` です。

<a id="fn-run-logs"></a>

### `run.logs`

```text
run.logs(index=0, *, stream='stdout', task=0)
```

**戻り値** `str`

`stdout` または `stderr` のUTF-8文字列。セットアップは `task=-1`。各ストリームの先頭256 KiBまでを保存。切り詰め時や最終ログを取得できない場合は `RuntimeWarning` で警告。通常の警告設定では保存できた文字列を返す。末尾はジョブの `log_tail` を確認。認証情報付きでは取得不可。

<a id="fn-run-follow_logs"></a>

### `run.follow_logs`

```text
run.follow_logs(index=0, *, stream='stdout', task=0, interval=2, timeout=None)
```

**戻り値** `Iterator[str]`

先頭から新しい文字列を順次返し、ストリーム終了で停止。行の途中で分割されることがある。制限は `logs`、ポーリング条件は `wait` と同じ。精算は別途確認する。

<a id="fn-run-connect"></a>

### `run.connect`

```text
run.connect()
```

**戻り値** `ContextManager[Node]`

デバッグを有効にした実行中または失敗後の調査時間内に `with run.connect() as node:` で接続。毎回メモリ上で鍵を作り短期証明書を使用。個人の公開鍵登録は不要。切断してもRunは継続。

<a id="fn-node-run"></a>

### `node.run`

```text
node.run(
    argv: Sequence[str], *, input: bytes = b'', check: bool = True, timeout:
    float | None = None
)
```

**戻り値** `CompletedProcess[str]`

SSHで引数配列を実行。`stdout`、`stderr`、`returncode` を参照。`check=True` で終了コードが非ゼロなら `CalledProcessError`。時間切れで `TimeoutExpired` が発生し得る。

<a id="fn-node-shell"></a>

### `node.shell`

```text
node.shell()
```

**戻り値** `int`

POSIX端末で対話シェルを開き終了コードを返す。ノートブックでは `node.run` を使う。

<a id="fn-node-upload"></a>

### `node.upload`

```text
node.upload(local_path: str | Path, remote_path: str)
```

**戻り値** `None`

SSH接続中のノードにローカルファイルを転送。

<a id="fn-node-download"></a>

### `node.download`

```text
node.download(remote_path: str, local_path: str | Path)
```

**戻り値** `None`

接続中にノード上のファイルを手元にコピー。切断後は別途、保存済みの管理対象出力を取得できる。

<a id="files"></a>

## ファイルとチェックポイントの取得

<a id="fn-run-outputs"></a>

### `run.outputs`

```text
run.outputs(index=0)
```

**戻り値** `dict[str, bytes]`

通常出力を検証して相対パスごとのバイト列で返す。最終チェックポイントは含まない。保存済み出力がない場合や検証失敗時は `ValueError` が発生し得る。

<a id="fn-run-download"></a>

### `run.download`

```text
run.download(name, target, *, index=0)
```

**戻り値** `Path`

相対名を指定して1ファイルを取得。最終チェックポイントも指定可能。同じ保存先で再開できる。SHA-256検証後に既存ファイルをアトミックに置換。信頼できる既存の親ディレクトリを使う。

<a id="fn-run-download_outputs"></a>

### `run.download_outputs`

```text
run.download_outputs(target, *, index=0)
```

**戻り値** `Path`

通常出力を検証後、新規ディレクトリにまとめて保存。親ディレクトリは事前に作成する。保存先が存在すると `FileExistsError`。

<a id="fn-run-checkpoint"></a>

### `run.checkpoint`

```text
run.checkpoint(index=0)
```

**戻り値** `bytes`

直近の完全な定期保存を取得。学習の進行より遅れる場合がある。保存済みのものがなければ `DorbitError` が発生し、コードは `output_not_found`。

<a id="fn-run-download_checkpoint"></a>

### `run.download_checkpoint`

```text
run.download_checkpoint(target, *, index=0)
```

**戻り値** `Path`

`checkpoint_output` を4 MiB単位で検証して取得。再開と置換は `download` と同じ。最終ファイルの情報がない場合は `ValueError`。

<a id="quote"></a>

## 見積もり · runs.preview()

| 項目 | 読み方・対処 |
| --- | --- |
| `quoted_at` `valid_until` `binding` | 時刻はUnix秒。見積もりの有効期間は30秒で拘束力はなく、契約時に再確認。 |
| `compatible` `admission_blocker` `wait_reason` | 条件に合う在庫と受付・待機の理由。この時点で在庫の確保は行わない。 |
| `inventory_complete` `unchecked` | 在庫確認の網羅性と未確認項目。未完了なら候補なしと断定できない。 |
| `choices` `resolved_image` | 候補別の提供元、型番、時間単価、検査結果、イメージの利用履歴、見積額など。解決したイメージのダイジェストは送信時の固定に使える。 |
| `estimated_total_usd` `initial_hold_usd` | 先頭候補を全ジョブで新規利用した場合の概算。取得できなければ `None`。初回予約額は最初の契約分。確定額は `charged_usd`。 |
| `full_parallel_hold_usd` `all_fresh_hold_usd` | 希望の並列数に必要な予約額と、全ジョブを個別に新規契約した場合の予約額。 |
| `command_count` `jobs` `gpu_count` | コマンド数、独立ジョブ数、1台あたりのGPU数。複数GPU機で共有するコマンド群は1ジョブ。 |
| `max_parallel` `budget_parallelism` `budget_limited` | ジョブ数で制限した並列上限、同時に予算内で新規契約できる数、予算による制限の有無。 |
| `launch_width` `lease_ttl_seconds` `reuse_estimate` | 新規契約の同時起動候補数、契約秒数、再利用の見込み。`possible` でも直前の成功と契約残時間が必要。 |
| `retry_scope` `recovery_pricing` `startup_price_basis` | 失敗した機体を除くと、残る候補の最低価格が上がることがある。指定した金額の上限は維持。 |

<a id="receipt"></a>

## 状態と実績 · run.status() と run.wait()

| 項目 | 読み方・対処 |
| --- | --- |
| `id` `state` `action` `reason` | UUID文字列、状態、推奨する対応、理由（任意）。再実行前は[復旧方法](#recovery)を確認。 |
| `billing` `cleanup` `charged_usd` | 課金状態は `not_started`、`potentially_billable`、`settled`。終了状態、`cleanup="confirmed"`、`billing="settled"` を確認してから最終費用を見る。 |
| `items` | ジョブ別の詳細。`index` は0始まり。複数GPU共有ジョブは0。任意項目は処理が進むまで、または最後まで存在しないことがある。 |
| `items[].choice` `items[].launch_width` `items[].retries` | 採用した候補と検査履歴、起動候補数（再利用なら0）、復旧回数。`recent_image_hint` は過去の利用を示し、キャッシュの有無は未確認。 |
| `items[].scheduling` `items[].warm` `items[].shared_setup_reused` | 配置の判断、契約の再利用、セットアップの実際の再利用をそれぞれ確認。 |
| `reused_input_bytes` `items[].stage_seconds` | クライアントからDorbitへの再送を省けたバイト数と、GPU側のデータ配置にかかった秒数。 |
| `items[].ready_seconds` `items[].first_step_upper_seconds` `items[].first_step_done_upper_seconds` | 準備完了までの秒数と、最初の学習ステップの開始・終了までの上限秒数（計測時のみ）。学習開始の判定にはステップの値を使う。 |
| `items[].setup_exit_code` `items[].exit_code` `items[].failure_stage` `items[].missing_outputs` | セットアップとコマンドの終了コード、失敗箇所、未回収の出力を個別に確認。失敗してもファイルが残ることがある。 |
| `logs_enabled` `workdir` `setup_workdir` `debug_until` | ログの可否、SSHホームからの相対作業パス、失敗後の調査期限（該当時、Unix秒）。 |
| `outputs_available` `outputs_expire_at` `checkpoint_output_available` `checkpoint_expires_at` | 通常ファイルと最終チェックポイントは個別に有無と期限を確認。失効または削除前に取得。 |

<a id="recovery"></a>

## 復旧とエラー

HTTPエラーは `dorbit.DorbitError` を捕捉し、`exc.status`、`exc.code`、`exc.param`、`str(exc)` を確認します。学習コマンドの失敗は通常、例外を出さずに実行結果の中に記録されます。

| 状態・エラー | 読み方・対処 |
| --- | --- |
| `uploading` `queued` `running` | 転送中に途切れたら同じ内容で再送。待機中・実行中なら保存したIDで経過を確認。 |
| `cancelling` `settling` | 解放と精算を引き続き照会。停止受付後も料金が発生し得る。 |
| `completed` `failed` `cancelled` | いずれも `wait()` が戻る終了状態。再試行を判断する前に実績と回収できたファイルを確認。 |
| `outcome_unknown` `verify_before_retry` | `action` が再試行前の確認を求めた場合は `unknown_indices` と外部への書き込みを調べる。未投入と判明しているのは `undispatched_indices`。 |
| `ValueError` `TypeError` `FileExistsError` | 引数・パス・検証結果を確認し、必要なら新規保存先を使う。受付後にもローカルのエラーは起き得る。 |
| `TimeoutError` `httpx.TransportError` | `runs.get(saved_id).status()` を確認する。送信再試行が必要なら元のUUIDと同一内容を使う。 |
| `400` `no_affordable_plan` `invalid_value` | 時間単価と総額の上限、見込み時間、配置条件を確認。引数が不正な場合は `exc.param` があれば確認。 |
| `401` `403` | devのURL、キー、`leases` 権限を確認。`logs_disabled`、`debug_disabled` はRunの設定による。発行済みRunの設定はキーの交換では変わらない。 |
| `402` `insufficient_credits` | 同時実行分の上限を残高で賄える必要がある。精算を待つか予算を見直す。 |
| `404` `run_not_found` `output_not_found` | アカウント、UUID、ジョブ番号、ファイルの有無を確認。 |
| `409` `run_conflict` `inputs_incomplete` `run_expired` | 設定の変更や転送漏れを確認。`retire()` 済みのIDは再利用不可。 |
| `409` `debug_unavailable` `run_active` | SSHは接続可能な期間か確認する。削除は精算まで待つ。 |
| `410` `logs_expired` | ログの保存期限切れ。保存済みの診断ファイルを確認。 |
| `429` `run_capacity` `503` `runs_unavailable` | 間隔を空けて再試行し、接続先がManaged Runs対応か確認。再送時は元のIDを維持。 |

<a id="http"></a>

## HTTPエンドポイント

ベースURLは `https://dev.dorbit.ai/api/compute/v1`。`Authorization: Bearer <API_KEY>` を付けます。本文、クエリ引数、エラーの定義は次の資料を参照してください。 [同梱のOpenAPI YAML](openapi/gpu-lease.openapi.yaml) · [devのOpenAPI JSON](https://dev.dorbit.ai/api/compute/v1/openapi.json)

クライアントの生成には同梱のYAMLを使うか、上記のベースURLを明示してください。

SDKは `command` を `commands`、`setup` または `requirements` を `setup_command` に変換します。プロジェクトは `project=true` と一覧に変換します。HTTPの `inputs` は `path`、`size`、`sha256` で、ファイル本体は別に転送します。202は受付の応答です。結果はRunの状態を照会してください。

| HTTP | パス | operationId | 成功 |
| --- | --- | --- | --- |
| `GET` | `/runs` | `listManagedRuns` | `200` |
| `POST` | `/runs/preview` | `previewManagedRun` | `200` |
| `POST` | `/runs/{run_id}/prepare` | `prepareManagedProject` | `200` |
| `PUT` | `/runs/{run_id}/files/{sha256}/parts/{index}` | `uploadManagedFile` | `200` |
| `PUT` | `/runs/{run_id}/parts/{index}` | `uploadManagedInput` | `200` |
| `PUT` | `/runs/{run_id}` | `submitManagedRun` | `202` |
| `GET` | `/runs/{run_id}` | `getManagedRun` | `200` |
| `DELETE` | `/runs/{run_id}` | `retireManagedRun` | `200` |
| `POST` | `/runs/{run_id}/cancel` | `cancelManagedRun` | `202` |
| `GET` | `/runs/{run_id}/checkpoints/{index}` | `getManagedCheckpoint` | `200` |
| `GET` | `/runs/{run_id}/outputs/{index}` | `getManagedOutputs` | `200` |
| `GET` | `/runs/{run_id}/logs/{index}` | `getManagedLogs` | `200` |
| `POST` | `/runs/{run_id}/access` | `issueManagedAccess` | `200` |
