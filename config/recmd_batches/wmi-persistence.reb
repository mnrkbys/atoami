Description: WMI persistence keys absent from DFIRBatch.reb
Author: AtoAmi
Version: 1.0
Id: 7f14f819-22a2-49fc-9e0e-11d19d8a0765
#
# Repository-owned RECmd batch (docs/design/05-configuration.md「リポジトリ所有のRECmdバッチ」).
# DFIRBatch.reb is a vendor artifact fetched by setup-tools into the gitignored
# tools/ tree, so a key it does not cover cannot be added there and kept under
# version control. Keys added here must clear the same approval flow as a change
# to recmd.maps (本章「RECmdマップ更新承認フロー」).
#
# Category values are matched against recmd.maps[].name in config/config.yaml.
# An unmapped Category is stored as the "unknown" sentinel, not dropped.
#
Keys:
    -
        Description: Autorecover MOFs
        HiveType: SOFTWARE
        Category: WMI
        KeyPath: Microsoft\Wbem\CIMOM
        ValueName: Autorecover MOFs
        Recursive: false
        Comment: "MOF files WMI recompiles when the CIM repository is rebuilt. A path outside %SystemRoot% survives repository deletion and is a strong persistence indicator."
    -
        Description: MOF Self-Install Directory
        HiveType: SOFTWARE
        Category: WMI
        KeyPath: Microsoft\Wbem\CIMOM
        ValueName: MOF Self-Install Directory
        Recursive: false
        Comment: "Directory whose MOF files WMI compiles automatically. Redirecting it makes any dropped MOF self-install."
