Description: Persistence locations absent from DFIRBatch.reb
Author: AtoAmi
Version: 1.0
Id: 7c2b9a51-3d8e-4f0a-9b6c-1e4d2a7f5c90
Keys:
#
# Repository-owned RECmd batch (docs/design/05-configuration.md「リポジトリ所有のRECmdバッチ」, ADR-0293).
# Registry locations used for persistence that DFIRBatch.reb does not list. Values are output as they are;
# nothing here says whether one is malicious. A location DFIRBatch.reb already lists is not repeated.
# COM servers, TypeLib included, are read from the users' UsrClass.dat only: the machine-wide ones are
# thousands of rows of registered Windows components.
#
Keys:
    -
        Description: LSA Packages
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'Authentication Packages'
        Recursive: false
    -
        Description: LSA Packages
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'Notification Packages'
        Recursive: false
    -
        Description: LSA Packages
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Lsa'
        ValueName: 'Security Packages'
        Recursive: false
    -
        Description: LSA Packages
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Lsa\OSConfig'
        ValueName: 'Security Packages'
        Recursive: false
    -
        Description: LSA Extensions
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\LsaExtensionConfig\LsaSrv'
        ValueName: 'Extensions'
        Recursive: false
    -
        Description: Security Providers
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\SecurityProviders'
        ValueName: 'SecurityProviders'
        Recursive: false
    -
        Description: Print Monitors
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Print\Monitors\*'
        ValueName: 'Driver'
        Recursive: false
    -
        Description: Print Processors
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Print\Environments\*\Print Processors\*'
        ValueName: 'Driver'
        Recursive: false
    -
        Description: Print Providers
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Print\Providers\*'
        ValueName: 'Name'
        Recursive: false
    -
        Description: Time Providers
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Services\W32Time\TimeProviders\*'
        ValueName: 'DllName'
        Recursive: false
    -
        Description: Time Providers
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Services\W32Time\TimeProviders\*'
        ValueName: 'Enabled'
        Recursive: false
    -
        Description: Session Manager Execute
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager'
        ValueName: 'BootExecute'
        Recursive: false
    -
        Description: Session Manager Execute
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager'
        ValueName: 'SetupExecute'
        Recursive: false
    -
        Description: Session Manager Execute
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager'
        ValueName: 'Execute'
        Recursive: false
    -
        Description: Session Manager Execute
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager'
        ValueName: 'S0InitialCommand'
        Recursive: false
    -
        Description: AppCert DLLs
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\AppCertDlls'
        Recursive: false
    -
        Description: Known DLLs
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\KnownDLLs'
        Recursive: false
    -
        Description: Session Manager Subsystems
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\SubSystems'
        ValueName: 'Windows'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\Environment'
        ValueName: 'COR_ENABLE_PROFILING'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\Environment'
        ValueName: 'COR_PROFILER'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\Environment'
        ValueName: 'COR_PROFILER_PATH'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\Environment'
        ValueName: 'CORECLR_ENABLE_PROFILING'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\Environment'
        ValueName: 'CORECLR_PROFILER'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Session Manager\Environment'
        ValueName: 'CORECLR_PROFILER_PATH'
        Recursive: false
    -
        Description: Service Failure Command
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Services\*'
        ValueName: 'FailureCommand'
        Recursive: false
    -
        Description: Network Provider DLLs
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Services\*\NetworkProvider'
        ValueName: 'ProviderPath'
        Recursive: false
    -
        Description: Network Provider Order
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\NetworkProvider\Order'
        ValueName: 'ProviderOrder'
        Recursive: false
    -
        Description: Winsock Autodial DLL
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Services\WinSock2\Parameters'
        ValueName: 'AutodialDLL'
        Recursive: false
    -
        Description: Winsock Namespace Providers
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Services\WinSock2\Parameters\NameSpace_Catalog5\*\*'
        ValueName: 'LibraryPath'
        Recursive: false
    -
        Description: RDP Startup Programs
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Terminal Server\Wds\rdpwd'
        ValueName: 'StartupPrograms'
        Recursive: false
    -
        Description: RDP Initial Program
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\Terminal Server\WinStations\RDP-Tcp'
        ValueName: 'InitialProgram'
        Recursive: false
    -
        Description: Safe Boot Alternate Shell
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\SafeBoot'
        ValueName: 'AlternateShell'
        Recursive: false
    -
        Description: Boot Verification Program
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'ControlSet00*\Control\BootVerificationProgram'
        ValueName: 'ImagePath'
        Recursive: false
    -
        Description: Setup Command Line
        HiveType: SYSTEM
        Category: Persistence
        KeyPath: 'Setup'
        ValueName: 'CmdLine'
        Recursive: false
    -
        Description: AppInit DLLs
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Windows'
        ValueName: 'AppInit_DLLs'
        Recursive: false
    -
        Description: AppInit DLLs
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Windows'
        ValueName: 'LoadAppInit_DLLs'
        Recursive: false
    -
        Description: AppInit DLLs
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Windows'
        ValueName: 'RequireSignedAppInit_DLLs'
        Recursive: false
    -
        Description: Active Setup
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Active Setup\Installed Components\*'
        ValueName: 'StubPath'
        Recursive: false
    -
        Description: Browser Helper Objects
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Explorer\Browser Helper Objects'
        Recursive: true
    -
        Description: AppInit DLLs
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'WOW6432Node\Microsoft\Windows NT\CurrentVersion\Windows'
        ValueName: 'AppInit_DLLs'
        Recursive: false
    -
        Description: AppInit DLLs
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'WOW6432Node\Microsoft\Windows NT\CurrentVersion\Windows'
        ValueName: 'LoadAppInit_DLLs'
        Recursive: false
    -
        Description: AppInit DLLs
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'WOW6432Node\Microsoft\Windows NT\CurrentVersion\Windows'
        ValueName: 'RequireSignedAppInit_DLLs'
        Recursive: false
    -
        Description: Active Setup
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'WOW6432Node\Microsoft\Active Setup\Installed Components\*'
        ValueName: 'StubPath'
        Recursive: false
    -
        Description: Browser Helper Objects
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'WOW6432Node\Microsoft\Windows\CurrentVersion\Explorer\Browser Helper Objects'
        Recursive: true
    -
        Description: Winlogon Extra
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Winlogon'
        ValueName: 'VmApplet'
        Recursive: false
    -
        Description: Winlogon Extra
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Winlogon'
        ValueName: 'Taskman'
        Recursive: false
    -
        Description: Winlogon Extra
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Winlogon'
        ValueName: 'AppSetup'
        Recursive: false
    -
        Description: Winlogon Extra
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Winlogon'
        ValueName: 'GinaDLL'
        Recursive: false
    -
        Description: Winlogon Extra
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Winlogon'
        ValueName: 'System'
        Recursive: false
    -
        Description: Winlogon Notify
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Winlogon\Notify\*'
        ValueName: 'DllName'
        Recursive: false
    -
        Description: GP Extensions
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Winlogon\GPExtensions\*'
        ValueName: 'DllName'
        Recursive: false
    -
        Description: IniFileMapping Shell
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\IniFileMapping\system.ini\boot'
        ValueName: 'Shell'
        Recursive: false
    -
        Description: Netsh Helpers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\NetSh'
        Recursive: false
    -
        Description: AMSI Providers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\AMSI\Providers'
        Recursive: true
    -
        Description: WER Exception Helpers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\Windows Error Reporting\RuntimeExceptionHelperModules'
        Recursive: false
    -
        Description: Minidump Auxiliary DLLs
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\MiniDumpAuxiliaryDlls'
        Recursive: false
    -
        Description: MSDTC OCI Library
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\MSDTC\MTxOCI'
        ValueName: 'OracleOciLib'
        Recursive: false
    -
        Description: MSDTC OCI Library
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\MSDTC\MTxOCI'
        ValueName: 'OracleOciLibPath'
        Recursive: false
    -
        Description: AeDebug
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\AeDebug'
        ValueName: 'Debugger'
        Recursive: false
    -
        Description: AeDebug
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\AeDebug'
        ValueName: 'Auto'
        Recursive: false
    -
        Description: Managed Debugger
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\.NETFramework'
        ValueName: 'DbgManagedDebugger'
        Recursive: false
    -
        Description: Telemetry Controller
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\AppCompatFlags\TelemetryController\*'
        ValueName: 'Command'
        Recursive: false
    -
        Description: Application Shims
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\AppCompatFlags\InstalledSDB\*'
        ValueName: 'DatabasePath'
        Recursive: false
    -
        Description: Application Shims
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Custom\*'
        Recursive: false
    -
        Description: IFEO Verifier
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Image File Execution Options\*'
        ValueName: 'VerifierDlls'
        Recursive: false
    -
        Description: Explorer Shell Extensions
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Explorer\ShellServiceObjects'
        Recursive: true
    -
        Description: Explorer Shell Extensions
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Explorer\SharedTaskScheduler'
        Recursive: true
    -
        Description: Explorer Shell Extensions
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Explorer\ShellExecuteHooks'
        Recursive: true
    -
        Description: Explorer Shell Extensions
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Explorer\ShellIconOverlayIdentifiers'
        Recursive: true
    -
        Description: Explorer Shell Extensions
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\ShellServiceObjectDelayLoad'
        Recursive: false
    -
        Description: Disk Cleanup Handlers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Explorer\VolumeCaches\*'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Accessibility Tools
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Accessibility\ATs\*'
        ValueName: 'StartExe'
        Recursive: false
    -
        Description: Font Drivers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows NT\CurrentVersion\Font Drivers'
        Recursive: false
    -
        Description: MAPI DLL
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Clients\Mail\*'
        ValueName: 'DLLPath'
        Recursive: false
    -
        Description: MAPI DLL
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Clients\Mail\*'
        ValueName: 'DLLPathEx'
        Recursive: false
    -
        Description: Command Processor AutoRun
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Command Processor'
        ValueName: 'AutoRun'
        Recursive: false
    -
        Description: Policy Shell
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Policies\System'
        ValueName: 'Shell'
        Recursive: false
    -
        Description: Group Policy Scripts
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Group Policy\Scripts'
        ValueName: 'Script'
        Recursive: true
    -
        Description: Credential Providers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Authentication\Credential Providers\*'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Credential Providers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\Authentication\PLAP Providers\*'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Office Test
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Office test\Special\Perf'
        Recursive: false
    -
        Description: RunOnceEx
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\RunOnceEx'
        Recursive: true
    -
        Description: RunServices
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\RunServices'
        Recursive: false
    -
        Description: RunServices
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Windows\CurrentVersion\RunServicesOnce'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\exefile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'exefile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\batfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'batfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\cmdfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'cmdfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\comfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'comfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\htafile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'htafile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\piffile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'piffile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\regfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'regfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\scrfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'scrfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\txtfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'txtfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\mscfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'mscfile\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\ms-settings\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'ms-settings\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\Folder\shell\open\command'
        Recursive: false
    -
        Description: File Association Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'Folder\shell\open\command'
        Recursive: false
    -
        Description: Context Menu Handlers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\*\shellex\ContextMenuHandlers\*'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Context Menu Handlers
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: '*\shellex\ContextMenuHandlers\*'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Context Menu Handlers
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\Directory\Background\shellex\ContextMenuHandlers\*'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Context Menu Handlers
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'Directory\Background\shellex\ContextMenuHandlers\*'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Protocol Handler Commands
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\search-ms\shell\open\command'
        Recursive: false
    -
        Description: Protocol Handler Commands
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'search-ms\shell\open\command'
        Recursive: false
    -
        Description: COM TreatAs
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Classes\CLSID\*\TreatAs'
        ValueName: '(default)'
        Recursive: false
    -
        Description: COM TreatAs
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'CLSID\*\TreatAs'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Per-User COM Servers
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'CLSID\*\InprocServer32'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Per-User COM Servers
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'CLSID\*\LocalServer32'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Per-User COM Servers
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'WOW6432Node\CLSID\*\InprocServer32'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Per-User COM Servers
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'WOW6432Node\CLSID\*\LocalServer32'
        ValueName: '(default)'
        Recursive: false
    -
        Description: COM TreatAs
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'WOW6432Node\CLSID\*\TreatAs'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Per-User TypeLib
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'TypeLib\*\*\*\win32'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Per-User TypeLib
        HiveType: USRCLASS
        Category: Persistence
        KeyPath: 'TypeLib\*\*\*\win64'
        ValueName: '(default)'
        Recursive: false
    -
        Description: Windows Load and Run
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Windows NT\CurrentVersion\Windows'
        ValueName: 'Load'
        Recursive: false
    -
        Description: Windows Load and Run
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Windows NT\CurrentVersion\Windows'
        ValueName: 'Run'
        Recursive: false
    -
        Description: Logon Script
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Environment'
        ValueName: 'UserInitMprLogonScript'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Environment'
        ValueName: 'COR_ENABLE_PROFILING'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Environment'
        ValueName: 'COR_PROFILER'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Environment'
        ValueName: 'COR_PROFILER_PATH'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Environment'
        ValueName: 'CORECLR_ENABLE_PROFILING'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Environment'
        ValueName: 'CORECLR_PROFILER'
        Recursive: false
    -
        Description: Profiler Environment
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Environment'
        ValueName: 'CORECLR_PROFILER_PATH'
        Recursive: false
    -
        Description: Screensaver
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Control Panel\Desktop'
        ValueName: 'SCRNSAVE.EXE'
        Recursive: false
    -
        Description: Command Processor AutoRun
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Command Processor'
        ValueName: 'AutoRun'
        Recursive: false
    -
        Description: Policy Run
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Windows\CurrentVersion\Policies\Explorer\Run'
        Recursive: false
    -
        Description: Policy Shell
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Windows\CurrentVersion\Policies\System'
        ValueName: 'Shell'
        Recursive: false
    -
        Description: Group Policy Scripts
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Windows\CurrentVersion\Group Policy\Scripts'
        ValueName: 'Script'
        Recursive: true
    -
        Description: Office Test
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office test\Special\Perf'
        Recursive: false
    -
        Description: RunOnceEx
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Windows\CurrentVersion\RunOnceEx'
        Recursive: true
    -
        Description: RunServices
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Windows\CurrentVersion\RunServices'
        Recursive: false
    -
        Description: RunServices
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Windows\CurrentVersion\RunServicesOnce'
        Recursive: false
    -
        Description: Office Add-ins
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Office\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Office\*\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'WOW6432Node\Microsoft\Office\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'WOW6432Node\Microsoft\Office\*\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Office\ClickToRun\REGISTRY\MACHINE\Software\Microsoft\Office\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Office\ClickToRun\REGISTRY\MACHINE\Software\Microsoft\Office\*\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Office\ClickToRun\REGISTRY\MACHINE\Software\Wow6432Node\Microsoft\Office\*\Addins'
        Recursive: true
    -
        Description: Office Add-ins
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Microsoft\Office\ClickToRun\REGISTRY\MACHINE\Software\Wow6432Node\Microsoft\Office\*\*\Addins'
        Recursive: true
    -
        Description: Excel Startup Options
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\Excel\Options'
        Recursive: false
    -
        Description: Word Startup Options
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\Word\Options'
        ValueName: 'STARTUP-PATH'
        Recursive: false
    -
        Description: Word Startup Options
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\Word\Options'
        ValueName: 'GlobalDotName'
        Recursive: false
    -
        Description: Outlook Home Page
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\Outlook\WebView\*'
        ValueName: 'URL'
        Recursive: false
    -
        Description: Outlook Home Page
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\Outlook\Today'
        ValueName: 'Url'
        Recursive: false
    -
        Description: Outlook Macro Security
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\Outlook\Security'
        ValueName: 'Level'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\*\Security'
        ValueName: 'VBAWarnings'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\*\Security'
        ValueName: 'AccessVBOM'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\*\Security'
        ValueName: 'blockcontentexecutionfrominternet'
        Recursive: false
    -
        Description: Office Trusted Locations
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Microsoft\Office\*\*\Security\Trusted Locations'
        Recursive: true
    -
        Description: Excel Startup Options
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\Excel\Options'
        Recursive: false
    -
        Description: Word Startup Options
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\Word\Options'
        ValueName: 'STARTUP-PATH'
        Recursive: false
    -
        Description: Word Startup Options
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\Word\Options'
        ValueName: 'GlobalDotName'
        Recursive: false
    -
        Description: Outlook Home Page
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\Outlook\WebView\*'
        ValueName: 'URL'
        Recursive: false
    -
        Description: Outlook Home Page
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\Outlook\Today'
        ValueName: 'Url'
        Recursive: false
    -
        Description: Outlook Macro Security
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\Outlook\Security'
        ValueName: 'Level'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\*\Security'
        ValueName: 'VBAWarnings'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\*\Security'
        ValueName: 'AccessVBOM'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\*\Security'
        ValueName: 'blockcontentexecutionfrominternet'
        Recursive: false
    -
        Description: Office Trusted Locations
        HiveType: NTUSER
        Category: Persistence
        KeyPath: 'Software\Policies\Microsoft\Office\*\*\Security\Trusted Locations'
        Recursive: true
    -
        Description: Excel Startup Options
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\Excel\Options'
        Recursive: false
    -
        Description: Word Startup Options
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\Word\Options'
        ValueName: 'STARTUP-PATH'
        Recursive: false
    -
        Description: Word Startup Options
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\Word\Options'
        ValueName: 'GlobalDotName'
        Recursive: false
    -
        Description: Outlook Home Page
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\Outlook\WebView\*'
        ValueName: 'URL'
        Recursive: false
    -
        Description: Outlook Home Page
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\Outlook\Today'
        ValueName: 'Url'
        Recursive: false
    -
        Description: Outlook Macro Security
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\Outlook\Security'
        ValueName: 'Level'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\*\Security'
        ValueName: 'VBAWarnings'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\*\Security'
        ValueName: 'AccessVBOM'
        Recursive: false
    -
        Description: Office Macro Security
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\*\Security'
        ValueName: 'blockcontentexecutionfrominternet'
        Recursive: false
    -
        Description: Office Trusted Locations
        HiveType: SOFTWARE
        Category: Persistence
        KeyPath: 'Policies\Microsoft\Office\*\*\Security\Trusted Locations'
        Recursive: true
