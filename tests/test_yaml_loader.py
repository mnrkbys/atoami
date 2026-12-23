# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``vocabulary.load_yaml`` and the loader preference it implements.

The catalogs and the rules file are read with libyaml's ``CSafeLoader`` when it is
installed, and with the pure-Python ``SafeLoader`` otherwise (docs/design/03-data-model.md
3.2.1). The speedup is only safe if both loaders read these files identically, so the
comparison is pinned here for every packaged YAML the package reads.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from atoami.runners.browser.search_engines import RULES_PATH
from atoami.vocabulary import BROWSER_CATALOG_PATH, MEMORY_CATALOG_PATH, SRUM_CATALOG_PATH, load_yaml

#: The packaged YAML the package reads through ``load_yaml`` under a fixed path; every
#: other read takes a caller- or user-supplied path (case manifests, configs, profiles).
PACKAGE_YAMLS = [MEMORY_CATALOG_PATH, SRUM_CATALOG_PATH, BROWSER_CATALOG_PATH, RULES_PATH]


@pytest.mark.skipif(not hasattr(yaml, "CSafeLoader"), reason="libyaml is not installed")
@pytest.mark.parametrize("path", PACKAGE_YAMLS, ids=lambda path: path.name)
def test_csafe_loader_reads_the_package_yamls_exactly_like_safe_loader(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert yaml.load(text, Loader=yaml.CSafeLoader) == yaml.safe_load(text)


@pytest.mark.parametrize("path", PACKAGE_YAMLS, ids=lambda path: path.name)
def test_load_yaml_reads_the_package_yamls_exactly_like_safe_loader(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert load_yaml(text) == yaml.safe_load(text)
