# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Concrete setup handlers."""

from atoami.tool_setup.handlers.capa import CapaSetupHandler
from atoami.tool_setup.handlers.cyberchef import CyberchefSetupHandler
from atoami.tool_setup.handlers.die import DieSetupHandler
from atoami.tool_setup.handlers.evtx_dump import EvtxDumpSetupHandler
from atoami.tool_setup.handlers.eztools import EZToolsSetupHandler
from atoami.tool_setup.handlers.floss import FlossSetupHandler
from atoami.tool_setup.handlers.hayabusa import HayabusaSetupHandler
from atoami.tool_setup.handlers.juntei import JunteiSetupHandler
from atoami.tool_setup.handlers.memprocfs import MemProcFSSetupHandler
from atoami.tool_setup.handlers.pstrings import PstringsSetupHandler
from atoami.tool_setup.handlers.rg import RgSetupHandler
from atoami.tool_setup.handlers.sevenzip import SevenZipSetupHandler
from atoami.tool_setup.handlers.speakeasy import SpeakeasySetupHandler
from atoami.tool_setup.handlers.tesseract import TesseractSetupHandler
from atoami.tool_setup.handlers.volatility3 import Volatility3SetupHandler
from atoami.tool_setup.handlers.yara_forge import YaraForgeSetupHandler
from atoami.tool_setup.handlers.yara_x import YaraXSetupHandler

__all__ = [
    "CapaSetupHandler",
    "CyberchefSetupHandler",
    "DieSetupHandler",
    "EZToolsSetupHandler",
    "EvtxDumpSetupHandler",
    "FlossSetupHandler",
    "HayabusaSetupHandler",
    "JunteiSetupHandler",
    "MemProcFSSetupHandler",
    "PstringsSetupHandler",
    "RgSetupHandler",
    "SevenZipSetupHandler",
    "SpeakeasySetupHandler",
    "TesseractSetupHandler",
    "Volatility3SetupHandler",
    "YaraForgeSetupHandler",
    "YaraXSetupHandler",
]
