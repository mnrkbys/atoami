# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Disk image extraction stage (see docs/design/15-disk-image-extraction.md)."""

from __future__ import annotations

from atoami.extract.image_source import FileRef, ImageSource, SnapshotRef, VolumeRef, open_image

__all__ = [
    "FileRef",
    "ImageSource",
    "SnapshotRef",
    "VolumeRef",
    "open_image",
]
