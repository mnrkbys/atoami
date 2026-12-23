# ADR-0033: Pin the Culture EZ Tools Format Timestamps With

- Status: Accepted
- Date: 2026-09-26
- Scope: `docs/design/08-runner-contract.md`「外部ツールの起動」「.NETツールのカルチャ」, `docs/design/07-job-scheduler.md`「設定整合エラー（fail-fast）」, `docs/design/10-normalized-schema.md`「registry_entries」, `docs/design/14-quality-and-ops.md` 14.2, `runners/tool_exec.py`, `runners/regional_format.py`, the EZ Tools runners

## Context

The EZ Tools that the runners drive (RECmd, LECmd, JLECmd, MFTECmd, AmcacheParser and, on Windows, PECmd) are .NET programs. They format dates with the process's current culture. Nothing in the pipeline set that culture. On Linux it followed the operator's shell. On Windows it followed the analyst's regional format. ADR-0028 kept ICU so that the Linux output would not come from a mode Windows never uses. It did not pin the culture itself.

We ran the tools on Linux over the sample artifacts, each under several of 23 locales, and compared the outputs. Three kinds of difference appeared.

1. RECmd's EventLog Providers (ETW) plugin writes `LastWriteTimestamp` with the culture's general date/time pattern: `4/14/2026 5:10:08 AM +00:00` in en-US, `2026/04/14 5:10:08 +00:00` in ja-JP and `14.04.2026 05:10:08 +00:00` in de-DE. Free-text values such as the shell-item `Details` of the PidlMRU plugins vary the same way. That includes digit grouping (`188,156` against `188.156`) and the minus sign.
2. Columns written with a fixed custom pattern, `yyyy-MM-dd HH:mm:ss.fffffff`, still follow the culture's calendar. th-TH gives `2569-07-05 …` (Thai Buddhist), and fa-IR and ps-AF give `1405-04-14 …` (Persian). The shape is unchanged, so the runners' timestamp normalizer accepts the value, and a wrong year reaches `normalized.sqlite` with no warning. This affected every timestamp column of JLECmd and AmcacheParser and RECmd's `ValueData` timestamps. Under fa-IR, AmcacheParser also crashed while formatting `0001-01-01`, and most of its CSVs were never written.
3. In a custom pattern, `:` stands for the culture's time separator. fi-FI, da-DK and id-ID give `2026-07-05 23.30.22.7592951`. The normalizer rejects that, and the JLECmd and AmcacheParser runners drop every row that has no readable timestamp, so the result is silently empty.

Unaffected: RECmd's own `LastWriteTimestamp`, LECmd's JSON and MFTECmd's `$J` JSON (their serializer is culture-invariant). Nor did `/`, the `.` before the fraction, or digit shapes matter: the columns use `-` literally, and .NET never substitutes native digits.

The runners passed `--mp` to LECmd, JLECmd, AmcacheParser and PECmd for seven-digit fractions. `--mp` makes a tool ignore `--dt` and use its own `yyyy-MM-dd HH:mm:ss.fffffff`, whose unquoted `:` is the culture's separator. With `--mp` dropped and `--dt "yyyy-MM-dd HH':'mm':'ss.fffffffK"` passed instead, the quoted `:` is written literally in every culture, the seven digits stay, and `K` appends the value's own offset. Under fi-FI the JLECmd and AmcacheParser output became byte-identical to C.UTF-8. The format does not change the calendar: `yyyy` still counts in the culture's calendar, and th-TH still gives 2569.

Which output `--dt` reaches differs by tool. It formats JLECmd's and AmcacheParser's CSV columns, the values RECmd converts to dates itself, and the date fields RECmd serializes into its JSON and plugin files. Those serialized fields, `LastWriteTimestamp` among them, are written in the invariant culture. LECmd's and PECmd's JSON use the round-trip `o` format and MFTECmd's JSON uses ISO 8601, so neither depends on the culture's separator, with or without `--dt`. What `--dt` does not reach is the text a RECmd plugin formats itself, such as the ETW `LastWriteTimestamp` and the PidlMRU `Details`, and the dates inside the free-text `ValueData` fields. Those stay culture-formatted (item 1), time separator included.

With `K`, every offset the tools wrote was `+00:00`, or `Z` for RECmd values held as UTC `DateTime`. The output was byte-identical, apart from RECmd's run-to-run row order, with the process time zone set to UTC, Asia/Tokyo or America/New_York.

.NET on Linux takes its culture from `LC_ALL`, then `LC_MESSAGES`, then `LANG`, through ICU. It ignores `LC_TIME`, and the glibc locale does not have to be installed. On Windows it takes the culture from the user's regional format, including user overrides of formats and calendar. It reads no environment variable for this, and no runtimeconfig setting selects a culture.

