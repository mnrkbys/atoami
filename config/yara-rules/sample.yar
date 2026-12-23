/*
 * A small rule set for yara_x.scan's rule_set "sample" (docs/mcp/06-evidence-access.md「規則の集まり」).
 *
 * Rules an operator keeps go beside this file in config/yara-rules/ and are named in
 * mcp.adhoc.yara.rule_sets of config/mcp.yaml. Only this file is tracked by git.
 *
 * Each rule says what it finds, not that the file is malicious: a match is a reason to look,
 * and the meta fields come back on every row of a scan.
 */

import "pe"

rule embedded_pe_after_offset_zero
{
    meta:
        description = "A PE image starts somewhere after the first byte: a module carried inside another file, a dropper's payload, or a module embedded in a dumped memory region"
        hint = "the match's offset is where the MZ header starts; carve it with start_adhoc_derivation carve.range, or use pe_headers on a memory_dir"
        reference = "https://learn.microsoft.com/en-us/windows/win32/debug/pe-format#ms-dos-stub-image-only"
    strings:
        // MZ, then the standard DOS stub's message at offset 0x4E
        $pe = { 4D 5A [76] 54 68 69 73 20 70 72 6F 67 72 61 6D 20 63 61 6E 6E 6F 74 20 62 65 20 72 75 6E }
    condition:
        #pe > 1 or ( #pe == 1 and not $pe at 0 )
}

rule upx_packed_pe
{
    meta:
        description = "A PE whose sections are named UPX0 and UPX1, the names UPX gives them: the file may be packed with UPX, which would hide its code and strings from static analysis"
        hint = "confirm that it is packed (die.scan names the packer, die.entropy shows high entropy, pe_imports shows a tiny import table) before reading capa and FLOSS results on it"
        reference = "https://upx.github.io/"
    condition:
        pe.is_pe
        and for any section in pe.sections : ( section.name == "UPX0" )
        and for any section in pe.sections : ( section.name == "UPX1" )
}

rule base64_encoded_pe_header
{
    meta:
        description = "The Base64 encoding of an MZ header at the start of a PE (TVqQAAMAAAAEAAAA): a PE carried as text, in a script, a document, a registry value or a log"
        hint = "decode the Base64 run around the match to get the PE"
        reference = "https://learn.microsoft.com/en-us/windows/win32/debug/pe-format#ms-dos-stub-image-only"
    strings:
        $b64 = "TVqQAAMAAAAEAAAA" ascii wide
    condition:
        $b64
}

rule powershell_encoded_command
{
    meta:
        description = "A PowerShell command line that passes an encoded command (-EncodedCommand, -e, -ec, or a prefix of EncodedCommand, after - or /) followed by a long Base64 argument"
        hint = "the argument is Base64 of UTF-16LE text"
        reference = "https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_pwsh#-encodedcommand---e---ec"
    strings:
        $ps = "powershell" nocase ascii wide
        $enc = /\s[-\/](e|ec|en(c(o(d(e(d(c(o(m(m(a(n(d)?)?)?)?)?)?)?)?)?)?)?)?)\s+[A-Za-z0-9+\/]{40,}={0,2}/ nocase ascii wide
    condition:
        $ps and $enc
}
