# 15. ディスクイメージ抽出（extractステージ）

## 15.1 位置づけと基本方針

`disk_image`は解析対象そのものではなく、**他のArtifactTypeを内包する容器**として扱う。ディスクイメージから必要なアーティファクトファイルを取り出す処理を独立したステージ（`extract`）として定義し、Runnerは一切`disk_image`を扱わない。

```text
disk_image 登録 (add-artifact)
    ↓
[extract ステージ]
    ImageSource がコンテナを開き、ボリューム（パーティション/VSSスナップショット）を列挙し、
    抽出プロファイルに従って対象ファイルを extracted/ へ materialize する
    ↓
派生アーティファクト（evtx_dir / registry_dir / prefetch_dir / lnk_dir / ntfs_metadata_dir ...）を
ボリューム単位で生成し、case.yaml へ登録する
    ↓
[run ステージ]
    既存Runnerを変更せずに実行する
```

分離の根拠:

- Runnerごとにイメージ読み出しロジックが重複することを防ぐ（十分な機能や明確さを加えない層は作らない）
- 抽出物に対して3.3節のsha256計算・4.3節の重複/no-op判定・`operations_log.sqlite`記録がそのまま適用でき、証拠保全チェーンが途切れない
- 独立ステージのため、失敗時の再開・キャッシュ・`--dry-run`プレビューを素直に実装でき、大容量イメージを`run`のたびに再抽出せずに済む
- 「1 disk_image → N ボリューム → N 派生アーティファクト」の構造により、10章の`_partition`の充足方法が一意に定まる

### Runnerとの契約

- Runnerは`disk_image`を`artifact_types`に含めない。受け取った場合は`E_INPUT_UNSUPPORTED_TYPE`で拒否する（`BaseRunner.run()`が`supported_artifact_types`を検証する）
- Runnerは`_partition`の値を自力で導出しない。`RunContext.partition`（15.7節）として与えられた値を`BaseRunner`が全レコードへ一律に付与する
- `disk_image`アーティファクト自体には解析結果ディレクトリ（`<capability>/raw/`・`normalized.sqlite`）を生成しない

## 15.2 ImageSource（イメージアクセス抽象）

イメージへの読み取りアクセスを`ImageSource`に集約する。この層を設ける根拠は次の2点に限定し、これ以上の抽象化は行わない。

- FDE鍵の受け渡し経路を1箇所に閉じ込める（15.8節）
- Linux `file_timeline`で性能要件を満たせない場合にTSKパイプラインへ差し替える余地を残す（15.10節）

```python
class VolumeRef(BaseModel):
    partition_key: str  # ディレクトリ名・識別子に用いる短縮キー（15.3）
    index: int  # 0始まりのパーティションインデックス
    start_sector: Optional[int] = None
    end_sector: Optional[int] = None
    fs_type: Optional[str] = None  # ntfs / ext4 / xfs / ...
    label: Optional[str] = None
    mount_hint: Optional[str] = None
    snapshot: Optional[SnapshotRef] = None  # None = ライブボリューム
    encrypted: bool = False
    unlocked: bool = True


class SnapshotRef(BaseModel):
    kind: str  # "vss" / "lvm"
    generation: int  # 新しい順に1始まり
    created_at: Optional[datetime] = None  # UTC
    identifier: Optional[str] = None  # VSS Store ID等


class FileRef(BaseModel):
    path: str  # ボリュームルートからの絶対パス（区切りは"/"）
    is_dir: bool
    size: Optional[int] = None  # ディレクトリの場合はNone
    inode: Optional[str] = None  # NTFSはMFTエントリ番号、ext4/XFSはinode番号
    mft_sequence: Optional[int] = None  # NTFSだけ。MFTレコードのシーケンス番号


class ImageSource(Protocol):
    def volumes(self) -> list[VolumeRef]: ...
    def iter_files(self, volume: VolumeRef, pattern: str) -> Iterator[FileRef]: ...
    def iter_streams(self, volume: VolumeRef, path: str, pattern: str) -> Iterator[str]: ...
    def open_file(self, volume: VolumeRef, path: str, *, stream: Optional[str] = None) -> BinaryIO: ...
    def close(self) -> None: ...
```

`iter_files()`はファイルとディレクトリの双方を返し`FileRef.is_dir`で区別する。ディレクトリを返すのは、`per_user_paths`の`{username}`展開で`/Users/*`のようなパターンからユーザーディレクトリを列挙するためである。

`iter_streams()`は1ファイルが持つ名前付きデータストリーム名のうちパターンに一致するものを返す（無名ストリームは含めない）。ストリーム名globの照合をこの層に置くのは、`iter_files()`のcase-insensitive照合と同じく**ファイルシステムの意味論であり抽出ポリシーではない**ためである（15.4節「代替データストリーム（ADS）の指定」）。

### NTFSの有効データ長（ValidDataLength）

`open_file()`は、NTFSの非常駐`$DATA`（無名ストリーム・ADSとも）について、**有効データ長（ValidDataLength、以下VDL）からファイルサイズまでを0として返す**。VDLまではディスク上のバイト列をそのまま返す。取り出した内容は、Windowsから読んだときと同じになる。

NTFSは、ファイルサイズを先に確保して後から書き進めるファイル（イベントログ・レジストリハイブ等）で、書き込み済みの範囲をVDLとして別に持つ。VDLより後ろのクラスタには、以前に使われていたときのデータが残っている。Windowsはこの範囲を0として読ませる（TSKの`icat`も0で埋める）。dissect.ntfsはVDLを構造体に定義しているが読み出しには使わず、この残りのデータをファイルの一部として返す。実例として、あるevtxのVDLより後ろに別のevtx（`System.evtx`）の古いチャンクがそのまま残っており、取り出したファイルをHayabusaに通すと、`System`の記録が重複して現れた。

- VDLは、そのストリームの`$DATA`のうち`LowestVcn=0`の属性ヘッダから読む（ファイルサイズを読む位置と同じ）。`$ATTRIBUTE_LIST`で複数の属性に分かれていても、後ろの属性のVDLは使わない
- VDLは、ストリームを開いたときと同じMFTレコードから読む。`$MFT`を読み直すことはない
- 常駐の`$DATA`はVDLを持たず、そのまま返す
- 圧縮・スパースのストリームにも同じ規則を当てる。VDLは展開後のオフセットで数える。スパースの穴はもともと0で読める
- NTFS以外のファイルシステムには当てない
- VDLより後ろの元のデータは、別に残さない（`docs/adr/0036-zero-fill-past-the-valid-data-length.md`）

取り出したファイルのサイズは、ファイルサイズのままで変わらない（15.5節「読み出し長の検証」）。3.3節のsha256と`extract_manifest.json`の`files[].sha256`は、0で埋めたあとの内容（`extracted/`に書いた内容）から計算する。

この規則を入れる前に取り出した抽出物は、VDLがファイルサイズより短いファイルで、記録済みのsha256と今回の内容が一致しない。そのケースで同じイメージ・同じプロファイルのまま再抽出すると、15.9節の照合が`E_EXTRACT_HASH_MISMATCH`で止める。正しい内容で取り出し直すには、新しいケースで抽出するか、該当の派生アーティファクトを削除してから抽出する（15.9節「削除時の扱い」）。

### 実装ライブラリ

