Description: Defence and logging settings absent from DFIRBatch.reb
Author: AtoAmi
Version: 1.0
Id: 3f6d8c14-7a52-4e90-b1d3-9c04a6e2f718
#
# Repository-owned RECmd batch (docs/design/05-configuration.md「リポジトリ所有のRECmdバッチ」, ADR-0300).
# Settings that decide what a host defends against and records. Values are output as they are; nothing here
# says whether one is good. A location DFIRBatch.reb or persistence.reb already lists is not repeated.
# Left out on purpose: WINEVT\Channels ChannelAccess (about 1,000 rows of Windows defaults per host) and the
# BFE persistent filters (binary values that RECmd prints as "(Binary data)").
#
Keys:
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'LmCompatibilityLevel'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'NoLMHash'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'RunAsPPL'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'RunAsPPLBoot'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'LsaCfgFlags'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'DsrmAdminLogonBehavior'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'RestrictAnonymous'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'RestrictAnonymousSAM'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'LimitBlankPasswordUse'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'SCENoApplyLegacyAuditPolicy'
        Recursive: false
    -
        Description: LSA Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'CrashOnAuditFail'
        Recursive: false
    -
        Description: NTLM Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa\MSV1_0'
        ValueName: 'NtlmMinClientSec'
        Recursive: false
    -
        Description: NTLM Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa\MSV1_0'
        ValueName: 'NtlmMinServerSec'
        Recursive: false
    -
        Description: NTLM Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa\MSV1_0'
        ValueName: 'RestrictSendingNTLMTraffic'
        Recursive: false
    -
        Description: NTLM Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa\MSV1_0'
        ValueName: 'RestrictReceivingNTLMTraffic'
        Recursive: false
    -
        Description: NTLM Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\Lsa\MSV1_0'
        ValueName: 'AuditReceivingNTLMTraffic'
        Recursive: false
    -
        Description: Audit Policy
        HiveType: SECURITY
        Category: Event Logs
        KeyPath: 'Policy\PolAdtEv'
        Recursive: false
    -
        Description: Event Log Settings
        HiveType: SYSTEM
        Category: Event Logs
        KeyPath: 'ControlSet00*\Services\EventLog\*'
        ValueName: 'MaxSize'
        Recursive: false
    -
        Description: Event Log Settings
        HiveType: SYSTEM
        Category: Event Logs
        KeyPath: 'ControlSet00*\Services\EventLog\*'
        ValueName: 'Retention'
        Recursive: false
    -
        Description: Event Log Settings
        HiveType: SYSTEM
        Category: Event Logs
        KeyPath: 'ControlSet00*\Services\EventLog\*'
        ValueName: 'File'
        Recursive: false
    -
        Description: Event Log Settings
        HiveType: SYSTEM
        Category: Event Logs
        KeyPath: 'ControlSet00*\Services\EventLog\*'
        ValueName: 'AutoBackupLogFiles'
        Recursive: false
    -
        Description: Event Log Settings
        HiveType: SYSTEM
        Category: Event Logs
        KeyPath: 'ControlSet00*\Services\EventLog\*'
        ValueName: 'CustomSD'
        Recursive: false
    -
        Description: Event Log Policy
        HiveType: SOFTWARE
        Category: Event Logs
        KeyPath: 'Policies\Microsoft\Windows\EventLog\*'
        ValueName: 'MaxSize'
        Recursive: false
    -
        Description: Event Log Policy
        HiveType: SOFTWARE
        Category: Event Logs
        KeyPath: 'Policies\Microsoft\Windows\EventLog\*'
        ValueName: 'Retention'
        Recursive: false
    -
        Description: Event Log Policy
        HiveType: SOFTWARE
        Category: Event Logs
        KeyPath: 'Policies\Microsoft\Windows\EventLog\*'
        ValueName: 'AutoBackupLogFiles'
        Recursive: false
    -
        Description: Event Log Policy
        HiveType: SOFTWARE
        Category: Event Logs
        KeyPath: 'Policies\Microsoft\Windows\EventLog\*'
        ValueName: 'ChannelAccess'
        Recursive: false
    -
        Description: Crash Dump Settings
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\CrashControl'
        Recursive: false
    -
        Description: Local Dumps
        HiveType: SOFTWARE
        Category: Threat Hunting
        KeyPath: 'Microsoft\Windows\Windows Error Reporting\LocalDumps'
        Recursive: true
    -
        Description: PowerShell Policy
        HiveType: SOFTWARE
        Category: Event Logs
        KeyPath: 'Policies\Microsoft\Windows\PowerShell'
        Recursive: true
    -
        Description: PowerShell Core Policy
        HiveType: SOFTWARE
        Category: Event Logs
        KeyPath: 'Policies\Microsoft\PowerShellCore'
        Recursive: true
    -
        Description: PowerShell Policy
        HiveType: NTUSER
        Category: Event Logs
        KeyPath: 'Software\Policies\Microsoft\Windows\PowerShell'
        Recursive: true
    -
        Description: PowerShell Core Policy
        HiveType: NTUSER
        Category: Event Logs
        KeyPath: 'Software\Policies\Microsoft\PowerShellCore'
        Recursive: true
    -
        Description: Process Creation Command Line
        HiveType: SOFTWARE
        Category: Event Logs
        KeyPath: 'Microsoft\Windows\CurrentVersion\Policies\System\Audit'
        ValueName: 'ProcessCreationIncludeCmdLine_Enabled'
        Recursive: false
    -
        Description: Remote UAC
        HiveType: SOFTWARE
        Category: Threat Hunting
        KeyPath: 'Microsoft\Windows\CurrentVersion\Policies\System'
        ValueName: 'LocalAccountTokenFilterPolicy'
        Recursive: false
    -
        Description: Code Integrity
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\CI\Config'
        Recursive: false
    -
        Description: Code Integrity
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\CI\Policy'
        Recursive: false
    -
        Description: Device Guard
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\DeviceGuard'
        ValueName: 'EnableVirtualizationBasedSecurity'
        Recursive: false
    -
        Description: Device Guard
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\DeviceGuard'
        ValueName: 'RequirePlatformSecurityFeatures'
        Recursive: false
    -
        Description: Device Guard
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\DeviceGuard'
        ValueName: 'Locked'
        Recursive: false
    -
        Description: Device Guard Policy
        HiveType: SOFTWARE
        Category: Threat Hunting
        KeyPath: 'Policies\Microsoft\Windows\DeviceGuard'
        Recursive: false
    -
        Description: Safe Mode Shell
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\SafeBoot'
        ValueName: 'AlternateShell'
        Recursive: false
    -
        Description: Safe Mode Minimal
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\SafeBoot\Minimal\*'
        Recursive: false
    -
        Description: Safe Mode Network
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\SafeBoot\Network\*'
        Recursive: false
    -
        Description: MiniNt
        HiveType: SYSTEM
        Category: Threat Hunting
        KeyPath: 'ControlSet00*\Control\MiniNt'
        Recursive: false
    -
        Description: Cryptography SIP
        HiveType: SOFTWARE
        Category: Threat Hunting
        KeyPath: 'Microsoft\Cryptography\OID\EncodingType 0\*\*'
        ValueName: 'Dll'
        Recursive: false
    -
        Description: Cryptography SIP
        HiveType: SOFTWARE
        Category: Threat Hunting
        KeyPath: 'Microsoft\Cryptography\OID\EncodingType 0\*\*'
        ValueName: 'FuncName'
        Recursive: false
    -
        Description: Trust Providers
        HiveType: SOFTWARE
        Category: Threat Hunting
        KeyPath: 'Microsoft\Cryptography\Providers\Trust\*\*'
        ValueName: '$DLL'
        Recursive: false
    -
        Description: Security Center Providers
        HiveType: SOFTWARE
        Category: Threat Hunting
        KeyPath: 'Microsoft\Security Center\Provider'
        Recursive: true
    -
        Description: AMSI for Scripts
        HiveType: NTUSER
        Category: Threat Hunting
        KeyPath: 'Software\Microsoft\Windows Script\Settings'
        ValueName: 'AmsiEnable'
        Recursive: false
    -
        Description: Attachment Zone Information
        HiveType: SOFTWARE
        Category: Threat Hunting
        KeyPath: 'Microsoft\Windows\CurrentVersion\Policies\Attachments'
        Recursive: false
    -
        Description: .NET ETW
        HiveType: SOFTWARE
        Category: Event Logs
        KeyPath: 'Microsoft\.NETFramework'
        ValueName: 'ETWEnabled'
        Recursive: false
    -
        Description: Attachment Zone Information
        HiveType: NTUSER
        Category: Threat Hunting
        KeyPath: 'Software\Microsoft\Windows\CurrentVersion\Policies\Attachments'
        Recursive: false
    -
        Description: .NET ETW
        HiveType: NTUSER
        Category: Event Logs
        KeyPath: 'Software\Microsoft\.NETFramework'
        ValueName: 'ETWEnabled'
        Recursive: false
