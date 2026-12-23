# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""yarp's ``RegistryKey.name()`` without its recursion on a name holding ``\\`` (ADR-0241).

yarp rejects such a name with ``WalkException``, but words the exception with ``self.path()``, which calls ``name()`` again
and never returns. The replacement decodes the name as yarp does and raises :class:`InvalidKeyNameError`, a ``WalkException``
naming the key cell's offset, so every reader sees the ``RegistryException`` it already handles. Importing this module applies it.
"""

from __future__ import annotations

from yarp import Registry, RegistryRecords


class InvalidKeyNameError(Registry.WalkException):
    """yarp's rejection of a key name that holds ``\\``, which no hive Windows writes holds."""


def _name(self: Registry.RegistryKey) -> str:
    name_buf = self.key_node.get_key_name()
    is_ascii = self.registry_file.baseblock.effective_version > 1 and self.key_node.get_flags() & RegistryRecords.KEY_COMP_NAME > 0
    name = Registry.DecodeASCII(name_buf) if is_ascii else Registry.DecodeUnicode(name_buf)
    if "\\" in name:
        msg = f"Key node does not have a valid name, key node offset: {self.cell_relative_offset}"
        raise InvalidKeyNameError(msg)
    return name


Registry.RegistryKey.name = _name