## Decision

**Every EZ Tool is launched with `--dt "yyyy-MM-dd HH':'mm':'ss.fffffffK"` and without `--mp`.** The rule is the same for all six, including the tools whose JSON the format does not reach, so that no runner needs its own. PECmd runs only on Windows. Its JSON uses the `o` format per its source, so dropping `--mp` does not change what the runner reads.

**On Linux, a `.dll` tool is launched with `LC_ALL=C.UTF-8`.** `tool_exec` overrides that one variable on top of the parent's environment. `C.UTF-8` maps to the invariant culture: Gregorian calendar, `:` as time separator, with ICU still loaded. Tools that are not launched through `tools.dotnet` get the parent's environment unchanged.

**On Windows, a run that includes an EZ Tools task first checks the calendar of the user's default locale and refuses to start with `E_SYSTEM_REGIONAL_FORMAT_UNSUPPORTED` if it is not Gregorian.** An EZ Tools task is one whose tool key is `recmd`, `lecmd`, `jlecmd`, `mftecmd`, `amcache_parser` or `pecmd`. The time separator is not checked, because the format above fixes it.

- The calendar (`LOCALE_ICALENDARTYPE`) must be one of the six Gregorian variants: `CAL_GREGORIAN`, `CAL_GREGORIAN_US`, `CAL_GREGORIAN_ME_FRENCH`, `CAL_GREGORIAN_ARABIC`, `CAL_GREGORIAN_XLIT_ENGLISH` or `CAL_GREGORIAN_XLIT_FRENCH`. .NET builds a `GregorianCalendar` for exactly these, differing only in the language of the names. Every other value is refused, including the Japanese era calendar that ja-JP offers.
- The value is read with user overrides, as .NET reads it for the current culture. A locale or calendar that cannot be read also refuses the run.
- The message names the locale, the calendar and the setting to change.
- The code keeps its name. The calendar is part of the regional format, and that is the setting the analyst has to change.

The lookup follows .NET 9.0.20 (`dotnet/runtime` tag `v9.0.20`, `src/libraries/System.Private.CoreLib/src/System/Globalization/`):

- `CultureInfo.Windows.cs`: `GetUserDefaultLocaleName`, which reads the name as `LOCALE_SNAME` of `LOCALE_NAME_USER_DEFAULT`
- `CultureData.Windows.cs`: `_bUseOverrides` and `ShouldUseUserOverrideNlsData`, which make the current culture read the NLS data with user overrides even under ICU
- `CalendarData.Windows.cs`: `GetCalendarsCore`, which puts the user's calendar first
- `CultureInfo.cs`: `GetCalendarInstanceRare`, which maps calendar IDs to calendar classes

These files are identical in `v9.0.9`.

**Values that the tools write as culture-formatted strings are stored as written.** This covers the ETW plugin's `LastWriteTimestamp` and the free-text values. On Linux they always take the invariant form. On Windows they follow the regional format, and chapter 10 documents that as a known difference.

## Alternatives Considered

### A. Inject a startup hook that sets the culture on both platforms

Rejected. `DOTNET_STARTUP_HOOKS` can load a small assembly that sets `CultureInfo.DefaultThreadCurrentCulture` before `Main` runs. The output would then be identical on every host, and the ETW value could be parsed with one fixed pattern. But the project would have to build and ship its own .NET binary, which needs an SDK or a checked-in binary, and give `setup-tools` a way to place it. It would also run project code inside the forensic tools' processes, which has to be accounted for. The hook stops working silently if EZ Tools ever ships trimmed, AOT or self-contained builds. The pre-run check prevents the damage, the silent wrong years and dropped rows, at a fraction of that cost. The remaining difference, how culture-formatted strings look on Windows, does not touch any column a query relies on.

### B. Re-parse the culture-formatted values in the runners

Rejected. The strings do not identify their culture. `05/06/2026 05:10:08 +00:00` is 6 May under en-US and the invariant culture but 5 June under en-GB and fr-FR. In the sample, 14 of the 496 ETW rows had such a date. `14/4/2569` and `1405/1/25` parse as valid Gregorian years. Windows also allows any user-defined pattern. Re-parsing would also leave items 2 and 3 of the Context, the damage to fixed-pattern columns, untouched, and those matter far more.

### C. Pin Linux to `en_US.UTF-8` instead of `C.UTF-8`

