# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Volatility 3 plugin ``lsass_master_keys.LsassMasterKeys``: the DPAPI master keys LSASS holds in a Windows memory image (ADR-0129).

EXPERIMENTAL. It calls pypykatz's ``go_volatility3``, which is not a documented or versioned pypykatz interface; re-check it
against a memory image whose answer is known after every ``setup-tools pin --tool volatility3`` update.

This file runs inside the Volatility environment, loaded with ``-p <this directory>``, so it uses Volatility and pypykatz only
and never imports ``atoami``. ``packages=["dpapi"]`` restricts pypykatz to the DPAPI package: no other credential
(NT hash, plaintext password, ...) is ever extracted. The default, ``["all"]``, must not be used here.

The rows carry no account: ``credtype``, ``masterkey``, ``masterkey(sha1)`` and ``key_guid`` only. See README.md.
"""

from __future__ import annotations

from pypykatz.pypykatz import pypykatz as Pypykatz  # noqa: N812 -- the class is named in lower case upstream
from volatility3.framework import interfaces, renderers
from volatility3.framework.configuration import requirements
from volatility3.plugins.windows import pslist

#: The only pypykatz package this plugin may run.
_PACKAGES = ["dpapi"]


class LsassMasterKeys(interfaces.plugins.PluginInterface):
    """Lists the DPAPI master key GUID/key pairs in LSASS's memory (no other credential)."""

    _required_framework_version = (2, 0, 0)
    _version = (1, 0, 0)

    @classmethod
    def get_requirements(cls) -> list:
        return [
            requirements.ModuleRequirement(name="kernel", description="Windows kernel", architectures=["Intel32", "Intel64"]),
            requirements.VersionRequirement(name="pslist", component=pslist.PsList, version=(3, 0, 0)),
        ]

    def run(self) -> renderers.TreeGrid:
        return Pypykatz.go_volatility3(self, packages=_PACKAGES)