初版実装は[dissect](https://github.com/fox-it/dissect)（`dissect.target`系）を使用し、`pyproject.toml`の`dependencies`へ`dissect.target`を追加する。NTFS・ext4・XFSはdissect / pytsk3（TSK）とも対応するが、次の差が決定要因となる。

| 要件             | dissect                           | pytsk3 (TSK)                             |
| ---------------- | --------------------------------- | ---------------------------------------- |
| **LVM**          | 対応                              | **非対応**（別途libvslvm/pyvslvmが必要） |
| MD RAID          | 対応                              | 非対応                                   |
| BitLocker / LUKS | 対応（`dissect.fve`）             | 非対応                                   |
| VSS              | 対応                              | 非対応（vshadowmount併用が必要）         |
| コンテナ形式     | raw / E01 / VMDK / VHD(X) / QCOW2 | raw / E01（libewfビルド依存）            |
| 導入             | pure Python、管理者権限不要       | Windowsではwheel事情が不安定             |
| 速度             | 遅い（pure Python）               | 速い（C実装）                            |

将来要件であるLVM対応がTSK単独では成立せず、かつ管理者権限とカーネルドライバを要求しない（AppLocker/CLM制約下の調査端末で動作する）ことを優先した。

マウント方式（Arsenal Image Mounter / OSFMount等）は採用しない。管理者権限とドライバ導入を要求し、ext4/XFS/LVMをWindowsホスト上でマウントする現実的手段がなく、ドライブレターがマシングローバルな状態であるためスケジューラのタスク並列性と競合する。

## 15.3 ボリューム識別子と`_partition`

### partition_key

`extracted/`配下のディレクトリ名、および`--partition`オプションの指定値に用いる短縮キー。

| 対象                | 形式                           | 例            |
| ------------------- | ------------------------------ | ------------- |
| ライブボリューム    | `p{index}`                     | `p2`          |
| VSSスナップショット | `p{index}-vss{generation}`     | `p2-vss3`     |
| LVMスナップショット | `p{index}-lvmsnap{generation}` | `p1-lvmsnap2` |

`generation`はスナップショットを作成時刻の新しい順に並べた1始まりの連番とする。VSS Store ID・LVM論理ボリューム名そのものは可読性が低くパス長も長いため、`VolumeRef.snapshot.identifier`に保持するに留める。

スナップショットは**既定では抽出対象に含めない**（オプトイン）。`--snapshots`（設定では`extract.snapshots`）で有効化する。世代数に比例して抽出時間とディスク消費が増大しトリアージ速度を損なうためである。VSSとLVMスナップショットはOSが異なり同一ボリューム上に共存しないため、CLIフラグは種別ごとに分けず1つに統合し、種別は`partition_key`と`snapshot.kind`で区別する。

有効化した場合は生成型ターゲット（`bodyfile`）およびコピー型ターゲット（`ntfs_metadata_dir`等）も世代ごとに生成するため、`file_timeline`・`mft_entries`・`usn_journal`等のタスク数も世代数に比例する（15.10節・12章）。

### `_partition`カラムへの反映

`_partition` JSONオブジェクトのスキーマは10章「条件付き共通カラム（disk_image由来）」を正本とする。本章の`VolumeRef`および`SnapshotRef`の値がそのまま`_partition`へ写像され、`snapshot`がnullならライブボリューム由来であることを表す。

## 15.4 抽出プロファイル

抽出対象は宣言的なYAML（抽出プロファイル）で定義し、コードに埋め込まない。Windows/Linuxの差はプロファイルの差として表現する。配置は`config/extract_profiles/*.yaml`とする。

```yaml
schema_version: "1.0"
name: windows-default
os: windows
detect:
  # このプロファイルを適用してよいボリュームかの判定（全て存在すれば一致）
  require_paths:
    - "/Windows/System32/config/SYSTEM"
targets:
  - artifact_type: evtx_dir
    paths:
      - "/Windows/System32/winevt/Logs/*.evtx"
  - artifact_type: registry_dir
    paths:
      - "/Windows/System32/config/SYSTEM"
      - "/Windows/System32/config/SYSTEM.LOG1" # 以下はトランザクションログ（本節「レジストリのトランザクションログ」）
      - "/Windows/System32/config/SYSTEM.LOG2"
      - "/Windows/System32/config/SOFTWARE"
      - "/Windows/System32/config/SOFTWARE.LOG1"
      - "/Windows/System32/config/SOFTWARE.LOG2"
      - "/Windows/System32/config/SAM"
      - "/Windows/System32/config/SAM.LOG1"
      - "/Windows/System32/config/SAM.LOG2"
      - "/Windows/System32/config/SECURITY"
      - "/Windows/System32/config/SECURITY.LOG1"
      - "/Windows/System32/config/SECURITY.LOG2"
    optional_preserved_paths: # config/DEFAULTとサービスのアカウントのハイブ（本節「サービス用アカウントのハイブ」）
      - "/Windows/System32/config/DEFAULT"
      - "/Windows/ServiceProfiles/LocalService/NTUSER.DAT" # ほかはプロファイルを正本とする
    per_user_paths:
      - "/Users/{username}/NTUSER.DAT"
      - "/Users/{username}/NTUSER.DAT.LOG1"
      - "/Users/{username}/NTUSER.DAT.LOG2"
      - "/Users/{username}/AppData/Local/Microsoft/Windows/UsrClass.dat"
      - "/Users/{username}/AppData/Local/Microsoft/Windows/UsrClass.dat.LOG1"
      - "/Users/{username}/AppData/Local/Microsoft/Windows/UsrClass.dat.LOG2"
  - artifact_type: windows_dpapi_dir
    preserve_paths: true
    paths:
      - "/Windows/System32/config/SYSTEM"
      - "/Windows/System32/config/SECURITY"
    optional_paths:
      - "/Windows/System32/config/SYSTEM.LOG1"
      - "/Windows/System32/config/SYSTEM.LOG2"
      - "/Windows/System32/config/SECURITY.LOG1"
      - "/Windows/System32/config/SECURITY.LOG2"
      - "/Windows/System32/Microsoft/Protect/S-1-5-18/**"
      - "/Windows/ServiceProfiles/LocalService/AppData/Roaming/Microsoft/Crypto/Keys/**"
      - "/ProgramData/Microsoft/Crypto/Keys/**"
      - "/ProgramData/Microsoft/Crypto/SystemKeys/**"
    per_user_paths:
      - "/Users/{username}/AppData/Roaming/Microsoft/Protect/**"
  - artifact_type: amcache_dir
    paths:
      - "/Windows/AppCompat/Programs/Amcache.hve"
      - "/Windows/AppCompat/Programs/Amcache.hve.LOG1"
      - "/Windows/AppCompat/Programs/Amcache.hve.LOG2"
    optional_paths: # 版によって無い対象（本節「版によって無い対象（optional_paths）」）
      - "/Windows/AppCompat/Programs/*.db" # Windows 11 26H1以降のデータベース（3.1.5節）
      - "/Windows/AppCompat/Programs/*.db-wal"
      - "/Windows/AppCompat/Programs/*.db-journal"
  - artifact_type: wmi_repository_dir
    paths:
      - "/Windows/System32/wbem/Repository/*" # 構成ファイル一式（3.1.4節。MAPPINGの本数は固定しない）
  - artifact_type: prefetch_dir
    paths:
      - "/Windows/Prefetch/*.pf"
      - "/Windows/Prefetch/*:*.pf" # ADS上の実行ファイルのPrefetch（本節「ADSに記録されるPrefetch」）
  - artifact_type: lnk_dir
    preserve_paths: true # 本節「LNKの取り出し先」
    optional_paths:
      - "/ProgramData/Microsoft/Windows/Start Menu/Programs/StartUp/*.lnk"
    per_user_paths:
      - "/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/*.lnk"
    optional_per_user_paths: # 版によって無い対象（本節「版によって無い対象（optional_paths）」）
      - "/Users/{username}/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/*.lnk"
      - "/Users/{username}/Desktop/**/*.lnk"
      - "/Users/{username}/Downloads/**/*.lnk"
      - "/Users/{username}/Documents/**/*.lnk"
      - "/Users/{username}/OneDrive*/**/*.lnk"
  - artifact_type: jumplist_dir
    per_user_paths:
      - "/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/*.automaticDestinations-ms"
      - "/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/CustomDestinations/*.customDestinations-ms"
  - artifact_type: ntfs_metadata_dir
    paths:
      - "/$MFT"
      - "/$LogFile"
      - "/$Extend/$UsnJrnl:$J"
      - "/$Secure:$SDS"
      - "/$Boot"
  - artifact_type: recycle_bin_dir
    paths:
      - "/$Recycle.Bin/{dir}/$I*" # SIDのディレクトリを保つ（本節「パス指定規約」）
    optional_paths:
      - "/Recycler/{dir}/INFO2" # XP以前
      - "/Recycled/INFO2"
  - artifact_type: scheduled_tasks_dir
    preserve_paths: true
    optional_paths:
      - "/Windows/System32/Tasks/**"
      - "/Windows/Tasks/*.job"
  - artifact_type: defender_log_dir
    preserve_paths: true
    optional_paths:
      - "/ProgramData/Microsoft/Windows Defender/Support/MPLog-*.log"
      - "/ProgramData/Microsoft/Windows Defender/Support/MPDetection-*.log"
  - artifact_type: powershell_history_dir
    preserve_paths: true
    optional_per_user_paths:
      - "/Users/{username}/AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/*_history.txt"
    optional_paths:
      - "/Windows/System32/config/systemprofile/AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/*_history.txt"
      - "/Windows/ServiceProfiles/*/AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/*_history.txt"
  - artifact_type: windows_search_dir
    # The index with its logs; the gatherer's own folders are not read (docs/design/10-normalized-schema.md 10.16).
    preserve_paths: true
    optional_paths:
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/*.edb"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/*.jtx"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/*.jcp"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/*.log"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/*.chk"
      # Juntei reads Windows.edb, Windows.db and Windows-gather.db; the rest are their companions. Windows-usn.db is not read.
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows.db"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows.db-wal"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows.db-shm"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows-gather.db"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows-gather.db-wal"
      - "/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows-gather.db-shm"
  - artifact_type: activity_timeline_dir
    preserve_paths: true
    optional_per_user_paths:
      - "/Users/{username}/AppData/Local/ConnectedDevicesPlatform/*/ActivitiesCache.db*"
  - artifact_type: cryptnet_url_cache_dir
    preserve_paths: true
    optional_per_user_paths:
      - "/Users/{username}/AppData/LocalLow/Microsoft/CryptnetUrlCache/**"
      - "/Users/{username}/AppData/Local/Packages/*/AC/Microsoft/CryptnetUrlCache/**"
    optional_paths:
      - "/Windows/System32/config/systemprofile/AppData/LocalLow/Microsoft/CryptnetUrlCache/**"
      - "/Windows/SysWOW64/config/systemprofile/AppData/LocalLow/Microsoft/CryptnetUrlCache/**"
      - "/Windows/ServiceProfiles/*/AppData/LocalLow/Microsoft/CryptnetUrlCache/**"
  - artifact_type: rdp_cache_dir
    preserve_paths: true
    optional_per_user_paths:
      - "/Users/{username}/AppData/Local/Microsoft/Terminal Server Client/Cache/Cache????.bin"
      - "/Users/{username}/AppData/Local/Microsoft/Terminal Server Client/Cache/bcache*.bmc"
  - artifact_type: web_log_dir
    # Default locations only, on the Windows volume. A site can log elsewhere, also on another volume:
    # applicationHost.config names the folder. Fetch it with `extract --partition <key> --path <glob>
    # --as-artifact-type web_log_dir`; without the type it becomes file_collection and no parser reads it.
    preserve_paths: true
    optional_paths:
      - "/inetpub/logs/LogFiles/**/*.log"
      - "/inetpub/logs/LogFiles/**/*.log.gz"
      - "/Windows/System32/LogFiles/W3SVC*/*.log"
      - "/Windows/System32/LogFiles/W3SVC*/*.log.gz"
      - "/Windows/System32/LogFiles/HTTPERR/*.log"
      - "/Windows/System32/LogFiles/HTTPERR/*.log.gz"
  - artifact_type: windows_notification_dir
    # 利用者ごとの通知のデータベースとサイドカー（10.20節）。画像のキャッシュ（wpnidm）は取らない
    optional_per_user_paths:
      - "/Users/{username}/AppData/Local/Microsoft/Windows/Notifications/wpndatabase.db"
      - "/Users/{username}/AppData/Local/Microsoft/Windows/Notifications/wpndatabase.db-wal"
      - "/Users/{username}/AppData/Local/Microsoft/Windows/Notifications/wpndatabase.db-shm"
      - "/Users/{username}/AppData/Local/Microsoft/Windows/Notifications/wpndatabase.db-journal"

  - artifact_type: outlook_dir
    # Outlookの既定のフォルダーのストア（10.23節）
    preserve_paths: true
    optional_per_user_paths:
      - "/Users/{username}/AppData/Local/Microsoft/Outlook/*.ost"
      - "/Users/{username}/AppData/Local/Microsoft/Outlook/*.pst"
      - "/Users/{username}/Documents/Outlook Files/*.pst"

  - artifact_type: pca_dir
    # Windows 11 22H2より前には無い（10.21節）
    optional_paths:
      - "/Windows/appcompat/pca/PcaAppLaunchDic.txt"
      - "/Windows/appcompat/pca/PcaGeneralDb*.txt"

  - artifact_type: onedrive_dir
    per_user_trees:
      - "/Users/{username}/AppData/Local/Microsoft/OneDrive/settings"
      - "/Users/{username}/AppData/Local/Microsoft/OneDrive/logs"
  - artifact_type: file_collection
    # Files that start or load something on their own and that no runner reads (docs/design/15-disk-image-extraction.md
    # 「永続化に使われるファイル」). Kept at their paths on the volume.
    preserve_paths: true
    optional_paths:
      - "/ProgramData/Microsoft/Windows/Start Menu/Programs/StartUp/**"
      - "/Windows/System32/inetsrv/config/applicationHost.config" # where IIS writes its logs
      - "/Windows/System32/WindowsPowerShell/v1.0/*profile.ps1"
      - "/Windows/SysWOW64/WindowsPowerShell/v1.0/*profile.ps1"
      - "/Program Files/PowerShell/7*/*profile.ps1"
      - "/Windows/System32/config/systemprofile/Documents/WindowsPowerShell/*profile.ps1"
      - "/Windows/System32/config/systemprofile/Documents/PowerShell/*profile.ps1"
      - "/Windows/System32/GroupPolicy/Machine/Scripts/**"
      - "/Windows/System32/GroupPolicy/User/Scripts/**"
      - "/Windows/System32/GroupPolicyUsers/*/User/Scripts/**"
      - "/Windows/SYSVOL/domain/Policies/*/Machine/Scripts/**"
      - "/Windows/SYSVOL/domain/Policies/*/User/Scripts/**"
      - "/Windows/SYSVOL/domain/scripts/**"
      - "/Program Files/Microsoft Office/root/Office*/XLSTART/**"
      - "/Program Files/Microsoft Office/root/Office*/STARTUP/**"
      - "/Program Files/Microsoft Office/Office*/XLSTART/**"
      - "/Program Files/Microsoft Office/Office*/STARTUP/**"
      - "/Program Files (x86)/Microsoft Office/root/Office*/XLSTART/**"
      - "/Program Files (x86)/Microsoft Office/root/Office*/STARTUP/**"
      - "/Program Files (x86)/Microsoft Office/Office*/XLSTART/**"
      - "/Program Files (x86)/Microsoft Office/Office*/STARTUP/**"
    optional_per_user_paths:
      - "/Users/{username}/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/**"
      - "/Users/{username}/Documents/WindowsPowerShell/*profile.ps1"
      - "/Users/{username}/Documents/PowerShell/*profile.ps1"
      - "/Users/{username}/OneDrive*/*/WindowsPowerShell/*profile.ps1"
      - "/Users/{username}/OneDrive*/*/PowerShell/*profile.ps1"
      - "/Users/{username}/AppData/Local/Packages/Microsoft.WindowsTerminal*/LocalState/settings.json"
      - "/Users/{username}/AppData/Local/Microsoft/Windows Terminal/settings.json"
      - "/Users/{username}/AppData/Roaming/Microsoft/Word/STARTUP/**"
      - "/Users/{username}/AppData/Roaming/Microsoft/Excel/XLSTART/**"
      - "/Users/{username}/AppData/Roaming/Microsoft/AddIns/**"
      - "/Users/{username}/AppData/Roaming/Microsoft/Templates/Normal.dotm"
      - "/Users/{username}/AppData/Roaming/Microsoft/Outlook/VbaProject.OTM"

  - artifact_type: bits_dir
    # The BITS queue with the logs that keep earlier versions of its jobs (docs/design/10-normalized-schema.md 10.15).
    optional_paths:
      - "/ProgramData/Microsoft/Network/Downloader/*"

  - artifact_type: recentfilecache_dir
    optional_paths:
      - "/Windows/AppCompat/Programs/RecentFileCache.bcf" # Windows 7まで
  - artifact_type: srum_dir
    paths:
      - "/Windows/System32/sru/*" # SRUDB.datとログ・チェックポイントを同じ時点でそろえる
  - artifact_type: ual_dir
    optional_paths:
      - "/Windows/System32/LogFiles/Sum/*" # Windows Serverだけ。年ごとのデータベース・SystemIdentity.mdb・ログを同じ時点でそろえる
  - artifact_type: browser_dir
    per_user_trees: # ディレクトリを木ごと、ホームからの相対パスを保って複製する（本節「木の複製（per_user_trees）」）
      - "/Users/{username}/AppData/Local/Google/Chrome/User Data"
      - "/Users/{username}/AppData/Local/Chromium/User Data"
      - "/Users/{username}/AppData/Local/Microsoft/Edge/User Data"
      - "/Users/{username}/AppData/Local/BraveSoftware/Brave-Browser/User Data"
      - "/Users/{username}/AppData/Local/Vivaldi/User Data"
      - "/Users/{username}/AppData/Roaming/Opera Software/Opera Stable"
      - "/Users/{username}/AppData/Roaming/Opera Software/Opera GX Stable"
      - "/Users/{username}/AppData/Local/Opera Software/Opera Stable" # キャッシュ（10.11節「プロファイルとブラウザ」のChromiumのローカルの場所）
      - "/Users/{username}/AppData/Local/Opera Software/Opera GX Stable"
      - "/Users/{username}/AppData/Roaming/Mozilla/Firefox"
      - "/Users/{username}/AppData/Local/Mozilla/Firefox" # cache2（10.11節「Firefoxのキャッシュ」）
      - "/Users/{username}/AppData/Local/Microsoft/Windows/WebCache" # IE 10・11と旧EdgeのWebCacheV01.datとログ（10.11節「Internet ExplorerのWebCacheとindex.dat」）
      - "/Users/{username}/AppData/Local/Microsoft/Windows/History" # IE 9以前の履歴のindex.dat
      - "/Users/{username}/AppData/Local/Microsoft/Windows/Temporary Internet Files" # IE 9以前のキャッシュの索引とキャッシュのファイル
      - "/Users/{username}/AppData/Roaming/Microsoft/Windows/Cookies" # IE 9以前のCookieのindex.datとテキストのファイル
```

`recycle_bin_dir`は管理ファイル（`$I`・`INFO2`）だけを取り出し、中身（`$R…`等）は取り出さない。中身は削除された任意のファイルであり、件数も大きさも予測できないためである。中身が要る場合は、`recycle_bin_entries`の`sid`・`content_name`から`extract --path`でアドホックに取り出す（10.5節「recycle_bin_entries」）。`Recycler`・`Recycled`（XP以前）と`RecentFileCache.bcf`（Windows 7）は新しいWindowsには存在しないため、`optional_paths`に置き、見つからなくても警告しない（本節「版によって無い対象（optional_paths）」）。判断の経緯はADR-0068・ADR-0112。

`srum_dir`は`sru`ディレクトリのファイルをすべて取り出す。トランザクションログの適用には、同じ時点のデータベース・ログ・チェックポイントがそろっている必要があるためである（3.1.8節）。`ual_dir`も同じ理由で`Sum`ディレクトリのファイルをすべて取り出す（3.1.9節）。UALはWindows Serverだけが持ち、クライアントOSのイメージには無い。既定のプロファイルは`optional_paths`に置くため、無くても警告しない（本節「版によって無い対象（optional_paths）」）。

`windows_dpapi_dir`はブラウザ復号の補助入力である（3.1.12節、ADR-0120）。SYSTEM・SECURITYはWindowsの検出条件でもあり必須、ログ、SYSTEM/user Protect、CNG KSPの鍵ファイルは版・ユーザー・Chromeの暗号flagによって無いので任意とする。`preserve_paths: true`で、SYSTEM Protect・ユーザーProtect・3つのCNGストアを再帰glob `**`で集め、ボリュームルートからのパスを保つ。`metadata.user_map`は秘密JSONのユーザー名との対応に使う。

`jumplist_dir`は、JLECmdが解析する2つの拡張子で絞る（`lnk_dir`が`*.lnk`で絞るのと同じ考え方）。`AutomaticDestinations`と`CustomDestinations`は、`{username}`の下の1フォルダへ平坦化して出力するため、両フォルダに同名のファイル（実機では`$I30`）があると出力名が衝突し、計画が`E_EXTRACT_PROFILE_INVALID`で拒否される。本物のJump Listどうしは拡張子が違うので衝突しない。衝突を拒否する規則そのものは変えない（本節「パス指定規約」）。判断の経緯はADR-0049。

`lnk_dir`は、利用者の参照履歴（`Recent`）のほか、ログオン時に実行されるスタートアップと、利用者がファイルを受け取り置くデスクトップ・ダウンロード・ドキュメント・OneDriveのLNKを取り出す。全ユーザー共通の場所は`ProgramData`のスタートアップと、`/Users/Public`（`{username}`の展開に含まれる）である。`preserve_paths: true`でボリュームルートからのパスを保つので、どの場所のLNKかは`source_file`のパスで分かり、別の場所の同じ名前は衝突しない。利用者は`metadata.user_map`で解決する。デスクトップ・ダウンロード・ドキュメント・OneDriveはサブフォルダーを含める（フォルダーにまとめて置かれたLNKを落とさないため。LNKだけを取り出すので量は小さい）。スタートアップは直下だけとする（サブフォルダーの中身はログオン時に実行されない）。判断の経緯はADR-0290とADR-0299。

デスクトップとドキュメントをOneDriveへ移した端末では実体が`OneDrive*`の下にある。その下のフォルダー名は表示言語で変わるので名前で絞らず、OneDrive全体を対象にする。OneDriveのクラウドだけにあって中身の無いLNKは、取り出しでは区別しない。それがどう読み出されるかは実物で確かめていない。合成した入力では、LECmdは全体がゼロのファイルを解析エラーにして`W_LECMD_ERROR`が出て（同じ理由は件数にまとまる）、0バイトのファイルは何も出さずに飛ばす。読めるLNKが1つも無いと`lnk_access`のタスクは失敗する。

### ターゲット種別（コピー型 / 生成型）

extractステージの役割は「ファイルをコピーすること」ではなく **「解析入力をmaterializeすること」** と定義する。`targets[]`の各要素は次のいずれか一方を持つ（同時指定は`E_EXTRACT_PROFILE_INVALID`）。

| 種別     | キー                       | 動作                                                         |
| -------- | -------------------------- | ------------------------------------------------------------ |
| コピー型 | `paths` / `optional_paths` / `per_user_paths` / `optional_per_user_paths` / `per_user_trees` | ボリューム内の実在ファイルを`extracted/`へ複製する |
| 生成型   | `generate`                 | ボリュームを走査し、解析入力となる中間ファイルを新規生成する |

生成型が必要になるのは、ファイルシステムのメタデータが単一ファイルとして実在しない場合である。この差をRunnerではなくextractステージで吸収することで、「Runnerは`disk_image`を扱わない」という15.1節の原則を例外なく維持する。

| ファイルシステム | メタデータの所在                                                                                                   | 適用種別                        |
| ---------------- | ------------------------------------------------------------------------------------------------------------------ | ------------------------------- |
| NTFS             | `$MFT`という実在する単一ファイル。各エントリの`$FILE_NAME`属性が親参照を持つため`$MFT`単体でフルパスを再構築できる | コピー型（`ntfs_metadata_dir`） |
| ext4             | inodeテーブルがブロックグループごとに分散。ディレクトリエントリは各ディレクトリのdata block内                      | 生成型（`bodyfile`）            |
| XFS              | inodeがアロケーショングループごとのB+treeに分散                                                                    | 生成型（`bodyfile`）            |

結果として`file_timeline`はOSを問わず同一の形をとる。

コピー型targetは任意の`preserve_paths`（boolean、既定`false`）を持つ。`false`は従来どおり、`paths`・`optional_paths`をファイル名へ平坦化し、`per_user_paths`・`optional_per_user_paths`を`<username>/<ファイル名>`へ置く。`true`では、この4つのリストの出力先を、先頭の`/`を除いたボリューム相対パスとする（例: `/Windows/System32/config/SYSTEM` → `Windows/System32/config/SYSTEM`、`/Users/alice/AppData/...` → `Users/alice/AppData/...`）。既存プロファイルは値を持たず、出力を変えない。

`**`（0個以上のディレクトリを再帰的にたどるglob）は、従来どおりどのtargetの`paths`・`optional_paths`・`per_user_paths`でも受ける。`preserve_paths`が変えるのは合ったファイルの置き場所だけである: `**`自体は出力名に含めず、合った各ファイルのボリューム相対パスを使う。`preserve_paths: true`のtargetでは、パスの末尾の`**`は配下のすべてのファイルを指す。`{dir}`は`preserve_paths`の有無にかかわらず従来どおりちょうど1個までで、`per_user_paths`には使えない（`preserve_paths: true`では展開だけを行い、ディレクトリ名は出力のパスが既に持つため前置しない）。`preserve_paths: true`の`metadata.user_map`は、同じユーザーのファイルを保った実際のフォルダごとに1件を持つ（`per_user_paths`は`Users/<username>`のようにその元のディレクトリの下、`per_user_trees`は従来どおり`<username>`）。複数の宣言が同じ出力相対パスへ同じ元ファイルを置く場合は1件へまとめ、異なる元ファイルが同じ出力を要求すれば既存の衝突規則で`E_EXTRACT_PROFILE_INVALID`とする。

`preserve_paths: true`の`per_user_paths`・`optional_per_user_paths`も`metadata.user_map`を生成する。`username`は列挙したユーザー、`folder`は保存した木の`Users/<username>`（`per_user_paths`のパターンの`{username}`の前のディレクトリ）とする。秘密JSONはfolder名ではなくこの`username`で対応させる。

```text
Windows: disk_image → extract → ntfs_metadata_dir（コピー） → MFTECmd → file_timeline
Linux:   disk_image → extract → bodyfile（生成）  → BodyfileTimelineRunner → file_timeline
```

```yaml
schema_version: "1.0"
name: linux-default
os: linux
detect:
  require_paths:
    - "/etc/fstab"
targets:
  - artifact_type: bodyfile
    generate: filesystem_timeline
    options:
      backend: dissect # dissect（既定） | tsk
  - artifact_type: browser_dir
    per_user_trees:
      - "/home/{username}/.config/google-chrome"
      - "/home/{username}/.config/chromium"
      - "/home/{username}/.config/microsoft-edge"
      - "/home/{username}/.config/BraveSoftware/Brave-Browser"
      - "/home/{username}/.config/vivaldi"
      - "/home/{username}/.config/opera"
      - "/home/{username}/.mozilla/firefox"
      - "/home/{username}/.cache/mozilla/firefox"
      - "/home/{username}/snap/chromium/common/chromium"
      - "/home/{username}/snap/firefox/common/.mozilla/firefox"
      - "/home/{username}/snap/firefox/common/.cache/mozilla/firefox"
      - "/home/{username}/.var/app/com.google.Chrome/config/google-chrome"
      - "/home/{username}/.var/app/org.chromium.Chromium/config/chromium"
      - "/home/{username}/.var/app/com.microsoft.Edge/config/microsoft-edge"
      - "/home/{username}/.var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser"
      - "/home/{username}/.var/app/org.mozilla.firefox/.mozilla/firefox"
      - "/home/{username}/.var/app/org.mozilla.firefox/cache/mozilla/firefox"
      - "/home/{username}/.cache/google-chrome" # Chromium系のキャッシュ（10.11節「プロファイルとブラウザ」のChromiumのローカルの場所）
      - "/home/{username}/.cache/chromium"
      - "/home/{username}/.cache/microsoft-edge"
      - "/home/{username}/.cache/BraveSoftware/Brave-Browser"
      - "/home/{username}/.cache/vivaldi"
      - "/home/{username}/.cache/opera"
      - "/home/{username}/snap/chromium/common/.cache/chromium"
      - "/home/{username}/.var/app/com.google.Chrome/cache/google-chrome"
      - "/home/{username}/.var/app/org.chromium.Chromium/cache/chromium"
      - "/home/{username}/.var/app/com.microsoft.Edge/cache/microsoft-edge"
      - "/home/{username}/.var/app/com.brave.Browser/cache/BraveSoftware/Brave-Browser"
```

`generate: filesystem_timeline`は、対象ボリュームの全ファイル・ディレクトリのメタデータ（mtime / atime / ctime / crtime・size・inode・パス）を走査し、TSK bodyfile形式の単一ファイルとして出力する。`options.backend`はextractステージ内部の実装選択であり、Runner側の契約には影響しない。

生成型ターゲットの出力にも3.3節のsha256を付与し、`extract_manifest.json`の`files[]`へ記録する。`files[].source_path`はボリューム全体を表す`/`とする。

### 未確保領域の文字列（generate: unallocated_strings）

`generate: unallocated_strings`は、NTFSのボリュームの未使用のクラスタを`ImageSource`から読んでpstrings（8章「バイナリの文字列の抽出（PstringsRunner）」と同じ`tools.pstrings`）の標準入力へ流し、出力した文字列のTSVを派生アーティファクト`unallocated_strings`（3.1.13節）として登録する。未確保領域そのものは書き出さない。数十〜数百GBになり、文字列のほかに読むものが無いためである。同梱のWindowsのプロファイルはこのターゲットを持ち、Windowsのボリュームを抽出するたびに作る。判断の経緯はADR-0156・ADR-0226。

```yaml
  - artifact_type: unallocated_strings
    generate: unallocated_strings
```

- 対象はNTFSのボリュームだけである。適用先の`fs_type`が`ntfs`でなければ、ADSの指定と同じく`W_EXTRACT_TARGET_MISSING`を理由付きで記録して飛ばす
- 範囲は`$Bitmap`が未使用とするクラスタである。連続した未使用のクラスタ1つながりを1区間とし、ボリュームの先頭から順に並べる。ボリュームの大きさを超えるビットは見ない。ファイルスラック、パーティションの外、他のファイルシステムは探さない。プロファイルが一致しないボリュームは、下の`unmatched_volumes`を有効にした場合だけ対象にする（12章「ディスクイメージの未確保領域の文字列の残り」）
- 各区間をpstringsの`--segments`の1行（`<base_offset>\t<owned_length>\t<extension_length>`）とする。`base_offset`は区間の先頭のボリューム上のバイト位置、`owned_length`は区間の長さ、`extension_length`は区間の直後から64 KiB（ボリュームの終わりで切る）である。区間で始まった文字列は、直後のバイトが使用中のクラスタでも、その中まで続けて読む。区間の直後のバイトで始まる文字列は出さない。区間をまたぐ文字列は作らない（物理的に離れた場所のバイトである）
- 未使用のクラスタが無いボリュームは何も作らず、警告もしない
- 起動は`pstrings - --segments <区間の表> -e ascii,utf16le-ascii --line-ending lf -o <一時ディレクトリ>/strings-{encoding}.tsv --temp-dir <一時ディレクトリ>`とし、各区間の`owned_length + extension_length`バイトを順に標準入力へ書く。符号化と最短の長さは`binary_strings`（10.10節）と同じに固定する。`-j`は付けない（入力の速さはイメージの読み出しで決まる）。一時ディレクトリは抽出のステージングの中に作り、終わったら（失敗・キャンセルでも）消す。キャンセル（15.5節「キャンセル時の公開境界」）ではpstringsを止める。期限は設けない
- 出力は`strings-ascii.tsv`・`strings-utf16le-ascii.tsv`と、pstringsへ渡した区間の表`segments.tsv`の3つのファイルである。符号化ごとに分けるのは、後から符号化を足すときにその符号化だけを抽出できるようにするためである。TSVの行の形は10.10節と同じで、オフセットはファイルではなくボリューム上のバイト位置を表す
- TSVは公開の前に、8章「rawの検証」と同じ規則（行の形、UTF-8、オフセットの昇順）で1行ずつ確かめる。`search_strings`がこの形と並びを前提に読むためである
- `tools.pstrings`が無い・実行できない、pstringsが0以外で終わる、`$Bitmap`を読めない、TSVの検証に通らない場合は、このターゲットを`W_EXTRACT_GENERATE_FAILED`（理由付き）で飛ばす。他のターゲットの抽出は続ける
  - 同じボリュームに前の抽出で記録した`unallocated_strings`があれば、その派生アーティファクト・`files[]`の記録・実体（`prune-extracted`の後なら記録だけ）を変えずに残す。失敗した再生成で前の成功した結果を消さないためである。記録が無ければ何も登録しない。記録を消すのは、プロファイルがこのターゲットを持たなくなった場合だけである
  - マニフェストのそのボリュームの`failed_targets[]`（15.6節）にこのターゲットの`artifact_type`を記録する。`failed_targets[]`が空でないボリュームは冪等性の判定でno-opにならず（15.10節）、ツールを直した後の`--force`なしの`extract`で作り直す。作り直しに成功すれば`failed_targets[]`から外す
- `files[]`の3つのファイルの`source_path`は`/`、`inode`・`mft_sequence`はnullとする
- 抽出のたびにボリュームの未使用のクラスタをすべて読むため、抽出の時間はおおむね「未使用の量÷イメージの読み出しの速さ」だけ延びる（15.10節「性能」）。TSVの大きさは未使用の量の1割弱である。未使用のクラスタの大きさは`--dry-run`の`impact`の`unallocated_bytes`（区間の`owned_length`の合計）で分かる。区間の後ろを続けて読む`extension_length`の分は含まないので、断片の多いボリュームで実際に読む量はこれより大きい（11章「`extract`の`--dry-run`出力要素」）

#### プロファイルが一致しないNTFSボリューム（unmatched_volumes）

データ専用のNTFSボリューム等、どのプロファイルの`detect`にも一致しないボリュームの未使用のクラスタは、このターゲットに`unmatched_volumes: true`を書いた場合だけ対象にする。

```yaml
  - artifact_type: unallocated_strings
    generate: unallocated_strings
    unmatched_volumes: true
```

- 省略時は`false`である。同梱のWindowsのプロファイルは`unmatched_volumes: false`を明示して、切り替える場所を示す。データ専用のボリュームは大きく空きが多いことがあり、抽出の時間と出力の大きさが大きく延びるため、利用者が選ぶ
- `unmatched_volumes: true`を書けるのは`generate: unallocated_strings`のターゲットだけで、他のターゲットに書けばプロファイルの読み込み時に`E_EXTRACT_PROFILE_INVALID`で拒否する
- 当てる先は、どのプロファイルも一致しなかった`fs_type`が`ntfs`のボリュームである。ホストの`os`に合うプロファイルのうち、この指定を持つターゲットがある最初のもの（ファイル名の順）の、そのターゲットだけを当てる。同じプロファイルの他のターゲットは当てない。同梱ではWindowsのプロファイルだけがこのターゲットを持つので、有効にして効くのはWindowsのホストである
- 当てたボリュームは、そのプロファイルを適用したものとして記録する。マニフェストの`volumes[].profile_name`と`profiles[]`にそのプロファイルを持つため、冪等性（15.10節）・`failed_targets[]`・`--force`・`prune-extracted`の扱いは、一致したボリュームと同じである（当て方が変わる場合の判定は15.10節）。`W_EXTRACT_NO_MATCHING_PROFILE`は変わらず記録する（コピー型のターゲットは当たっていない）
- NTFSでない一致しないボリュームには何も当てず、このための警告も足さない
- `--profile`は指定したプロファイルを読めるすべてのボリュームに当てるため、この指定は使わない
- 指定を外して抽出すると、一致しないボリュームの`unallocated_strings`は、プロファイルがターゲットを持たなくなった場合と同じく記録と実体が消える

### パス指定規約

- 区切り文字は常に`/`とする（3.3節のsha256正規化ルールと統一）
- 先頭`/`はボリュームルートを表す
- glob（`*`・`**`）を使用できる
- NTFSに対する照合はcase-insensitive、ext4/XFSに対してはcase-sensitiveとする（各ファイルシステムの実際の意味論に従う）
- `{username}`を含む`per_user_paths`（`optional_per_user_paths`も同じ）は、ユーザーディレクトリ（Windows: `/Users/*`、Linux: `/home/*`）を展開して照合する。`/home/{username}`で始まる要素は、`/home/*`に加えて`/root`をユーザー`root`のホームとして展開する（Linuxのrootのホームは`/home`の下に無い）。出力と`user_map`は`/root`をそのユーザーのホームとして扱い、`/home/root`もある場合に同じ出力相対パスへ写れば下記の衝突の規則で拒否する。`per_user_trees`も同じである
- `paths`には`{dir}`を1つだけ置ける。`{dir}`は1階層のディレクトリ（`*`と同じくディレクトリ名に一致）に一致し、出力ではそのディレクトリ名を保つ。`/$Recycle.Bin/{dir}/$I*`は`<SID>/$I…`として出力される（他の`paths`はファイル名だけに平坦化する）。ユーザーディレクトリではないため`user_map`には加えない。`{dir}`を2つ以上含むパターン、`per_user_paths`に置いた`{dir}`は、プロファイルの読み込み時に`E_EXTRACT_PROFILE_INVALID`で拒否する
- 異なる複数のsourceが同じ出力相対パスへ写像されるプロファイルは、計画時に`E_EXTRACT_PROFILE_INVALID`で拒否する。暗黙の上書き・連番付与・ハッシュ付きリネームは、出力名と元パスの対応を利用者の指定なしに変えるため行わない
- 衝突判定の単位は出力ディレクトリ、すなわち同一ボリューム × 同一`artifact_type`とする。materializeが出力先を上書きで開く以上、衝突しうる範囲は出力先が一致する範囲そのものであり、同一ターゲット内の`paths`・`per_user_paths`に加えて、同じ`artifact_type`を持つ別ターゲット同士も対象になる
- 同じ出力ディレクトリに記録済みで今回の実行の後も残る`origin=adhoc`のファイル（アドホック抽出を`--as-artifact-type`でプロファイルと同じ型にした場合）の名前も、プロファイルのファイルより先に予約する。別の元のファイルと衝突すれば、プロファイルどうしの衝突と同じく計画全体を`E_EXTRACT_PROFILE_INVALID`で拒否し、メッセージにアドホックの元のパスと、撤回の手段（`extract --drop-path <パターン> --confirm`）を含める。同じ元のファイルは衝突ではなく、本節「同じ元のファイルがプロファイルとアドホック抽出の両方に当たる場合」のとおり`origin=profile`の記録にする
- 出力名の同一性は、書き込み先のファイルシステムそのものに判定させる。計画時に使い捨ての探索ディレクトリを`extracted/`と同じレイアウトで作り、各出力名を排他生成する。**排他生成の失敗そのものが判定結果である**。ホストがその名前を既存のいずれかへ解決したことを意味し、文字列にもファイル番号にも依存しない。探索ファイルには予約したsourceを書き込み、衝突時に読み戻して相手を特定する
- 近似は両方向に外れ、いずれも証拠を損なう。Windowsは名前解決時に末尾のピリオドと空白を落とすため、`same.dat`と`same.dat.`は1ファイルであり、見逃せば一方の証拠が黙って上書きされ、2件のマニフェストエントリが生き残った1つのバイト列を指す。一方、大文字小文字の同一視はボリュームのordinalな写像であってUnicodeのfull case foldingより狭く、`straße.txt`と`strasse.txt`はWindows上でも別ファイルとして共存する。過検出すれば、正しく保存できる証拠名を持つプロファイル全体が拒否される
- 探索ディレクトリは出力先ルート（存在しない場合はその直近の既存の祖先）の内側に作り、判定が実際に書き込むボリュームの上で行われるようにする。`--dry-run`を含め、探索ディレクトリは計画の終了時に削除し、出力先には何も残さない。削除は事後条件であり、成否を確認せずに計画を成功として返してはならない。探索ファイルは予約したsourceのパスを保持するため、残留は出力先へ証拠由来の文字列を置き去りにすることでもある
- ファイル実体の番号（inode）に依存しない。番号を提供しないファイルシステムは想定対象であり、そこで名前同士の比較へ退避すると、ホストが同一視すると分かっている2名を別物として受理してしまう。判定の根拠は排他生成の成否であって、生成された実体について読み取れる属性ではない
- ホストへ問えない場合は、計画を`E_EXTRACT_IO_FAILED`で拒否する。分からないことを「衝突しない」と読み替えてはならない。予約判定は、materializeの上書きから証拠と来歴を守る最後の境界であり、判定できないまま通せば境界が無い状態と等しい
- この拒否は探索のI/O全体に適用する。探索ルートの作成、出力名ごとの親ディレクトリ作成、排他生成、予約したsourceの記録、衝突時のsource読み戻し、探索ディレクトリの削除のいずれが失敗しても同一のエラーコードとする。1箇所でも生の`OSError`が漏れると、操作ログに`error_code`が残らず、CLIも規定の抽出エラーではなく未処理例外として終わるため、失敗種別を機械判定できなくなる（14.2節）
- 削除の失敗は一時的でありうるため、報告の前に短い間隔で再試行する。ただし、他の失敗によって計画が終了しつつある場合は、削除の失敗でその失敗を置き換えない。操作ログとCLIは計画を終わらせた例外から`error_code`を読むため、置き換えれば操作全体の失敗種別が後始末の失敗にすり替わる。この場合の削除失敗は元の例外に付帯情報として残し、CLIの標準エラー出力と操作ログのメッセージの双方へ、元のメッセージに続けて出力する。付帯情報を出力しなければ、証拠由来のsource pathを保持したまま残った探索ディレクトリの存在が利用者にも監査証跡にも残らず、除去も追跡もできない。出力の先頭は常に元のメッセージとし、`error_code`は元の失敗のものを維持する（14.2節）

#### 出力相対パスの安全性

イメージ内の名前は解析対象の証拠であって本ツールが制御する入力ではない。`..`という名前のディレクトリも、`:`を含むファイル名も、破損した／敵対的なファイルシステムが現に持ちうる。これらをそのままホスト側のパス結合へ渡すと解決先が`extracted/`の外になるため、出力相対パスは計画時に検証する。

- 出力相対パスを要素へ分割する際の区切り文字はホストの規則に従う。Windows上では`/`と`\`の双方を区切りとし、それ以外のプラットフォームでは`/`のみを区切りとする
- 各要素について、空要素・`.`・`..`を拒否する
- Windows上ではさらに、`:`を含む要素と、デバイス予約名（`CON`・`PRN`・`AUX`・`NUL`・`COM1`〜`COM9`・`LPT1`〜`LPT9`）を拒否する。Windows固有の規則をWindows上でのみ適用するのは、他プラットフォームでは`aux`も`C:`も正当なファイル名であり、拒否すると正しく書き出せる証拠を落とすためである。区切り文字の判定も同じ理由による。POSIX上で`\`は正当なファイル名文字であり、これを区切りとして解釈すると`a\..\b`という1個のファイル名がtraversalとして拒否される。ホストのパス結合では`extracted/`の外へ出ないため、拒否しても安全性は向上せず証拠だけが失われる
- 拒否したファイルは`W_EXTRACT_UNSAFE_PATH`を記録してスキップし、同一ターゲットの他のファイルの抽出は継続する。判定を計画時に行うため、`--dry-run`の結果にも同じスキップが現れる
- materialize直前に出力先を解決し、当該派生アーティファクトの出力ディレクトリ配下にあることを再確認する。外へ出る場合は`E_EXTRACT_UNSAFE_PATH`で抽出を停止する。計画時の検証を通過していれば到達しない経路であり、ケースディレクトリ外への書き込みは警告して継続してよい種類の事象ではない

#### 短い名前の形の空のファイル

8.3形式の短い名前を作るボリューム（Windowsの既定ではシステムボリューム）に書き出すと、Windowsは書き出したファイルに短い名前を付ける（`EXPAND.EXE-B4BCC1B9.pf` → `EXPAND~1.PF`）。イメージの中に、その短い名前と同じ名前を持つ別のファイル（別のMFTレコード）があると、本節「パス指定規約」の排他生成がこれを衝突とし、計画全体が`E_EXTRACT_PROFILE_INVALID`になる。実例のこうしたファイルは中身が空である。名前が短い名前の形で、かつ空のファイルは、衝突の有無に関わらず抽出しない。判断の経緯はADR-0155。

- 対象は、ファイルの無名ストリームを複製するすべての経路（`paths`・`optional_paths`・`per_user_paths`・`optional_per_user_paths`・`per_user_trees`・アドホック抽出の`--path`）である。名前付きストリーム（`<パス>:<ストリーム>`）を元とするものは判定しない
- 短い名前の形: ファイル名が「基本名」または「基本名`.`拡張子」であり、基本名は8文字以内で`~`と1桁以上の数字で終わり、`~`の前に1文字以上を持つ。拡張子は1〜3文字である。すべての文字が英大文字（ASCII）・数字・`` ! # $ % & ' ( ) - @ ^ _ ` { } ~ ``のいずれかである（`EXPAND~1.PF`・`MANIFE~1`・`INDEX-~1`・`LOGOLD~1.TMP`は該当し、`Expand~1.pf`・`EXPAND~1.JSON`・`ABCDEFG~1`・`EXPAND~.PF`・`SYSTEM`は該当しない）。Windowsが作る短い名前は大文字で、基本名が必ず`~<数字>`で終わる。`SYSTEM`・`NTUSER.DAT`のように元から8.3に収まる名前は、それ自体が短い名前であり、別の短い名前を持たないため衝突の相手にならない
- 空: 無名ストリームが0バイトで、かつデータを持つ名前付きストリームが無い。名前付きストリームにデータがあれば抽出する。名前付きストリームを確かめられない（属性やストリームを読めない）ファイルは空とみなさず、通常どおり抽出する。抽出全体は止めない
- 名前の照合は大文字小文字を区別する（ボリュームのファイルシステムに依らない）
- 判定は計画時に行う。外したファイルは`W_EXTRACT_EMPTY_SHORT_NAME`（パーティションと元のパス）を記録し、同じターゲットの他のファイルの抽出を続ける。`--dry-run`の結果と`extract_manifest.json`の`warnings[]`にも現れ、`files[]`には載らない
- パターンが一致したファイルがすべてこの規則で外れた場合は、`W_EXTRACT_TARGET_MISSING`を記録しない（`W_EXTRACT_UNSAFE_PATH`で外れた場合と同じ）
- 外す理由は中身が無いことである。存在・名前・時刻・MFTのエントリの番号は`$MFT`（`mft_entries`）に残る。元のボリュームに実在したファイルであり、イメージの破損とはみなさない
- これ以外の衝突は従来どおりに扱う。プロファイルのファイルの衝突は本節「パス指定規約」のとおり計画全体を拒否し、アドホック抽出のファイルの衝突は本節「アドホック抽出の出力名の衝突」のとおり`W_EXTRACT_OUTPUT_COLLISION`で外して続ける
- この規則を入れる前に、こうしたファイルを記録した抽出物は、同じイメージ・同じプロファイルのまま再抽出すると、記録済みのファイルの組と今回の組が一致せず、15.9節の照合が`E_EXTRACT_HASH_MISMATCH`で止める。この規則で取り出し直すには、新しいケースで抽出するか、該当の派生アーティファクトを削除してから抽出する（15.9節「削除時の扱い」）。本節「NTFSの有効データ長」の規則を入れたときと同じである

#### 代替データストリーム（ADS）の指定

`<path>:<stream>`形式でNTFSの代替データストリームを指定する。`$UsnJrnl:$J`と`$Secure:$SDS`は無名ストリーム側にデータを持たないため、この記法なしでは抽出できない。

ストリーム名には**リテラル指定**と**glob指定**の2形態があり、両者は「何を要求しているか」が異なるため出力名規則も0件時の扱いも分ける。

| 形態     | 例                         | 意味                                                    |
| -------- | -------------------------- | ------------------------------------------------------- |
| リテラル | `/$Secure:$SDS`            | 名前の分かっている特定のストリーム1本を要求する         |
| glob     | `/Windows/Prefetch/*:*.pf` | 条件に合うストリームを探索する（0件も正常な回答である） |

- リテラル指定の`extracted/`上のファイル名は**ストリーム名**とする（`/$Extend/$UsnJrnl:$J` → `$J`、`/$Secure:$SDS` → `$SDS`）。パス区切りに使えない`:`をファイル名へ持ち込まず、3.1.1節の別名解決表の主名と一致させるためである
- glob指定の`extracted/`上のファイル名は**`<ベースファイル名>__<ストリーム名>`**とする（`/Windows/Prefetch/HOST.TXT:PAYLOAD.EXE-A1B2C3D4.pf` → `HOST.TXT__PAYLOAD.EXE-A1B2C3D4.pf`）。globは複数のベースファイルから同名ストリームを拾いうるため、ストリーム名だけでは出力名の一意性がデータ依存になる。またADS上のアーティファクトは「どのファイルに寄生していたか」自体が調査対象であり、ベースファイル名を出力名から落とすべきではない
- 無名ストリームを明示する`::$DATA`表記は受理しない（既定の挙動と重複するため）
- 適用先ボリュームの`fs_type`が`ntfs`でない場合、当該ターゲットを`W_EXTRACT_TARGET_MISSING`として理由付きでスキップし、抽出は継続する（`--partition`を指定しないアドホック抽出の警告は、本節「アドホック抽出（プロファイル非依存）」がまとめる）。判定は「NTFSであること」を要求する形で行い、既知の非NTFSファイルシステムを列挙して拒否する形にはしない。列挙方式ではFAT・exFAT・ReFS・判別不能なボリュームが検査を通過し、その後に一致0件として黙って落ちるため、利用者へ理由が届かない
- 1ボリュームでADSが使えないことは抽出全体の失敗ではない（15.11節「1ボリュームの失敗で抽出全体を失敗にしない」）。プロファイル自体は妥当であり、`E_EXTRACT_PROFILE_INVALID`はスキーマ違反にのみ用いる
- リテラル指定した対象ストリームが存在しない場合の扱いは通常のパスと同じで、`W_EXTRACT_TARGET_MISSING`を記録して継続する
- プロファイルのターゲットにおいてglob指定が0件だった場合は**warningを記録しない**。「該当するストリームが無い」は探索の正常な結果であって欠落ではなく、本節「プロファイル選択」が`W_EXTRACT_NO_MATCHING_PROFILE`を`status.json`へ集約しない理由と同じである。正常系のイメージで毎回出るwarningは、利用者がwarning全体を読み飛ばす訓練になる。本節「アドホック抽出」の`--path`は逐次利用者が指定するものであり0件であること自体が回答となるため、従来どおり`W_EXTRACT_TARGET_MISSING`を記録する
- ストリームの照合はベースファイル側と同じくNTFSの意味論に従いcase-insensitiveとする（ストリームglobはNTFS以外では成立しないため常にcase-insensitive）

#### ADSに記録されるPrefetch

ADS上に置いた実行ファイル（`C:\work\host.txt:payload.exe`）を実行すると、Windowsは「実行ファイル名 + `-` + パスハッシュ + `.pf`」というPrefetch名を組み立てるため、`C:\Windows\Prefetch\HOST.TXT:PAYLOAD.EXE-A1B2C3D4.pf`を作成しようとする。この名前は`:`を含むため、NTFSはこれを**ベースファイル`HOST.TXT`の名前付きストリーム`PAYLOAD.EXE-A1B2C3D4.pf`**として作成する。結果、Prefetch本体はADS側に入り、無名ストリームは0バイトのまま残る。

`/Windows/Prefetch/*.pf`はベースファイル名（`HOST.TXT`）にしか照合されず`.pf`で終わらないため、この形のPrefetchには到達できない。ホストファイル名もパスハッシュも事前に分からないためリテラル指定も不可能であり、ストリーム名globが必要になる理由がここにある（`docs/adr/0003-ads-stream-glob-in-extract-profiles.md`）。

出力名は`.pf`で終わるため、`prefetch_dir`へ通常のPrefetchと同じディレクトリへ materialize すれば、`prefetch_execution`のRunner（SccaPrefetchRunner）は変更なしにこれを解析する。ベースファイル名は出力名と`extract_manifest.json`の`files[].source_path`の双方に残る。

#### レジストリのトランザクションログ

レジストリハイブは書き込み途中の状態でディスク上に存在しうる。稼働中のホストから取得したイメージ、および正常終了していないホストのイメージでは、ハイブヘッダの一次／二次シーケンス番号が一致しない**dirty**な状態となり、最新の変更はハイブ本体ではなくトランザクションログ（`<ハイブ名>.LOG1` / `.LOG2`）にのみ存在する。

RECmd・AmcacheParserは、dirtyなハイブを検出すると**同一ディレクトリにある同名のトランザクションログを既定でリプレイしてから解析する**（`--nl`はこの挙動を無効化するオプションであり、指定しない）。ツールが探す名前は`<ハイブのファイル名>.LOG1` / `.LOG2`で、2026.10からはWindows以外の実行環境でも大文字小文字を区別しない（8章「トランザクションログの名前（RECmd・AmcacheParser）」）。ログが同伴していない場合、両ツールは当該ハイブの解析を**中止する**。失われるのは未フラッシュの変更分だけではなく、そのハイブから得られるはずだった全レコードである。

```text
Registry hive is dirty and no transaction logs were found in the same directory!
LOGs should have same base name as the hive. Aborting!!
```

このとき出力ファイルは作られない。2026.5までの両ツールは終了コード0で終わり、ログの欠落は解析の失敗としてではなく**0件の結果**として現れた（実測: RECmd 2026.5.0 / AmcacheParser 2026.5.0）。2026.10からは終了コード1で終わるが、どのハイブかは示さない（8章「EZ Toolsの終了コード」）。Runnerはこの状態をハイブヘッダから検出して可視化する（14章「warning code定義（レジストリ系Runner）」）が、検出できるのは「解析できなかった」ことだけであり、失われた内容は戻らない。同伴の有無で結果が変わるのはツール起動時の引数ではなく入力ディレクトリの中身であるため、トランザクションログはextractステージの抽出対象として表現する。

- `.LOG1` / `.LOG2`はハイブ本体と同じ派生アーティファクト（`registry_dir` / `amcache_dir`）へ、ハイブと同じディレクトリ・同じ基底名で materialize する。`per_user_paths`由来のハイブについても、ユーザーディレクトリ配下の同じ位置へ置く
- 対象はプロファイルが収集するハイブに限定し、`/Windows/System32/config/*.LOG1`のようなディレクトリ単位のglobは用いない。収集しないハイブ（`COMPONENTS`・`DRIVERS`等）のログまで複製することになるためである
- extractステージ自身はリプレイを行わない。リプレイ済みの「クリーンなハイブ」を抽出物とすると、`extracted/`のバイト列がイメージ内の原本と一致しなくなり、3.3節のsha256が原本の同一性を表さなくなる（`docs/adr/0013-registry-transaction-logs-in-extract.md`）
- ログが存在しない場合は通常のパスと同じく`W_EXTRACT_TARGET_MISSING`を記録して継続する。稼働中のWindowsボリュームでは`.LOG1` / `.LOG2`は常に存在するため、欠落は「ハイブのみを別途収集した入力である」ことを示す情報であり、正常系で毎回出る警告にはならない
- `amcache_dir`もディレクトリ型であり（3.1.5節）、他の型と同じく`<artifact_type>/`ディレクトリへ materialize するため、ハイブとログは同一ディレクトリに並ぶ。ハイブの特定は`Amcache.hve`という名前で行い、「ディレクトリ内の唯一のファイル」を前提としない

### サービス用アカウントのハイブ

`registry_dir`は、`config/DEFAULT`（`HKU\.DEFAULT`）と、`systemprofile`・`LocalService`・`NetworkService`の`NTUSER.DAT`と`UsrClass.dat`（それぞれ`.LOG1` / `.LOG2`）も取り出す。SYSTEMやサービスのアカウントで動いたものの`Run`や設定はここにある（ADR-0300）。

- ユーザー名のフォルダーには置かず、`optional_preserved_paths`でボリュームからのパスを保つ（`Windows/ServiceProfiles/LocalService/NTUSER.DAT`）。実在の利用者のフォルダー（`Default`など）と衝突せず、行の`hive_path`でアカウントが分かる。`metadata.user_map`には入らない
- `optional_preserved_paths`は`optional_paths`と同じ照合と検査（ADSの指定を含む）で、出力先だけがボリュームからのパスになる。無くても警告しない。同じファイルに`paths`・`optional_paths`の指定も当たる場合は、こちらを先に適用して1回だけ取り出す。`per_user_paths`が当たるファイルでも同じで、ボリュームからのパスに置き、`metadata.user_map`には入れない。取り出し済みのファイルに当たったパターンは、`W_EXTRACT_TARGET_MISSING`を記録しない。利用者ごとのファイルは`per_user_paths`に書く
- 解析は利用者のハイブと同じバッチとアドホックの検索が読む

### 版によって無い対象（optional_paths）

コピー型のターゲットは、`paths`と並べて`optional_paths`を持てる。書き方（glob・`{dir}`・ADS）、照合、出力先、出力相対パスの安全性と衝突の判定は`paths`と同じである。違いは、見つからないときに`W_EXTRACT_TARGET_MISSING`を記録しないことだけである。

- Windowsの版や役割によって無いのが普通の対象に使う。XP以前の`INFO2`、Windows 7までの`RecentFileCache.bcf`、Windows Serverだけの`LogFiles/Sum/*`（UAL）、Windows 11 26H1以降のAmcacheのデータベースがこれにあたる。これらを`paths`に置くと、その版でないボリュームを抽出するたびに警告になり、本来の欠落の警告を埋もれさせる
- 普通はあるはずの対象（`*.evtx`、`Prefetch/*.pf`、レジストリのハイブとログ、`$UsnJrnl:$J`等）は`paths`に残す。無いことが、消された・無効にされた手がかりになるためである
- ユーザーごとの対象には`optional_per_user_paths`を使う。書き方と展開は`per_user_paths`と同じで、違いはどのユーザーにも一致しないときに`W_EXTRACT_TARGET_MISSING`を記録しないことだけである。スタートアップやダウンロードのLNKは、無いのが普通である
- 版を調べて警告を出し分けることはしない。版と対象の対応を保守し続ける必要があるためである。どちらに置くかは、プロファイルを書く側が対象ごとに決める
- 何を探したかは、抽出マニフェストのボリュームごとの`profile_name`と`profile_sha256`が示すプロファイルから分かる。見つからなかったことを別に記録しない（`per_user_trees`のディレクトリが無い場合と同じ）
- 読めない・取得できない（NTFSでない等）場合の警告は、`paths`と同じく記録する。記録しないのは「見つからない」ことだけである
- ターゲットは`paths`か`optional_paths`の少なくとも一方、または`per_user_paths`・`optional_per_user_paths`・`per_user_trees`を持つ。`optional_paths`だけのターゲットもよい（`recentfilecache_dir`・`ual_dir`）

### 永続化に使われるファイル

起動やログオンの時に、または対象のソフトを開いた時に自動で実行・読み込まれるファイルのうち、定型の解析が読まないものを、既定のプロファイルで`file_collection`に取り出す（ADR-0296）。`run`のタスクは増えず、中身は証拠ファイルの参照（`list_evidence_files`・`read_evidence_file`・`search_strings`）とアドホックの解析で読む。

| 場所 | 取り出すもの |
| ---- | ------------ |
| スタートアップフォルダー（全ユーザー共通と各ユーザー） | 全ファイル |
| PowerShellのプロファイル（Windows PowerShellと7、全ユーザー用・各ユーザー用・SYSTEM） | `*profile.ps1`。OneDriveへ移されたドキュメントのフォルダーも含む（名前は表示言語で変わるので、`OneDrive*`の直下は`*`にする） |
| Windows Terminal | `settings.json` |
| グループポリシーのスクリプト | ローカルのグループポリシーと、DCのSYSVOLの`Scripts`・`scripts`フォルダーの全ファイル |
| Office | Wordの`STARTUP`、Excelの`XLSTART`（利用者とOfficeのインストール先）、`AddIns`、`Normal.dotm`、Outlookの`VbaProject.OTM` |

- すべて`optional_paths`・`optional_per_user_paths`に置く。どれも無いのが普通であり、警告しない。1つも無ければ`file_collection`は登録しない
- スタートアップの`.lnk`は`lnk_dir`にも取り出す。`lnk_dir`はLECmdが読む入力、こちらはフォルダーの中身の一覧であり、同じファイルを2か所に置く
- 大きさと件数の上限は設けず、範囲を上の場所に限る。SYSVOLはポリシーの`Scripts`と`domain/scripts`（NETLOGON）だけで、ポリシーの他の設定は取り出さない。`domain/scripts`に配布物が置かれたDCでは、その分だけ抽出に時間と容量がかかる
- `SYSVOL`の下の`sysvol`はジャンクションなので指定しない。既定の場所（`/Windows/SYSVOL`）から移したSYSVOLは取り出さない
- 値の解析と悪性の判定はしない。マクロの解析は別に扱う
- 表の「Office」のファイルは、`office_macro_dir`にも同じ相対パスで取り出す（10.18節）。`lnk_dir`と同じ二重の配置で、`user_map`も同じように作る。このディレクトリが無いケースは、ディスクイメージの取り出しをやり直す。任意の文書は`extract --path <glob> --as-artifact-type office_macro_dir`か`add-artifact`で指定する

### 読み物の資料

定型の解析を持たないテキストのうち、調査で読むものを`file_collection`に取り出す（ADR-0300）。置き方は「永続化に使われるファイル」と同じで、無くても警告しない。

| 場所 | 取り出すもの |
| ---- | ------------ |
| `ProgramData`と各ユーザーのWER（`ReportQueue`・`ReportArchive`） | `Report.wer`だけ。ダンプは取り出さない |
| `Windows/INF` | `setupapi*.log`。記録の時刻は端末の現地時刻である |
| `System32/drivers/etc` | 直下の全ファイル（`hosts`など） |
| 各ユーザーのドキュメント（OneDriveへ移されたものを含む） | `Default.rdp` |

`Report.wer`と`Default.rdp`はUTF-16LEである（`Report.wer`はBOMが無い）。どちらも`read_evidence_file`はテキストと判定する。

### リモート操作ツールのログ

AnyDesk・TeamViewer・Splashtop・RustDesk・Ateraの指定のログと、ScreenConnectの`user.config`だけを、ボリューム上の配置を保って`remote_access_dir`に取り出す（ADR-0307）。起点の場所と対象のファイルは10章10.22節を正本とする。

### 木の複製（per_user_trees）

ブラウザのプロファイルは入れ子のディレクトリに多数のファイルを持つ（`Default/Network/Cookies`、`Profile 1/Extensions/<ID>/<版>/manifest.json`等）。ファイル名だけへ平坦化すると名前が衝突し、どのプロファイルのファイルかも失われる。`per_user_trees`は、ユーザーごとのディレクトリを木ごと複製する。判断の経緯はADR-0093。

- 各要素は`{username}`を1つ含む、ディレクトリのパスである（globは使えない）。`{username}`の展開は`per_user_paths`と同じである
- 指したディレクトリの下のすべてのファイルを、`<username>/<ユーザーのホームからの相対パス>`へ複製する。`/Users/{username}/AppData/Local/Google/Chrome/User Data/Default/History`は`<username>/AppData/Local/Google/Chrome/User Data/Default/History`になる。抽出した木が、収集キットで集めた同じ木と同じ形になるようにするためである。ブラウザの種類はこの相対パスで決まる（10.11節「プロファイルとブラウザ」）
- 列挙は`ImageSource`が返すとおりに行い、ファイルを選ばない（キャッシュ・LevelDB等、Runnerが読まないファイルも複製する）。ADSは複製しない
- 指したディレクトリが無いユーザーは何も複製せず、警告しない（ブラウザを使わないユーザーは正常である）。どのユーザーにも無い要素も警告しない
- 出力相対パスの安全性（本節「出力相対パスの安全性」）・短い名前の形の空のファイルの除外（本節「短い名前の形の空のファイル」）・衝突の判定（本節「パス指定規約」）・読み出し長の検証（15.5節）・MAX_PATHの検査（15.5節）は、他のコピー型と同じく各ファイルに適用する。木を保つため、ファイルの深さはプロファイルの構造のまま深くなる。Windowsの標本ではホームからの相対パスが最大約180文字であり、ケースディレクトリの位置によっては`LongPathsEnabled`が要る
- `per_user_trees`を含むターゲットにも、他のキー（`paths`・`per_user_paths`）を併記できる。`{dir}`は使えない
- `metadata.user_map`は`per_user_paths`と同じく自動生成する（`folder`はユーザー名）

### user_mapの自動生成

`per_user_paths`・`optional_per_user_paths`・`per_user_trees`は展開時にどのユーザーに属するファイルかを把握できるため、抽出器は派生アーティファクトの`metadata.user_map`（4.3節）を**自動生成する**。パスは4.3節の規約どおり、当該派生アーティファクトの`path`を基準とした相対パスとする。

自動生成した`user_map`は後から利用者が`case.yaml`を編集して追記・修正してよい。ただし`extract --force`による再抽出時は自動生成値で上書きするため、手動補正は失われる（自動生成と手動値のマージは行わない。マージ規則を持つと「なぜこのユーザー相関になったか」の説明可能性が下がるため）。保持したい場合は再抽出前に控えを取る。

### アドホック抽出（プロファイル非依存）

抽出プロファイルの対象外にあるファイル（攻撃者が残したスクリプト、Runner未対応のテキストログ等）を`extract --path <glob>`で取り出す。MCPの証拠ファイル参照は**materialize済みのファイルのみ**を対象とするため（`docs/mcp/06-evidence-access.md`）、イメージ内にあるがプロファイルが拾っていないファイルへ到達する唯一の手段が本モードである。MCPサーバが`ImageSource`を直接開く方式は、コンテナアクセスとFDE鍵の取り扱いを本ステージに閉じ込める15.1節・15.8節の方針に反するため採らない。

- `--path`はボリュームルートからの絶対パス（glob可）を指定する。パス指定規約は本節「パス指定規約」に従う
- `--path`指定時は`detect.require_paths`によるプロファイル選択を行わない。`--profile`との併用は拒否する
- `--partition`を指定しない場合、各`--path`は抽出の対象になるすべてのボリュームで探す。このとき`W_EXTRACT_TARGET_MISSING`は、どのボリュームでも何にも一致しなかった`--path`についてだけ、ボリュームを付けずに1回記録する（`W_EXTRACT_TARGET_MISSING: <パターン>`）。あるボリュームで一致すれば、他のボリュームで一致しないことは警告しない。ADSの指定をNTFSでないボリュームで飛ばしたこと（本節「代替データストリーム（ADS）の指定」）も、そのボリュームで一致しなかったものとして扱い、ボリュームごとには警告しない。どのボリュームでも一致しなかった場合は、1回の警告に、NTFSでないため飛ばしたボリュームがあったことを含める。ファイルシステムを読めないボリュームの`W_EXTRACT_UNSUPPORTED_FS`は従来どおり記録する。`--partition`を指定した場合は、そのボリュームで一致しなかった`--path`と、NTFSでないボリュームでのADSの指定を、従来どおりボリューム付きで記録する。ボリュームごとに一致しないことを並べると、どこにも無いパスが、並んだ警告に埋もれるためである（ADR-0190）
- 生成する派生アーティファクトの型は`--as-artifact-type`で指定し、省略時は`file_collection`（3.1節）とする。`file_collection`はRunnerを持たないため`run`のタスクは増えない
- 出力先はプロファイル由来の抽出物と同じ`extracted/<disk_artifact_id>/<partition_key>/<artifact_type>/`とする
- 出力相対パスは、一致したファイルのボリュームルートからのパスから先頭の`/`を除いたものとし、ディレクトリ構造を保つ（`/Users/alice/AppData/Local/Temp/update.ps1` → `Users/alice/AppData/Local/Temp/update.ps1`）。プロファイルの`paths`のようなファイル名への平坦化は行わない。ディレクトリを保つので、別のディレクトリにある同じ名前のファイルは衝突しない。ADSは、ストリーム名をglobで指定したかに依らず`<パス>__<ストリーム名>`とする。複数の`--path`が同じファイル（ADSは同じストリーム）に一致した場合は1件として抽出する。出力名の衝突は下記「アドホック抽出の出力名の衝突」のとおり判定する
- `extract_manifest.json`の`derived_artifacts[].files[].origin`で`profile`と`adhoc`を区別する（15.6節）。`--as-artifact-type`がプロファイル由来の型と一致する場合、両者は同一の派生アーティファクト1件へ統合され、由来はファイル単位でのみ保持される
- `--force`によるプロファイル再抽出は`origin=profile`のファイルのみを再生成対象とし、`origin=adhoc`のファイルは削除しない。調査中に個別取得したファイルがプロファイル再適用で失われないようにする
- `--path`は記録済みのアドホック集合へ**追加**する。`volumes[].adhoc_patterns[]`は当該ボリュームで現に有効なアドホック要求の和集合であり、1回で複数の`--path`を並べても複数回に分けて実行しても、記録されるパターンの集合は同じになる。ただし、出力名が衝突する2つのファイルのどちらが残るかは、先に記録されたファイルが優先されるため、分け方で変わりうる（下記「アドホック抽出の出力名の衝突」）。既存の抽出物を壊さないため`--confirm`を要求しない（11章「`--force`なしのextractは既存データを破壊しない」）
- 記録の撤回は`--drop-adhoc`（全撤回）と`--drop-path`（指定パターンのみ撤回）が担い、いずれも`--confirm`を必須とする（15.9節）
- `{username}`展開は行わない。ユーザー配下は`--path /Users/*/...`のようにglobで直接指定する。したがって`metadata.user_map`の自動生成も行わない

#### アドホック抽出の出力名の衝突

アドホック抽出も、出力名の同一性を書き込み先のファイルシステムに判定させる（本節「パス指定規約」の排他生成）。ディレクトリを保っても、通常のファイル`host__payload`とADS`host:payload`、大文字小文字を区別するボリューム（ext4・XFS）の`Foo`と`foo`を区別しない解析ホストへ書く場合、Windowsが名前の末尾のピリオドと空白を落とす場合、同じ型に統合したプロファイルの出力（平坦化した`SYSTEM`）とボリュームの直下の`/SYSTEM`は、同じ出力名になる。判定しなければ、materializeが後のファイルで前のファイルを上書きし、マニフェストの2件が1つのバイト列を指す。判断の経緯はADR-0152。

- 予約の範囲は出力ディレクトリ（同一ボリューム×同一`artifact_type`）とし、今回の計画のファイルに加えて、その出力ディレクトリに記録済みで今回の実行の後も残るファイル（`origin=profile`のファイルと、撤回しない`origin=adhoc`のファイル）を含める。通常の`--path`は記録済みのパターンを計画し直さないため、今回の計画どうしを比べるだけでは、前回までに抽出したファイルとの衝突を見落とす
- 予約の順は、記録済みのファイル、続いて今回のファイルを元のパス（ADSは`<パス>:<ストリーム>`）の昇順とする。記録済みのファイルが常に優先され、後から足したパターンが既存の証拠を上書きしない。このため、衝突する2つのファイルは、1回の`--path`で同時に指定すれば元のパスの昇順で先のものが、別々に指定すれば先に抽出したものが残る。`--drop-path`・`--drop-adhoc --path`による撤回と再抽出でも、撤回の前に記録されていて今回も一致したファイルを先に予約する。どのパターンを撤回したかによって、残るファイルが入れ替わらないようにするためである
- 衝突した今回のファイルは抽出せず、`W_EXTRACT_OUTPUT_COLLISION`を記録して、他のファイルの抽出を続ける。警告には出力相対パスと、両方の元のパスを含める。プロファイルは計画全体を拒否するが、アドホック抽出は調査中に逐次指定するものであり、1件の衝突で要求全体を止めない。外したファイルは、別の`--as-artifact-type`（既定の`file_collection`等）で取り出せる。暗黙の改名・連番の付与は行わない（本節「パス指定規約」と同じ理由）
- 排他生成の相手が同じ元のファイル（ADSは同じストリーム）である場合は衝突としない

#### 同じ元のファイルがプロファイルとアドホック抽出の両方に当たる場合

`preserve_paths`のターゲットはアドホック抽出と同じ出力相対パス（ボリューム相対パス）を使うため、同じ型に統合した場合、同じ元のファイルが両方の由来に当たりうる。このファイルは`origin=profile`の記録1件として持つ。

- アドホック抽出は、同じ出力ディレクトリに同じ元のファイルの`origin=profile`の記録があれば、記録を変えない。要求としては抽出済みとして扱う（15.10節）。実体があれば取り直さない。`prune-extracted`の後で実体が無ければ、15.9節の再抽出と同じく取り直して記録済みの`sha256`と照合し、記録は`origin=profile`のまま残す
- プロファイルの抽出は、同じ元のファイルの`origin=adhoc`の記録があれば、`origin=profile`の記録に置き換える。アドホックの記録のままにすると、`--drop-adhoc`・`--drop-path`がプロファイルの出力として必要なファイルを消す
- したがってアドホックの撤回は`origin=profile`のファイルを消さない。一方、プロファイルの変更によって`--force`の再抽出がそのファイルを出力しなくなった場合は、アドホックのパターンが残っていても記録と実体が消える。パターンは記録済みなので同じ`--path`はno-opになる（15.10節）。取り直すには`--path <パターン> --force`とし、`origin=adhoc`の記録として抽出する

### プロファイル選択

各ボリュームに対し、`detect.require_paths`が全て存在するプロファイルを適用する。一致するプロファイルがないボリュームはスキップし`W_EXTRACT_NO_MATCHING_PROFILE`を記録する。ただし一致しないNTFSボリュームには、`unmatched_volumes: true`を持つ未確保領域の文字列のターゲットだけを当てる（本節「プロファイルが一致しないNTFSボリューム」）。この場合も警告は記録する。

一致しないボリューム（EFIシステムパーティション、回復パーティション、Linuxの`/boot`、データ専用ボリューム等）は「OSがインストールされていないボリューム」であって異常ではないため正常系として頻出する。このため本warningは`--dry-run`および`operations_log.sqlite`には記録するが、`status.json`の`warnings`へは集約せず、`extract`全体の結果表示で「スキップしたボリューム数」として要約する。スキップと数えるのは何も作らないボリュームであり、`unmatched_volumes`で`unallocated_strings`を作るボリュームは、警告を記録してもスキップに数えない（`--dry-run`の`volumes[]`でも同じ）。

## 15.5 `extracted/`ディレクトリ構造

抽出物は一時領域ではなく、**ケースディレクトリ配下の派生証拠ストア**として永続化する。派生アーティファクトを`case.yaml`へ登録する以上、その`path`が指す先は一時領域であってはならない。

```text
/cases/IR-2024-001/
├── case.yaml
├── status.json
├── operations_log.sqlite
└── DC01/
    ├── extracted/                        ← 派生証拠ストア（解析入力）
    │   └── disk_image-001/
    │       ├── extract_manifest.json
    │       ├── p2/
    │       │   ├── evtx_dir/
    │       │   │   └── Security.evtx
    │       │   ├── registry_dir/
    │       │   │   ├── SYSTEM
    │       │   │   └── jdoe/NTUSER.DAT
    │       │   └── prefetch_dir/
    │       └── p2-vss3/
    │           └── registry_dir/
    ├── evtx_dir-001/                     ← 派生アーティファクトの解析結果
    │   └── event_timeline/
    │       ├── _meta.json
    │       ├── raw/
    │       └── normalized.sqlite
    └── registry_dir-001/
        └── ...
```

- `extracted/`は解析結果（`raw/`・`normalized.sqlite`）とライフサイクルが異なるため、`<artifact_id>/`と同階層の独立ディレクトリとする
- `extracted`は`artifact_id`として使用できない予約語とする（`add-artifact --artifact-id extracted`は拒否する。`dumped`・`_host_values.json`も同じ。4章「識別子の形式」）
- ユーザー別ファイルは`<artifact_type>/<username>/`配下へ配置し、4.3節の`user_map`が`folder`指定で表現できる形にする

### 読み出し長の検証

計画時にサイズが判明しているファイルは、コピー完了後に実際に読み出したバイト数と照合する。一致しない場合は`W_EXTRACT_PARTIAL_READ`を記録し、書きかけの出力を削除して当該ファイルを結果から外す。イメージの読み出しが例外で失敗した場合と同じ扱い（本節「抽出先の書込失敗」）であり、警告には期待サイズと実測サイズの双方を残す。

例外を伴わない早期EOFを成功として受け入れ、記録サイズを実測値で上書きすると、「元は何バイトのはずだったか」という情報がどこにも残らない。切り詰められた証拠が完全なコピーとして公開され、そのsha256は切り詰めコピーの再現には使えても、欠損の検出には使えない。

サイズが不明のまま計画されるもの——ADSはストリーム長が読み出すまで分からない（本章「代替データストリーム（ADS）の指定」）——は照合の対象外とし、実測値をそのまま記録する。

### 抽出先の書込失敗

`W_EXTRACT_PARTIAL_READ`の許容と継続は、ソース（イメージ）が読めなかった場合に限る。stagingのファイル開設と、close時のフラッシュを含むその後の書込みは抽出先の書込であり、これらが失敗した場合は`extract`全体を中断し、何も公開しない。抽出先の書込失敗を部分読取の警告へ変えると、必要な証拠を欠いた派生アーティファクトが通常の成功として解析へ渡るため、警告による継続の理由にならない。

- 14.2節「容量不足の判定」で容量不足と判定される場合は`E_DISK_FULL`、それ以外の抽出先の書込失敗は`E_EXTRACT_IO_FAILED`とする
- 中断ではstagingを削除し、前回公開済みの`extracted/`と`case.yaml`を変えない（本節「キャンセル時の公開境界」と同じ境界）
- キャンセルの例外を部分読取の警告へ変換しない
- 生成型ターゲット（本章「未確保領域の文字列」）も、生成失敗を`W_EXTRACT_GENERATE_FAILED`として飛ばす広い扱いを維持するが、キャンセルと容量不足は上位へ伝える。容量不足は前項と同じく`E_DISK_FULL`で抽出全体を中断する

### キャンセル時の公開境界

`extract`は最終の`extracted/<disk_artifact_id>/`へ直接書き込まない。操作IDごとのstagingディレクトリへ全ファイルをmaterializeし、ファイルhash・`extract_manifest.json`・派生アーティファクト登録の準備が完了した時点で最終パスへ公開する。公開前にキャンセルされた場合はstagingを削除し、`case.yaml`および最終`extract_manifest.json`を変更しない。

公開は次の順序で行う。ディレクトリのrenameは同一ファイルシステム内で行い、旧結果を削除してから新結果を置く順序は禁止する。

1. staging内に抽出ファイルと`extract_manifest.json`を完成させ、個別ファイルhashと派生アーティファクトのツリーハッシュを確定する
2. 旧最終ディレクトリがあれば、同階層の操作ID付きbackupへrenameする
3. stagingを最終ディレクトリへrenameする
4. 最終`extract_manifest.json`を正本として派生アーティファクト定義を`case.yaml`へ原子的に反映する
5. `case.yaml`保存成功後にのみbackupを削除する
6. 派生アーティファクトごとの整合性表（3.3節）を書く。表の元になる走査は手順1のhash確定と同一であり、ツリーハッシュが`case.yaml`の記録値と一致するものだけを書く。書き込みの失敗は公開の成否を変えず、強制終了で書かれなかった表は次の`run`・`reanalyze`の実行前検証が書き直す

手順2〜4で通常の例外またはキャンセルを検出した場合、新最終ディレクトリを除去してbackupを元へ戻す。プロセス強制終了では複数パスを単一トランザクションで更新できないため、次回の`extract`開始時に以下の回復をケース実行ロック内で行う。

- backupだけが存在する: backupを最終ディレクトリへ戻す
- backupと新最終ディレクトリが存在する: 新マニフェストと抽出物のhashを検証し、妥当ならマニフェストから`case.yaml`の派生定義を再構築してbackupを削除する。妥当でなければ新最終ディレクトリを除去してbackupを戻す
- backupがなく、最終マニフェストは妥当だが`case.yaml`の派生定義が欠落・不一致: マニフェストから派生定義を再構築する。初回抽出の手順3直後に強制終了した場合がこれに当たる
- 残留staging: 公開済み最終ディレクトリとして採用せず削除する

回復時の再構築は`source_artifact_id`と`source_sha256`が現在の抽出元に一致し、各派生アーティファクトの実体hashがマニフェスト記録値に一致する場合に限る。不一致は`E_EXTRACT_HASH_MISMATCH`とし、誤った派生定義を登録しない。冪等性によるno-op判定は、この回復と`case.yaml`整合性確認が完了した後にだけ行う。

`metadata.user_map`は`case.yaml`整合性確認の対象に含めず、再構築時も`case.yaml`側の既存値を保持する。`user_map`は利用者が手動補正してよい値であり（15.4節）、自動生成値による上書きは`--force`による再抽出時に限られる（11章）。手動補正の存在を「派生定義の不一致」と判定すると、`--confirm`を要求しない通常の再実行が補正を消してしまう。

この境界はフォアグラウンド実行とバックグラウンド実行の双方に適用する。キャンセルの到達範囲は実行形態に依存しない（7章「検出経路」）ため、フォアグラウンド実行だけが中断時に中途半端な`extracted/`を残すことは許されない。

代償として、`--force`による再抽出中は旧`extracted/`と新stagingが同時に存在し、当該アーティファクトの容量が一時的に2倍必要になる。中断された再抽出が旧結果を失わせないことを、この一時的な容量より優先する。

公開後に`case.yaml`を書き込む操作は、ケース実行ロックを保持する抽出プロセスだけが行う。これによりキャンセル後の再実行は、途中ファイルや未登録の派生アーティファクトを観測せず、最初から抽出を実行できる。キャンセル要求の検出位置と完了条件は7章を正本とする。

### Windowsにおけるパス長（MAX_PATH）

`extracted/`配下は階層が深く抽出されるファイル名も長くなり得るため、Windowsの`MAX_PATH`（260文字）を超える可能性がある。

```text
<cases_dir>\<case_id>\<host_id>\extracted\<disk_artifact_id>\<partition_key>\<artifact_type>\<username>\<filename>
```

典型例は150〜200文字に収まるが、`cases_dir`が深い（`OneDrive - <組織名>\`配下等）、`case_id`・`host_id`が長い（利用者指定のため上限がない）、元ファイル名が長い（`lnk_dir`のLNKは元ファイル名を反映する）が重なると超過し得る。

`\\?\`プレフィックスは根本的解決にならない。自プロセスのI/Oでは有効だが、`extracted/`の存在意義は外部ツール（MFTECmd・hayabusa・EZ Tools等）へパスを渡すことにあり、長パスを扱えるかは各ツールのマニフェスト（`longPathAware`）と内部実装に依存する（`\\?\`付きの引数で壊れるツールもある）。OS側の`LongPathsEnabled`（`HKLM\SYSTEM\CurrentControlSet\Control\FileSystem`、Windows 10 1607以降、要管理者）を有効にしてもアプリケーション側のマニフェストopt-inが別途必要なため、第三者ツールは救われない。

したがってアーキテクチャで回避せず、**extract実行時の検査**で扱う。

- `extract`は抽出前に生成予定パスの最大長を算出する
- Windowsホストで最大長が260を超える場合、`LongPathsEnabled`レジストリ値を確認する
  - 無効: `E_EXTRACT_PATH_TOO_LONG`で拒否し、`cases_dir`をより浅い場所へ移すか`case_id`/`host_id`を短くするよう促す
  - 有効: `W_EXTRACT_LONG_PATH`を記録して続行する。外部ツールが長パス非対応の場合はRunner実行時に`TOOL`カテゴリの失敗として顕在化する
- `--dry-run`出力に算出した最大パス長と超過有無を含める
- AtoAmi自身のファイルI/O（抽出書き込み・sha256計算）では`\\?\`を使用してよいが、外部ツールへ渡す引数には付与しない

### スナップショット世代間の重複排除（ハードリンク共有）

スナップショットを抽出対象に含めた場合、世代間で内容が同一のファイルが大量に生じる。これらは**ハードリンクで実体を共有する**。

- 判定はsha256の一致で行う。同一`extracted/<disk_artifact_id>/`配下に抽出済みの同一sha256ファイルがあれば、コピーせずハードリンクを作成する
- 実体を持つ側（リンク先）はライブボリューム、存在しない場合は最も古い世代とし、決定的に選択する
- 作成できない場合はコピーへフォールバックし`W_EXTRACT_HARDLINK_UNSUPPORTED`を記録する。抽出自体は失敗させない
- `extract_manifest.json`の`files[]`に`link_target`（実体を持つファイルへの`extracted/<disk_artifact_id>/`相対パス。実体側は`null`）を記録する

前提: Windowsでは`os.link`に管理者権限を要さない（シンボリックリンク・ジャンクションは開発者モードまたは管理者権限を要するため採用しない）。同一ボリューム内でのみ作成できるが`extracted/`はケースディレクトリ配下の単一ボリュームに閉じるため制約にならず、FAT32/exFAT/ネットワーク共有上ではフォールバックが働く。3.3節のsha256は各ファイルの内容から算出するため実体共有の有無に影響されず、`prune-extracted`および世代単位の削除はリンクカウントを減らすだけで他世代を破壊しない。全Runnerは入力を読み取り専用として扱うため、実体共有によって解析結果が相互に影響することもない。

## 15.6 抽出マニフェスト（extract_manifest.json）

抽出の再現性と完全性検証のため、`extracted/<disk_artifact_id>/extract_manifest.json`を生成する。

| パス                                           | 型            | 必須 | 説明                                                                                   |
| ---------------------------------------------- | ------------- | ---- | -------------------------------------------------------------------------------------- |
| `schema_version`                               | string        | 必須 | スキーマバージョン                                                                     |
| `case_id` / `host_id`                          | string        | 必須 | 文脈                                                                                   |
| `source_artifact_id`                           | string        | 必須 | 抽出元`disk_image`の`artifact_id`                                                      |
| `source_sha256`                                | string        | 必須 | 抽出元イメージのsha256（`case.yaml`と一致すること）                                    |
| `extracted_at`                                 | datetime(UTC) | 必須 | 抽出実行時刻                                                                           |
| `tool`                                         | object        | 必須 | `{"name": "dissect.target", "version": "..."}`                                         |
| `profiles[]`                                   | list[object]  | 条件 | 適用済みプロファイルの`{name, sha256}`。アドホックのみは空配列                         |
| `volumes[]`                                    | list[object]  | 必須 | 処理したボリューム一覧（`VolumeRef`のシリアライズ）                                    |
| `volumes[].profile_name`                       | string        | 任意 | 当該ボリュームの記録を最後に作ったプロファイル抽出が当てたプロファイルの名前。当てるものが無ければnull。アドホック抽出は前の値を引き継ぐ |
| `volumes[].profile_sha256`                     | string        | 任意 | そのプロファイルの`sha256`。プロファイル抽出が当てるものが無かったボリュームは空文字列。nullまたは項目が無いのは「分からない」で、当てるものが無いこととは区別する（15.10節「冪等性」） |
| `volumes[].adhoc_patterns[]`                   | list[string]  | 必須 | 当該ボリュームで現に有効なアドホック`--path`集合。プロファイル抽出のみなら空配列       |
| `volumes[].failed_targets[]`                   | list[string]  | 必須 | 最後のプロファイル抽出で作れなかった生成型ターゲットの`artifact_type`（15.4節「未確保領域の文字列」）。無ければ空配列。この項目を持たない既存のマニフェストは空として読む |
| `volumes[].derived_artifacts[]`                | list[object]  | 必須 | 生成した派生アーティファクト                                                           |
| `volumes[].derived_artifacts[].artifact_id`    | string        | 必須 | 採番された`artifact_id`                                                                |
| `volumes[].derived_artifacts[].type`           | ArtifactType  | 必須 | 派生種別                                                                               |
| `volumes[].derived_artifacts[].sha256`         | string        | 必須 | 3.3節のディレクトリツリーハッシュ                                                      |
| `volumes[].derived_artifacts[].files[]`        | list[object]  | 必須 | 個別ファイルの`{relative_path, source_path, size, sha256, inode, mft_sequence, link_target, origin}` |
| `volumes[].derived_artifacts[].files[].origin` | string        | 必須 | `profile` / `adhoc`（15.4節）。同じ元のファイルが両方に当たる場合は`profile`          |
| `materialized`                                 | bool          | 必須 | `files[]`が記録する全ファイルの実体が存在するか（`prune-extracted`後は`false`）        |
| `warnings[]`                                   | list[string]  | 任意 | `W_EXTRACT_*`                                                                          |

`adhoc_patterns[]`をボリューム単位に置くのは、`--partition`がアドホック要求とその撤回の双方をスコープするためである。1つのイメージの各ボリュームが異なるアドホック集合を持ちうるので、マニフェスト全体で1つの集合を持つと記録と実体の粒度が食い違う。

`files[].source_path`にはボリューム内の元パスを記録し、抽出後のパスから元の所在を逆引きできるようにする。`inode`はNTFSではMFTのエントリの番号、`mft_sequence`は`inode`を取ったのと同じMFTレコード（リンクをたどった先を含む）のシーケンス番号（NTFSだけ。他のファイルシステムと、この項目を記録する前の抽出で記録したファイルではnull）であり、MCPの`list_evidence_files`がファイルの元の時刻を`mft_entries`から引く手がかりとして返す（`docs/mcp/06-evidence-access.md`「ファイルシステムのタイムスタンプ」、ADR-0117）。

マニフェストは**実体を削除しても保持する**。これにより「何をどこから抽出し、そのハッシュは何だったか」が恒久的に残り、実体の再生成が検証可能になる（15.9節）。

## 15.7 派生アーティファクトの登録

抽出完了後、生成物を`case.yaml`へ通常のアーティファクトとして登録する。以降の`run`は登録済み派生アーティファクトのみを見る。

登録はケース定義の書き込みロック（7章「ケース定義の書き込みロック」）の内側で、`case.yaml`を読み直して自分が登録・更新・撤回する派生アーティファクトの定義だけを適用する。抽出の開始時に読んだ`case.yaml`を書き戻さない。抽出は数十分かかり、その間にダンプの昇格が`derived_files`を加えうる（`docs/mcp/06-evidence-access.md`「Volatilityによるファイルのダンプ」）ためである。ケース実行ロックを持たずに`case.yaml`を書くのはダンプの昇格だけで、加えるのは`derived_files`だけであるため、開始時の`case.yaml`で立てた抽出の計画（採番予定の`artifact_id`を含む）は読み直した後も変わらない。抽出が定義を撤回するとき、その定義を入力にして作られた`derived_files`（派生の連鎖の先を含む）も撤回する。ファイル・結果・ジョブディレクトリは、公開の前に`delete-artifact`と同じ順序で消し（4.6節。IDが登録されている間に消すため、別系統の昇格が同じIDを再採番して巻き込まれることがない）、定義は派生定義の反映と同じコミットで外す。コミットが失敗した場合、下流の実体は失われ定義が残る（`delete-artifact`で消せる）。これは`delete-artifact`と同じ非原子性であり、下流は写しで`derived_from`が入力のsha256を持つため、ステージングとrenameによる巻き戻しは設けない（ADR-0201）。強制終了の回復が派生定義を再構築するときは、起点を失った下流の定義も外す（実体は公開の前に消えている）。派生のジョブは抽出と排他するため、この間に昇格が下流を加えることはない。

```yaml
- artifact_id: registry_dir-001
  type: registry_dir
  path: DC01/extracted/disk_image-001/p2/registry_dir
  sha256: 3f2a...
  registered_at: 2026-08-03T09:12:44Z
  metadata:
    path_base: case_root
    derived_from:
      artifact_id: disk_image-001
      partition_key: p2
    partition:
      index: 2
      fs_type: ntfs
      label: OS
      mount_hint: "C:"
      snapshot: null
    user_map:
      - username: jdoe
        folder: jdoe
```

- `artifact_id`は13章の採番規則をそのまま適用する
- `sha256`は3.3節のディレクトリツリーハッシュで計算する。派生であっても完全性検証の対象から外さない
- ファイル単位のハッシュは`extract_manifest.json`の`files[].sha256`（15.6節）と整合性表（3.3節）の両方へ、同じ走査の値で記録する。MCPの読み出しが検証に使うのは表である
- `metadata.derived_from`により、どの`disk_image`のどのボリューム由来かを`case.yaml`だけで追跡できる
- `metadata.partition`はスケジューラが`RunContext.partition`へ渡し、`BaseRunner`が全レコードの`_partition`へ一律付与する
- `metadata.path_base: case_root`を持つ派生アーティファクトの`path`はケースディレクトリを基準とした相対パスとして解決する。ケースディレクトリごと別媒体へ移送・保管しても参照が壊れないようにするためである。`path_base`が無い場合（外部証拠の`path`）は絶対パスとして扱う
- `metadata.path_base: case_root`を持つ`path`は保存OSにかかわらず区切り文字を`/`に正規化する。Windowsで生成したケースをLinuxへ移送した場合も同じ相対パスとして解決できなければならない

## 15.8 FDE（BitLocker / LUKS）の鍵入力

暗号化ボリュームの解除鍵は`case.yaml`へ保存せず、**コマンドライン引数での平文指定も提供しない**。Windowsではプロセスのコマンドラインが`Win32_Process.CommandLine`等で他プロセスから可読であり、PowerShell履歴（`ConsoleHost_history.txt`）およびEDRのプロセス起動テレメトリに残る。加えて本プロジェクトは`operations_log.sqlite`の`details`へ操作内容を記録するため、監査ログに平文鍵が恒久保存される経路となり、`case.yaml`保存よりも危険度が高い。

### 入力経路

| 優先 | 方式           | オプション                                  | 用途                                               |
| ---- | -------------- | ------------------------------------------- | -------------------------------------------------- |
| 1    | 対話プロンプト | `--ask-key`（TTYがあれば既定で有効）        | 通常運用                                           |
| 2    | キーファイル   | `--key-file <path>`                         | BitLockerリカバリキー・BEK・FVEK、LUKSキーファイル |
| 3    | 環境変数       | `ATOAMI_FDE_KEY` / `ATOAMI_FDE_KEY_<PARTITION_KEY>` | 自動化・CI                                         |
| —    | 平文引数       | （提供しない）                              | —                                                  |

- 対話プロンプトは`getpass`を用い、エコーバックしない
- BitLockerは実務上パスワードよりリカバリキー・BEKファイルを用いる場面が多いため、キーファイル入力を一級の経路として扱う
- 複数の暗号化ボリュームが存在する場合、`partition_key`ごとに鍵を要求する

### 秘匿規約

- `operations_log.sqlite`へ記録する`details`は**allowlist方式**とする。記録するキーを明示列挙し、鍵関連の値が構造的に到達しないようにする。denylist（`password`等の名前を除外する方式）は採用しない
- 例外メッセージ・スタックトレース・`subprocess`引数のダンプに鍵が現れないことを実装上の要件とする
- 鍵の由来（`prompt` / `key_file` / `env`）と解除成否のみを記録する。鍵そのもの、およびキーファイルの内容は記録しない
- 解除に失敗したボリュームは`E_VOLUME_LOCKED`として当該ボリュームのみスキップし、他ボリュームの抽出は継続する

### 運用上の注意

BitLocker等で保護されていたボリュームを解除して抽出すると、`extracted/`は**FDEで保護されていた内容の平文コピー**になる。抽出物の保護レベルが元イメージより低下するため、ケースディレクトリの保管先の保護要件を元イメージと同等以上とすること。

さらにMCPの証拠ファイル参照（`docs/mcp/06-evidence-access.md`）は`extracted/`の内容をMCPクライアントへ返すため、外部LLMサービスを利用する構成では参照した内容が当該サービスへ送信される。FDE解除を伴うケースでは次を運用要件とする。

- 参照範囲の事後確認は`access_log.sqlite`（3.7節）で行う
- 調査が一段落した時点で`prune-extracted`を実行し、平文実体の存在期間を短縮する

## 15.9 ライフサイクル

### prune-extracted

`extracted/`はスナップショットを扱う場合`パーティション数 × スナップショット数`で肥大するため、**メタデータは永続、実体は削除可能**という分離を設ける。

- `prune-extracted`は`extracted/`配下の実体のみを削除し、`extract_manifest.json`・`case.yaml`の派生アーティファクト定義・整合性表（3.3節）は保持する。削除後はマニフェストの`materialized`を`false`にする
- 該当派生アーティファクトは「抽出済み・実体なし」状態となる。この状態で`run`を実行すると`E_ARTIFACT_NOT_MATERIALIZED`で拒否し、MCPの証拠ファイル参照は`E_EVIDENCE_NOT_MATERIALIZED`で拒否する。いずれも`extract`の再実行を促す（`docs/mcp/06-evidence-access.md`）
- 再抽出時は記録済みsha256と照合し、一致しない場合は`E_EXTRACT_HASH_MISMATCH`とする。これにより実体を削除しても再現性が検証可能である。プロファイルの出力（`origin=profile`）の照合は、記録の`profile_name`・`profile_sha256`が今回当てるプロファイルと同じボリュームだけに行う。違うプロファイルの出力は違ってよいためである。`profile_sha256`が分からない記録は照合しない。作れなかった生成型ターゲットの前の結果を残した場合も、この条件で決まる（プロファイルを変えた失敗の後の作り直しは照合せず、同じプロファイルでの失敗の後の作り直しは照合する。15.10節）
- `unallocated_strings`（15.4節「未確保領域の文字列」）は、他のファイルと同じ条件（前項）で、作り直したバイト列を記録済みsha256と照合する。pstringsの出力なので、版が違えば同じバイト列にならないことがある。行末は`--line-ending lf`でOSによらずそろえる（ADR-0157）。一致しなければ`E_EXTRACT_HASH_MISMATCH`となり、派生アーティファクトを削除してから抽出し直す（本節「削除時の扱い」）。作り直すときは、抽出したときと同じ出力を出すpstringsを使う
- 再抽出は起動したスコープ（`--partition`・`--path`・適用されたプロファイル）が対象とするファイルのみを復元する。スコープ外のファイルはマニフェストの記録をそのまま保持し、記録済みsha256を書き換えない。`materialized`は`files[]`の全ファイルが揃った時点で`true`へ戻し、それまでは`false`のままとする。部分的な復元を「実体あり」と誤って表明しないためである

### 抽出記録の撤回

`extract_manifest.json`は抽出の恒久記録であり（15.6節）、エントリを個別に編集する手段は提供しない。記録の撤回は**撤回後の状態を`extract`が再計算する**形でのみ行い、`case.yaml`の派生アーティファクト定義・マニフェストのエントリ・`extracted/`の実体の3者を常に同期させる。

| 撤回したい対象          | 手段                                            |
| ----------------------- | ----------------------------------------------- |
| プロファイル由来の一部  | 対象を狭めたプロファイルで`extract`を再実行する |
| アドホック由来の一部    | `extract --drop-path <パターン>`                |
| アドホック由来のすべて  | `extract --drop-adhoc`                          |
| 派生アーティファクト1件 | `delete-artifact`（本節「削除時の扱い」）       |

撤回のスコープは`--partition`に従い、スコープ外のボリュームの記録はそのまま持ち越す。`adhoc_patterns[]`をボリューム単位に置く（15.6節）のはこのスコープを記録側でも表現するためである。

**プロファイル**は抽出対象の宣言的な全体定義であるため、再適用のたびに`origin=profile`の記録を置き換える。プロファイルから外れたターゲットは記録・実体・`case.yaml`定義がまとめて消える。これがプロファイル側の撤回手段である。

**アドホック**は調査中に個別指定する命令であり、`--path`は追加として扱う（15.4節）。したがって`origin=adhoc`の記録を撤回するのは撤回系フラグだけである。`--drop-adhoc`と`--drop-path`は互いに排他、いずれも`--profile`とは排他とし、`--path`とは併用できる。

| 形                           | 意味                                                             |
| ---------------------------- | ---------------------------------------------------------------- |
| `--drop-adhoc`               | 記録済みパターンをすべて撤回し、`adhoc_patterns[]`を空にする     |
| `--drop-adhoc --path <glob>` | 撤回したうえで指定パスを抽出する。結果として記録集合を置き換える |
| `--drop-path <pattern>`      | 指定パターンのみを撤回する。残りのパターンはそのまま有効         |
| `--drop-path --path <glob>`  | 撤回と追加を1回で行う                                            |

いずれも`origin=adhoc`のファイル記録と実体を削除する。`origin=adhoc`のファイルのみで構成されていた派生アーティファクトは、マニフェストのエントリと`case.yaml`定義ごと消える。`origin=profile`の記録には触れない。実体を削除するため`--confirm`を必須とする（`--dry-run`併用時は不要）。

#### `--drop-path`の撤回単位

`--drop-path`が指定するのは**記録済みパターン**であり、個々のファイルではない。値は`adhoc_patterns[]`のいずれかと完全一致しなければならず、一致しない場合は`E_INPUT_NOT_FOUND`で拒否する。タイプミスが「何も撤回しない成功」として見えないようにするためである。

完全一致を要求する以上、記録内容を参照する手段を同じコマンドに用意する。`extract --list-adhoc`はイメージを開かずマニフェストのみを読んで記録済みパターンを一覧表示し、`extract --dry-run`の`volumes[].adhoc_patterns[]`も同じ値を返す（11章）。APIでは`GET .../extract`が同じ値を返す。MCPは専用ツールを設けず`list_evidence_files`の`origin`・`extraction.adhoc_patterns[]`で参照する（`docs/mcp/06-evidence-access.md`）。撤回操作自体は`--confirm`を要求するためMCPへ公開しない。

ファイル単位の撤回を提供しないのは、`adhoc_patterns[]`が`files[]`を説明する関係が壊れるためである。`/config/*`が生成した3ファイルのうち1件だけを消すと、パターンは記録に残ったまま実体が欠け、15.10節の包含判定が「抽出済み」と見なして次の実行が当該ファイルを復活させる。

撤回の実現は、スコープ内の`origin=adhoc`の実体をいったんすべて削除し、**残ったパターンを再抽出する**形とする。パターンとファイルの対応はファイルシステム固有の照合規則（15.4節「パス指定規約」）に依存し`ImageSource`だけが解決できるため、マニフェストの記録だけからは「このファイルがどのパターン由来か」を判定できない。この方式であれば重なり合うglobも正しく扱える。撤回したパターンと残ったパターンの双方に一致するファイルは、残ったパターンによって再抽出されるため消えない。

再抽出時のsha256照合（本節「prune-extracted」）は、既存マニフェストと新マニフェストの**双方に存在するエントリ**のみを対象とする。撤回済みのエントリを再抽出で復元したときに、記録が無いことを不一致として扱わないためである。

### 削除時の扱い

`extracted/`は`disk_image`から生成された解析**入力**であり、抽出元に従属する。隔離退避は行わず、抽出元の削除に追随して実削除する（9章「旧解析結果の扱い」）。

| 操作                                   | `extracted/`の扱い                                                                               |
| -------------------------------------- | ------------------------------------------------------------------------------------------------ |
| 派生アーティファクトの削除・差し替え   | 当該派生の`extract_manifest.json`エントリと実体を削除する                                        |
| **抽出元`disk_image`の削除・差し替え** | `extract_manifest.json`を含めて完全削除し、`operations_log.sqlite`へ「再現不能化」を明示記録する |
| ホストの削除（4.5節）                  | ホストディレクトリごと削除（4.5節-1）                                                            |
| ケース削除（4.7節）                    | 完全削除（4.7節の方針どおり）                                                                    |

派生アーティファクト1件の削除・差し替えでは、当該派生の`case.yaml`定義・マニフェストのエントリ・`extracted/`配下の実体をまとめて削除し、他の派生アーティファクトと抽出元`disk_image`の記録は保持する。定義だけを消すと、どこからも参照されない実体と`case.yaml`に存在しない`artifact_id`を指すエントリが残り、再抽出で復活する条件（プロファイルsha256の変化・`--force`）が利用者から見えないためである。抽出を実施した事実そのものは`operations_log.sqlite`の`artifact_extract`イベントに残る。

差し替えの場合は`metadata`の`path_base`・`derived_from`・`partition`（15.7節）も削除し、通常の外部アーティファクトとして扱う。差し替え後の実体は抽出元イメージ由来ではないためである。派生の印を残すと、次回の`extract`が「今回生成しなかった派生定義」と判定して当該定義を削除してしまう。

抽出元`disk_image`を削除・差し替えると抽出済みファイルは再生成不能になる。この不可逆性を認識できるよう、`delete-artifact` / `replace-artifact`の`--dry-run`出力に、当該`disk_image`に依存する派生アーティファクト一覧を`impact`として含める。

## 15.10 冪等性・再実行・性能

### 冪等性

`extract`は同一入力に対して同一結果を返す。判定は次の組で行う。

- 抽出元イメージの`sha256`
- 対象ボリュームごとの、当てる抽出プロファイルの名前と`sha256`
- 対象ボリュームの選択（`--partition` / `--snapshots`）

対象ボリュームのそれぞれで、今回当てるプロファイルの名前と`sha256`が`volumes[].profile_name`・`volumes[].profile_sha256`の記録と一致し（当てるものが無いボリュームはnullと空文字列）、他の2つが既存の`extract_manifest.json`と一致し、かつ`materialized=true`で、対象ボリュームの`failed_targets[]`がすべて空であれば抽出をスキップしてno-opとする（4.3節のno-op判定と同じ）。`failed_targets[]`が空でなければ、作れなかった生成型ターゲットを作り直すために抽出する（15.4節「未確保領域の文字列」）。`--force`指定時は再抽出する。

プロファイルをボリュームごとに比べるのは、`--partition`の抽出が範囲外のボリュームの記録を変えないためである。イメージ全体の`profiles[]`で比べると、変えたプロファイルで一部のボリュームを抽出した後、残りのボリュームが古いプロファイルのままno-opになる。`profile_sha256`が分からない記録（nullか項目が無い。この項目を加える前のマニフェストや、アドホック抽出だけをしたボリューム）はどのプロファイルとも、当てるものが無いこととも一致しないので、そのボリュームは次のプロファイル抽出で抽出し直す。判断の経緯はADR-0229。

- アドホック抽出、`prune-extracted`、`--partition`の範囲外の記録の持ち越しは、`profile_sha256`を変えない。分からない記録は、そのボリュームをプロファイル抽出するまで分からないままである（nullを空文字列にしない）
- プロファイル抽出で作れなかった生成型ターゲットがあり、前の結果を残す（15.4節「未確保領域の文字列」）ボリュームは、今回のプロファイルが記録と違えば（分からない場合を含む）、`profile_name`と`profile_sha256`をnullにする。ボリュームに2つのプロファイルの結果が混ざるためである。作り直しに成功した抽出が今回のプロファイルを記録する。記録と同じプロファイルでの失敗は記録を変えない

プロファイルの記録が同じでも、ボリュームの記録と今回の出力が違うことがある。`unmatched_volumes`（15.4節）を持つプロファイルは、ボリュームに1つのターゲットだけを当てる場合と、一致や`--profile`で全ターゲットを当てる場合がある。対象ボリュームに次のどれかがあればno-opにしない。

- `unallocated_strings`を今回作る（または作れなかった）かどうかと、その`origin=profile`の記録の有無が違う
- `unmatched_volumes`で当てるボリュームに、`unallocated_strings`以外の型の`origin=profile`の記録がある。抽出すると、他の型の`origin=profile`の記録と実体は、プロファイルがターゲットを持たなくなった場合と同じく消える
- `origin=profile`の記録が`unallocated_strings`だけ、または無いボリュームで、今回作る型のうち記録の無いものがある

冪等性判定は`origin`ごとに独立して行う。アドホック抽出は`origin=adhoc`の記録のみ、プロファイル抽出は`origin=profile`の記録のみを対象とする。ただし、アドホック抽出とプロファイルの両方に当たる同じ元のファイルは`origin=profile`の記録1件として持ち、アドホックの要求も満たすものとして扱う（15.4節「同じ元のファイルがプロファイルとアドホック抽出の両方に当たる場合」）。

アドホック抽出は`--path`が追加である（15.4節）ことに従い、**指定した`--path`集合が対象ボリュームすべての`adhoc_patterns[]`に含まれていれば**no-opとする。記録済みのパスだけを再指定しても記録は変化しないためである。`--drop-adhoc --path`は集合を置き換えるため、この場合のみ完全一致を条件とする。

`--drop-adhoc`単独（15.9節）は撤回対象の有無だけで判定し、`--partition`スコープ内に`origin=adhoc`の記録も記録済みのパターン（`adhoc_patterns[]`）も無ければno-opとする。パターンだけが残る場合（一致したファイルがすべて`origin=profile`の記録として持たれている、またはすべて衝突でスキップされた）も撤回の対象であり、パターンを空にする（`origin=profile`のファイルは消さない）。記録の撤回は実体の有無に依存しないため、`materialized`はこの判定に含めない。`prune-extracted`で実体を削除した後でも記録は撤回できる。

`--drop-path`はno-opとしない。指定パターンが記録済みであることを実行前に検証しており（15.9節）、記録済みである以上その撤回は必ず`adhoc_patterns[]`を変化させるためである。

`--partition`の抽出の後の`profiles[]`は、その実行が当てたプロファイルだけを持つ。範囲外のボリュームがどのプロファイルのものかは`volumes[]`の記録が示す。

プロファイルディレクトリに存在するが、対象ボリュームへ適用されなかったプロファイルはマニフェストへ記録せず、冪等性判定にも含めない。無関係なOS・用途のプロファイル追加だけで既存イメージの再抽出を発生させないためである。

### 抽出元の検証

抽出の終了記録（操作ログの`details`）には、元のイメージの検証の出どころ`integrity_status`（`verified_now`・`reused`）と`integrity_verified_at`を残す。MCPの`get_operation_status`が同じ2項目を返す。

終了記録の`details.stages`には、実行の段階ごとの所要秒を、走った順に残す。段階は`verify`（元のイメージの検証）・`open`（イメージのリーダーを開き、ボリュームを見つける）・`plan`・`prepare_staging`（以前の出力のステージングへの持ち越し）・`materialize`・`keep_failed_generated`（作れなかった生成型の以前の出力を戻す）・`write_manifest`・`record_file_state`・`publish`・`integrity_tables`で、結果が変わらない実行（no-op）は`verify`・`open`・`plan`だけを持つ。失敗した実行の終了記録は、失敗した段階までを持つ（その段階の経過を含む）。抽出が重いとき、時間がイメージの検証・計画・出力の持ち越しやハッシュ計算のどこに掛かったかを、この記録から読む。`get_operation_status`は返さない。

抽出元の検証は、各ファイルについて、24時間以内に全体ハッシュを確かめ、属性が変わっていなければ、その結果を再利用する（3.3節「検証結果の再利用」。ADR-0249。24.4 GBのVMDKで約95秒のハッシュが、2回目以降は読み出しなしになる）。再利用しないときは、次のとおり、、リーダーが開くすべてのファイルのsha256を再計算し、登録値（3.3節「ディスクイメージの登録値」）と照合する。検証した集合は`open_image`に渡す。リーダーがその外のファイルを開けば（検証のあとに足された分割ファイルなど）`E_INPUT_HASH_MISMATCH`で止める。単一ファイルのイメージは、従来どおりそのファイルだけを検証する（ADR-0248）。

### 性能

抽出元イメージのsha256の再計算（3.3節）は大きなイメージでは抽出時間のほとんどを占める（24.4 GBで約95秒）。`--dry-run`はこれを行わず、イメージの存在だけを確かめて`integrity_status`（記録が規則に合えば`"reused"`、そうでなければ`"not_verified"`）`を返す。本実行は検証する（ADR-0247）。

既に抽出した出力が大きいと、イメージの検証を再利用しても1回の抽出に数十秒かかる。以前の出力をステージングへ持ち越し、マニフェストと`record_file_state`が出力全体をハッシュするためで、抽出するファイルの数ではなく、既に抽出したものの大きさに比例する（IR05でページファイル4.1 GBを含む計7.9 GBのとき、1ファイルの追加が約145秒（キャッシュなし）。`details.stages`で見る）。持ち越しは、同じファイルシステムの中ではコピーせずハードリンクで行う（`prepare_staging`が約78秒から約1秒になった）。ステージのファイルは公開済みのファイルと同じinodeなので、ステージの名前から書き込んではならない。`_copy_file`は書く前に名前を外し、公開と失敗時の掃除は名前の改名・削除だけを行う。リンクが拒否される場合（別のデバイス、リンクのないファイルシステム）と、元がシンボリックリンクの場合・リンクされたディレクトリを通って届く場合・既に別の名前（ハードリンク）を持つ場合（リンクではリンク自体がステージされて宙に浮くか、公開済みのファイルが木の外のファイルの別名になる）は、従来どおりコピーする。各ステージのファイルは1回の実行で1度だけ読み、マニフェスト・ファイル状態・整合性表の3つが同じ走査を使う。1 GiB以上の持ち越したファイルは、前の整合性表の`verified`（ADR-0249と同じ属性・24時間・ストレージの条件）が今も成り立つ間は読まず、記録されたハッシュを使う（ADR-0255）。持ち越しやリンクの`ctime`の変化は、サイズ・更新時刻・inode・デバイスが同じなら受け入れ、検証の時刻は延ばさない。終了記録の`details.reused_hashes`に`files`・`bytes`・`oldest_verified_at`を残す。この実行で抽出したファイルは常に読む。ケース全体の`verify-artifact`は再利用しない。

`docs/design/14-quality-and-ops.md`の性能目標（M構成: 60分以内）に対し、次の実測を必須の検証項目とする。

- Windows `file_timeline`は`$MFT`を1本抽出してMFTECmdへ渡す方式（10.6節）のため、`ImageSource`の読み出し量は僅少であり影響は小さい見込み
- **Linux `file_timeline`向けの`bodyfile`生成（生成型ターゲット）は全ファイルシステムウォークとなるため、dissectのpure Python実装では性能要件を満たさない可能性がある**。既定は`dissect`（依存追加と管理者権限が不要）とし、ext4/XFSの実イメージに対して計測する。目標を満たさない場合の逃げ道として`options.backend: tsk`（`fls`）を用意し、利用者が明示的に切り替えられるようにする。この切り替えはextractステージ内に閉じRunner契約には影響しない（15.2節で`ImageSource`層を設ける根拠の一つ）
- スナップショットを有効化した場合の抽出時間とディスク消費量を、世代数に対する線形性として計測する
- `unallocated_strings`の生成は未使用のクラスタをすべて読む。`Windows 10 x64 Malware Analysis.E01`（NTFS 99.7 GiB、未使用53.8 GiB・761区間）では472秒（117 MiB/s。E01の展開が律速、キャッシュの無い読み出しは46 MiB/s）、TSVは4.67 GB（約1億1,300万行）、pstringsのピークのRSSは529 MiBだった（ADR-0156）。数百GBの未使用領域を持つディスクでは抽出が数時間延びる。`unmatched_volumes: true`（15.4節）で空きの多いデータ専用ボリュームも対象にすると、その未使用の量だけさらに延びる（同じ速さなら1 TiBで約2.5時間）

## 15.11 エラーコード / 警告コード

| コード                            | 種別    | 意味                                                         |
| --------------------------------- | ------- | ------------------------------------------------------------ |
| `E_IMAGE_OPEN_FAILED`             | error   | イメージファイルを開けない                                   |
| `E_IMAGE_UNSUPPORTED_CONTAINER`   | error   | 未対応のコンテナ形式                                         |
| `E_EXTRACT_PROFILE_INVALID`       | error   | 抽出プロファイルのスキーマ違反                               |
| `E_VOLUME_LOCKED`                 | error   | 暗号化ボリュームを解除できない（鍵未指定・鍵誤り）           |
| `E_EXTRACT_IO_FAILED`             | error   | 抽出中の読み書き失敗                                         |
| `E_EXTRACT_HASH_MISMATCH`         | error   | 再抽出結果が記録済みsha256と不一致                           |
| `E_ARTIFACT_NOT_MATERIALIZED`     | error   | 実体が削除された派生アーティファクトに対する`run`            |
| `E_ARTIFACT_REQUIRES_EXTRACT`     | error   | 未抽出の`disk_image`に対する`run`（6章）                     |
| `E_EXTRACT_PATH_TOO_LONG`         | error   | 生成予定パスが`MAX_PATH`を超え、かつ`LongPathsEnabled`が無効 |
| `E_EXTRACT_UNSAFE_PATH`           | error   | 出力先が派生アーティファクトの出力ディレクトリの外を指す     |
| `W_EXTRACT_NO_MATCHING_PROFILE`   | warning | 適用可能な抽出プロファイルがないボリューム                   |
| `W_EXTRACT_TARGET_MISSING`        | warning | 対象パスが存在しない、または当該ボリュームで取得不能（15.4）。`optional_paths`の対象が見つからない場合は記録しない。`--partition`を指定しないアドホック抽出では、どのボリュームでも一致しなかった`--path`だけをボリュームなしで記録する（15.4「アドホック抽出」） |
| `W_EXTRACT_PARTIAL_READ`          | warning | 一部のファイルを読み出せない（欠損として継続。抽出先の書込失敗は該当しない。15.5「抽出先の書込失敗」） |
| `W_EXTRACT_SNAPSHOTS_UNAVAILABLE` | warning | `--snapshots`指定だがスナップショットを検出できない          |
| `W_EXTRACT_UNSUPPORTED_FS`        | warning | 未対応ファイルシステムのボリュームをスキップ                 |
| `W_EXTRACT_HARDLINK_UNSUPPORTED`  | warning | 世代間のハードリンク共有に失敗し、コピーへフォールバックした |
| `W_EXTRACT_LONG_PATH`             | warning | `MAX_PATH`超過だが`LongPathsEnabled`が有効なため続行した     |
| `W_EXTRACT_UNSAFE_PATH`           | warning | 出力相対パスに使用できない要素があるためスキップ（15.4）     |
| `W_EXTRACT_OUTPUT_COLLISION`      | warning | アドホック抽出のファイルが、別の元のファイルと同じ出力名になるためスキップ（15.4） |
| `W_EXTRACT_EMPTY_SHORT_NAME`      | warning | 名前が8.3形式の短い名前の形で、中身が空のファイルをスキップ（15.4） |
| `E_COLLECTION_LAYOUT_UNKNOWN`     | error   | 収集フォルダーが、どの収集レイアウトにも合わないか、2つ以上に合う（15.13） |
| `E_COLLECTION_UNSAFE_ENTRY`       | error   | 収集フォルダーの中に、リンク、または大文字小文字だけが違う名前がある（15.13） |
| `E_EXTRACT_LAYOUT_CHANGED`        | error   | 収集レイアウトの指紋が記録と違うのに、抽出した（15.13） |
| `W_EXTRACT_NOT_COLLECTED`         | warning | 対象が収集物に無い。端末に無いことは意味しない（15.13）      |
| `W_EXTRACT_COLLECTION_INCOMPLETE` | warning | 記録が取得の失敗を示すか記録と実物が合わないファイル、取り込まないフォルダーがある（15.13） |
| `W_EXTRACT_COLLECTOR_HASH_MISMATCH` | warning | 収集の記録のハッシュと合わない（15.13）                    |
| `W_EXTRACT_GENERATE_FAILED`       | warning | 生成型ターゲットを作れないため飛ばした（ツールが無い・失敗、入力を読めない、出力の検証に通らない。15.4）。キャンセルと容量不足は該当しない（15.5「抽出先の書込失敗」） |

`E_VOLUME_LOCKED`・`W_EXTRACT_*`はいずれもボリューム単位でスキップして処理を継続する。1ボリュームの失敗で抽出全体を失敗にしない。

14.2節のカテゴリ分類との対応は次のとおり（`retryable`の既定値と例外は14.2節を正本とする）。

| コード接頭辞                  | 14.2節のカテゴリ | 既定`retryable`                                                      |
| ----------------------------- | ---------------- | -------------------------------------------------------------------- |
| `E_IMAGE_*` / `E_VOLUME_*`    | `IMAGE`          | `false`                                                              |
| `E_COLLECTION_*`              | `INPUT`          | `false`                                                              |
| `E_EXTRACT_*`                 | `EXTRACT`        | `true`（`E_EXTRACT_PROFILE_INVALID`・`E_EXTRACT_UNSAFE_PATH`は例外） |
| `E_ARTIFACT_NOT_MATERIALIZED` | `INPUT`          | `false`                                                              |
| `E_ARTIFACT_REQUIRES_EXTRACT` | `INPUT`          | `false`                                                              |

## 15.12 未決事項

extractステージの未決事項は12章「extractステージ（15章）の残課題」を正本とする。

## 15.13 収集フォルダーからの抽出（`collection_dir`）

収集ツールが端末やイメージから集めたファイルを、元のパスのままフォルダーに置いた出力は、`collection_dir`（3.1.14節）として登録し、`extract`で派生アーティファクトにする（ADR-0292）。操作はディスクイメージと同じ`add-artifact`と`extract`の2手順である。

収集フォルダーの中のドライブのフォルダーを1つのボリュームに見立て、**ディスクイメージと同じ抽出プロファイルを当てる**。収集ツールごとの取得対象の対応表は持たない。抽出プロファイルに足した対象は、そのプロファイルを当てるボリュームでは、収集物にそのファイルがあれば取り出される。

本章と4.8節の`disk_image`についての規定（`--path`のアドホック抽出、マニフェスト、派生の登録、撤回、`prune-extracted`、削除・差し替えの連鎖、再実行）は、本節の違いを除いて`collection_dir`にも当てる。未抽出の`collection_dir`に対する`run`の扱いも`disk_image`と同じである（6章）。

### 収集レイアウト

収集ツールごとの違いは`config/collection_layouts/*.yaml`に置く。

```yaml
schema_version: "1.0"
name: kumade
os: windows
fs_type: ntfs
detect:
  require_paths:
    - "Kumade/Run.json"
    - "Kumade/Manifest.jsonl"
    - "Kumade/Plan.json"
volumes:
  drive_letter_folders: true # a top-level folder named with one letter is that drive
  other_folder_patterns: ["Volume-*"] # volumes that had no drive letter
records: kumade # reader of the collector's own records
```

- 記録の読み手（`records`）は、コードが持つ名前の中から選ぶ。記録の形と、出力のファイル名の付け方はツールごとに違うため、宣言では表さない
- 同梱するレイアウトは`kumade`だけである。実物で形を確かめていないツールの定義は入れない
- `add-artifact`と`replace-artifact`は、記録の読み手が必要とする記録が読めることも確かめる。壊れている、版が違う、必要な項目（`Manifest.jsonl`の`ObservationId`・`RelativeOutputPath`、`Plan.json`の`Files[]`の`Id`・`SourceId`・`RelativePath`）が無い場合は`E_COLLECTION_LAYOUT_UNKNOWN`で拒否し、理由をメッセージに書く。`Plan.json`の`Id`や`Manifest.jsonl`の`RelativeOutputPath`が重複する記録も同じく拒否する。個々のファイルに対応する行が無いことは、拒否ではなく下記の警告である
- どのレイアウトにも合わないフォルダーと、2つ以上に合うフォルダーは、`add-artifact`で`E_COLLECTION_LAYOUT_UNKNOWN`で拒否する。記録の無い「ドライブ文字のフォルダーだけ」のフォルダーも拒否する

### 元のパスの対応

収集ツールは、出力のファイル名を元の名前と変えることがある（Kumadeは`%`を`%25`にし、長いパスを短い名前にする。名前付きストリームは別のファイルになる）。出力の名前からは元のパスを戻さず、**記録の読み手が、列挙して見つけたファイルごとに、元のボリューム・パス・ストリームを記録から引く**。抽出プロファイルと`--path`は、この元のパスに対して当てる。

`kumade`の読み手は、フォルダーからの相対パスが`Kumade/Manifest.jsonl`の`RelativeOutputPath`と一致する行を引き、その行の`ObservationId`と同じ`Id`を持つ`Kumade/Plan.json`の`Files[]`から`SourceId`・`RelativePath`・`Stream`を得る。扱う記録の版は`SchemaVersion: 1`で、ほかの版は`E_COLLECTION_LAYOUT_UNKNOWN`とする。次のファイルは取り出さず、`W_EXTRACT_COLLECTION_INCOMPLETE`で名指しする。

- ドライブ文字のフォルダーにあるが、対応する記録を引けないもの
- ファイルの中身ではなく記録を保存したもの（`Method`が`AppExecLink`・`VssAppExecLink`）
- 記録の`SourceId`が、置かれているドライブのフォルダーと違うもの
- 元のパスとストリーム（大文字小文字を区別しない）が別のファイルの記録と重なるもの。どれか1つを選ばず、重なったものをすべて除く
- 元のパスが、別のファイルの元のパスの親フォルダーでもあるもの

### ボリューム

ドライブ文字のフォルダーだけをボリュームとする。`partition_key`は`drive-c`等、`mount_hint`は`C:`等である。

`_partition`の`index`は、ボリュームをフォルダー名の順に数えた値で、パーティション番号ではない。`fs_type`はレイアウトの値、`start_sector`・`end_sector`・`label`・`snapshot`はnullである。

- ドライブ文字の無いボリュームのフォルダー（`other_folder_patterns`に合うもの）は、ボリュームの一覧に入れない。プロファイルの`detect`・`--profile`・`--path`のどれでも取り出さず、`--partition`で指定できるキーも持たない。`W_EXTRACT_COLLECTION_INCOMPLETE`で名指しする
- プロファイルの選び方はイメージと同じ（`detect`と`--profile`）
- 生成型ターゲット（`bodyfile`・`unallocated_strings`）は、ファイルシステムそのものを読むため当てない。`W_EXTRACT_NOT_COLLECTED`で名指しする
- VSSの世代は扱わない。レイアウトが知らない最上位のフォルダーは取り込まず、`W_EXTRACT_COLLECTION_INCOMPLETE`で名指しする。`--snapshots`は`W_EXTRACT_SNAPSHOTS_UNAVAILABLE`となる
- `--as-artifact-type`と抽出プロファイルは、`collection_dir`を作れない（`disk_image`と同じく拒否する）。`collection_dir`は`add-artifact`だけが登録する

### 安全性

収集フォルダーの中身は、信用しない入力である。

- フォルダーの中にシンボリックリンクかジャンクションがあれば、`add-artifact`と`extract`で`E_COLLECTION_UNSAFE_ENTRY`で拒否する。たどると収集フォルダーの外を読みうるためである
- 元はNTFSなので、対象は大文字小文字を区別せずに探す。同じフォルダーに大文字小文字だけが違う名前があれば、同じく`E_COLLECTION_UNSAFE_ENTRY`で拒否する
- 信用しないのはフォルダーの中身である。ファイルを開くとき（登録と検証のハッシュ計算を含む）にも、リンクを経由していないことを確かめ、見つければ拒否する。処理中にフォルダーが同時に書き換えられる場合は保証しないので、解析中は収集フォルダーを変更しない
- 記録に書かれたパスでファイルを開かない。フォルダーを列挙して見つけたファイルの情報を、記録から引くだけにする
- 記録から引いた元のパスにも「出力相対パスの安全性」を当てる
- `add-artifact`と`replace-artifact`は、同じ検査（レイアウトの判定と、この節の拒否）をする。`replace-artifact`は、旧アーティファクトの結果と派生を消す前に、新しいフォルダーを検査する

### 元のパスと番号

`files[].source_path`には、記録から引いた元のパス（ストリームは`<パス>:<ストリーム>`）を書く。`inode`は、収集の記録がMFTのレコード番号を持つときだけその値とし、なければnullである。`mft_sequence`はnullである。**解析ホスト上のファイルのinodeと時刻は、元の値として記録しない。**

同じドライブから`$MFT`が収集されていれば、その派生アーティファクトと他の派生アーティファクトは`derived_from`で同じ`partition_key`となり、MCPは元の時刻の引き先を`derived_from`として確定する（`docs/mcp/06-evidence-access.md`「ファイルシステムのタイムスタンプ」）。`$MFT`が収集物に無ければ確定しない。確定するのは収集物とボリュームが同じであることで、`$MFT`の行が取り出したファイルと同じ時点・同じ実体であることは示さない。動いている端末からの収集では、各ファイルを読んだ瞬間が違う。

### 再実行

収集レイアウトは、元のパスの解釈を決める。マニフェストは`collection.layout`に名前と指紋を持つ。指紋は、レイアウトのYAMLの`sha256`と、記録の読み手がコードで持つ版の番号から作る。

- 指紋が記録と違うときは、範囲や`--path`の指定、撤回（`--drop-path`・`--drop-adhoc`）、`--force`にかかわらず、すべての`extract`を`E_EXTRACT_LAYOUT_CHANGED`で拒否する。撤回も残る分を抽出し直すためで、解釈の違う出力と記録を混ぜない。抽出済みの出力は読める。新しい出力を作らない`prune-extracted`だけは、通常どおり使える
- 新しいレイアウトで取り出すには、`collection_dir`を`delete-artifact --confirm`で削除し（派生も消える。4.8節）、`add-artifact`で登録し直して`extract`する。解消の手順はこれだけで、エラーの文にも示す

### 完全性と収集の記録

`extract`は、ディスクイメージと同じく、初めに`collection_dir`の登録の`sha256`を検証する（`--dry-run`は検証しない）。加えて次を確かめる。いずれも処理は続ける。

| 確かめること                                                         | 合わないとき                          |
| -------------------------------------------------------------------- | ------------------------------------- |
| 取り出すファイルのハッシュと、記録のハッシュ                         | `W_EXTRACT_COLLECTOR_HASH_MISMATCH`   |
| 記録類のハッシュと、記録の封（Kumadeの`Seal.json`）                  | `W_EXTRACT_COLLECTOR_HASH_MISMATCH`   |
| 記録が取得できたとするファイルの有無、記録が取得の失敗を示すファイル | `W_EXTRACT_COLLECTION_INCOMPLETE`     |

封の署名は検証しない。そのため、封が合うことは収集の後の改変が無いことの証明にならない。

対象のファイルが収集物に無いときは、`W_EXTRACT_TARGET_MISSING`の代わりに`W_EXTRACT_NOT_COLLECTED`を記録する。**収集物に無いことは、端末に無かったことを意味しない。** `optional_paths`・`optional_per_user_paths`の対象は、イメージと同じく記録しない。収集ツールの分類単位の集計（Kumadeの`Coverage.csv`）はプロファイルの対象と対応しないため、読み替えない。

マニフェストは、トップレベルに`collection: {layout: {name, fingerprint}, hostname}`を持つ（`hostname`は記録に無ければnull）。`hostname`は`extract`の結果（`--dry-run`を含む）にも出し、取り違えに気付けるようにする。`host_id`との一致は強制しない。

### 取り出さないファイル

プロファイルの対象でないファイルは、複製しない。`collection_dir`はMCPの証拠ファイル参照の対象であり（`disk_image`と違う）、元のフォルダーをそのまま読む。`search_strings`は、`artifact_id`を指定してもしなくても対象にしない。MCPの`start_extraction`は`disk_image`と同じく`collection_dir`を受け付ける。収集ツール自身の判定結果も、ほかのファイルと同じ扱いで、解析の表には取り込まない。