Rejected. en-US is the most common Windows format, but it still differs from any given analyst's Windows. It adds `AM`/`PM` and unpadded fields to the ETW value (`4/14/2026 5:10:08 AM`). And it is a named culture whose data comes from ICU and can change between ICU releases. The invariant culture is fixed by .NET itself, and it is also what .NET falls back to when no locale variable is set at all.

### D. Warn and continue on Windows instead of refusing

Rejected. The failures in question are silent. A run that continues produces wrong years or an empty result, and a warning in `status.json` does not stop that data from being queried as if it were correct. Changing the regional format is a one-time fix for the analyst, while a run that already produced damaged data has to be found and redone.

### E. Also refuse a Windows time separator other than `:`

Rejected. This was the first form of this decision. It derived the separator from the long time format the way .NET does, including .NET's special case for `fr-CA`. That reproduces .NET internals that can change in any release, and a mismatch would either refuse a working setup or pass a broken one. Quoting `:` in `--dt` removes the dependency on the separator altogether, so a locale such as fi-FI, or a user format such as `HH.mm.ss`, runs to completion.

### G. Keep `--mp`

Rejected. `--mp` overrides `--dt`, so the separator would stay the culture's.

### H. Append a literal `Z` instead of `K`

Rejected. A literal `Z` would label every value UTC whatever it actually is. If a column ever carried local time, it would be shown as UTC with nothing to reveal the error. `K` writes the offset the value really has.

### I. No offset at all

Rejected. The values are UTC, but only by the tools' convention. Nothing in the output would say so, and the normalizer would have to assume it. With `K` the output states it, and the normalizer converts whatever offset appears.

### F. Accept `.` as a time separator in the runners' normalizer

Rejected. It moves knowledge of culture formats into the runners and still covers only one of the separators a user can configure.

## Consequences

### Positive

- The wrong-year and empty-result failures cannot occur on either platform. On Linux the whole output of every EZ Tool, free text included, no longer depends on the operator's shell.
- The separator no longer depends on the culture on either platform, and the fix is an argument, not a check that imitates .NET.
- The raw output states that its times are UTC.
- On Linux the calendar is pinned by one environment variable in the launch rule ADR-0028 introduced.
- The Windows check runs once per run, before anything is written, and says exactly which setting to change.

### Negative

- On Windows, the ETW value and the free-text values still follow the regional format. The same evidence analyzed on two Windows hosts, or on Windows and Linux, can give different strings in `details`.
- The Windows check reproduces how .NET picks the calendar rather than asking .NET. If .NET changes that, the check can disagree with what the tools actually write.
- The raw output of RECmd, JLECmd and AmcacheParser now ends its times in `+00:00` (or `Z`). RECmd's plugin date fields and converted `ValueData` are stored in `details` as written, so those strings gain the suffix too. The normalized time columns are unchanged.
- On Windows, the text RECmd's plugins format themselves and the dates inside its free-text values still follow the culture, time separator included.
- The check calls Win32 through `ctypes`, which cannot be exercised on Linux. The tests replace the call, and the real call was not run on Windows when this was decided.
- An analyst on a refused regional format must change a Windows setting before EZ Tools tasks can run.

## Revisit When

- .NET changes the user-override rule, `GetCalendarsCore` or `GetCalendarInstanceRare`. Check these whenever the runtime the tools run on moves past 9.0, for example when ADR-0028's `dotnet_channel` moves.
- An EZ Tool changes how `--dt` and `--mp` interact, or starts writing a column that `--dt` does not reach in a culture-dependent form.
- EZ Tools start setting their own culture or writing dates culture-invariantly. The check and the environment variable then become unnecessary.
- The Windows-dependent form of the culture-formatted strings starts to matter, for example for comparing results across hosts. Alternative A is then the way to make them identical.
- Another .NET tool is added to the runners. It joins the set of tool keys the Windows check covers.

## References

- ADR-0028 (Run EZ Tools on Linux with a private .NET runtime and required ICU)
- `docs/design/08-runner-contract.md`「外部ツールの起動」「.NETツールのカルチャ」
- `docs/design/10-normalized-schema.md`「registry_entries」
- .NET runtime source, https://github.com/dotnet/runtime/tree/v9.0.20/src/libraries/System.Private.CoreLib/src/System/Globalization (read 2026-09-26)
- Win32 `GetLocaleInfoEx`, `LOCALE_ICALENDARTYPE` and the `CAL_*` calendar identifiers (Windows SDK `winnls.h`)
- EZ Tools source (`Program.cs` of RECmd, LECmd, JLECmd, MFTECmd, AmcacheParser and PECmd, read 2026-09-26): the `--mp` override of `--dt` and the JSON date handling
