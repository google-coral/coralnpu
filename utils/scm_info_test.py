#!/usr/bin/env python3
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for utils/scm_info.py."""

from pathlib import Path
import tempfile
import unittest

from utils import scm_info


class ScmInfoTest(unittest.TestCase):

    def test_reads_stable_key_with_empty_build_embed_label(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            status = Path(td) / "stable-status.txt"
            status.write_text(
                "BUILD_EMBED_LABEL \n"
                "BUILD_HOST example.host\n"
                "BUILD_USER builder\n"
                "STABLE_CORALNPU_BUILD_GIT_VERSION "
                "284f2bd95008aa65f3def70797b09c96dae7093e\n",
                encoding="utf-8",
            )
            info = scm_info.VersionInformation(str(status))
            self.assertEqual(
                info.scm_revision("f" * 40),
                "284f2bd95008aa65f3def70797b09c96dae7093e",
            )

    def test_falls_back_to_default_when_key_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            status = Path(td) / "stable-status.txt"
            status.write_text(
                "BUILD_EMBED_LABEL \nBUILD_HOST host\nBUILD_USER user\n",
                encoding="utf-8",
            )
            info = scm_info.VersionInformation(str(status))
            self.assertEqual(info.scm_revision("f" * 40), "f" * 40)

    def test_falls_back_to_legacy_volatile_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            status = Path(td) / "volatile-status.txt"
            status.write_text(
                "CORALNPU_BUILD_GIT_VERSION "
                "0123456789abcdef0123456789abcdef01234567\n",
                encoding="utf-8",
            )
            info = scm_info.VersionInformation(str(status))
            self.assertEqual(
                info.scm_revision("f" * 40),
                "0123456789abcdef0123456789abcdef01234567",
            )


if __name__ == "__main__":
    unittest.main()
