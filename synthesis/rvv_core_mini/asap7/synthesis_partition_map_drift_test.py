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
"""Detects hierarchy drift between OpenROAD synthesis partition targets and production RTL."""

from __future__ import annotations

import os
from pathlib import Path
import re
import unittest

try:
    from run_parallel_synth import (
        NON_ARITH_PARTITIONS,
        TARGET_KEYS,
        TARGET_MAP,
    )
except ImportError:
    from synthesis.rvv_core_mini.asap7.run_parallel_synth import (
        NON_ARITH_PARTITIONS,
        TARGET_KEYS,
        TARGET_MAP,
    )

_PUNCT_SPACES = str.maketrans({ch: f" {ch} " for ch in "()[]#:;,"})


def resolve_netlist_path() -> Path:
    """Returns RvvCoreMiniAxi.sv path from Bazel runfiles or local checkout."""
    if env_path := os.environ.get("RTL_NETLIST"):
        path = Path(env_path)
        if path.is_file():
            return path
        raise FileNotFoundError(f"RTL_NETLIST not found: {env_path}")
    here = Path(__file__).resolve().parent
    candidates = [
        Path("hdl/chisel/src/coralnpu/prod/RvvCoreMiniAxi.sv"),
        here.parents[2] /
        "bazel-bin/hdl/chisel/src/coralnpu/prod/RvvCoreMiniAxi.sv",
        here / "RvvCoreMiniAxi.sv",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("Could not locate RvvCoreMiniAxi.sv netlist.")


def _strip_comments(text: str) -> str:
    """Strips // line comments and /* ... */ block comments from a module body."""
    return re.sub(r"//[^\n]*|/\*.*?\*/", " ", text, flags=re.DOTALL)


def _split_modules(sv_text: str) -> dict[str, str]:
    """Indexes 'module <name> ... endmodule' bodies by module name."""
    modules: dict[str, str] = {}
    cur_name: str | None = None
    cur_lines: list[str] = []
    for line in sv_text.splitlines():
        s = line.lstrip()
        if cur_name is None:
            if s.startswith("module") and s[6:7] in (" ", "\t", "#", "("):
                words = s[6:].split("//",
                                    1)[0].translate(_PUNCT_SPACES).split()
                if words:
                    cur_name = words[1 if words[0] in ("automatic",
                                                       "static") else 0]
                    cur_lines = [s.split(cur_name, 1)[1]]
        elif s.startswith("endmodule") and (len(s) == 9 or s[9] in " \t:;/"):
            modules[cur_name] = "\n".join(cur_lines)
            cur_name = None
        else:
            cur_lines.append(line)
    return modules


def _skip_group(
    tokens: list[str], idx: int, open_tok: str, close_tok: str
) -> int:
    """Advances past a balanced (...) or [...] token group starting at idx."""
    depth = 1
    idx += 1
    while idx < len(tokens) and depth > 0:
        depth += (tokens[idx] == open_tok) - (tokens[idx] == close_tok)
        idx += 1
    return idx


def _parse_module(body: str,
                  known_modules: set[str]) -> tuple[dict[str, str], set[str]]:
    """Extracts (instance_to_module, generate_labels) from a single module body."""
    tokens = _strip_comments(body).translate(_PUNCT_SPACES).split()
    n, i = len(tokens), 0
    while i < n and tokens[i] != ";":
        i = _skip_group(tokens, i, "(", ")") if tokens[i] == "(" else i + 1
    i += 1

    instances: dict[str, str] = {}
    gen_labels: set[str] = set()
    while i < n:
        tok = tokens[i]
        if tok == "begin" and tokens[i + 1:i + 2] == [":"] and i + 2 < n:
            gen_labels.add(tokens[i + 2])
            i += 3
        elif tok == "(":
            i = _skip_group(tokens, i, "(", ")")
        elif tok in known_modules:
            j = i + 1
            if tokens[j:j + 2] == ["#", "("]:
                j = _skip_group(tokens, j + 1, "(", ")")
            if j < n:
                inst, k = tokens[j], j + 1
                if tokens[k:k + 1] == ["["]:
                    k = _skip_group(tokens, k, "[", "]")
                if tokens[k:k + 1] == ["("]:
                    instances[inst] = tok
                    i = _skip_group(tokens, k, "(", ")")
                    continue
            i += 1
        else:
            i += 1
    return instances, gen_labels


def validate_target_map_against_sv(sv_text: str,
                                   target_map: dict[str, str]) -> list[str]:
    """Validates every TARGET_MAP entry by walking module and generate scopes."""
    raw_modules = _split_modules(sv_text)
    if not raw_modules:
        return ["No module declarations found in netlist."]

    known_modules = set(raw_modules)
    parsed: dict[str, tuple[dict[str, str], set[str]]] = {}

    def get_module(name: str) -> tuple[dict[str, str], set[str]]:
        if name not in parsed:
            parsed[name] = _parse_module(raw_modules[name], known_modules)
        return parsed[name]

    errors: list[str] = []
    for key, spec in target_map.items():
        expected_leaf, sep, hier_path = spec.partition("$")
        segments = (hier_path if sep else expected_leaf).split(".")
        cur_mod = segments[0]

        if expected_leaf not in known_modules:
            errors.append(
                f"Partition '{key}': module '{expected_leaf}' not declared."
            )
        if cur_mod not in known_modules:
            errors.append(
                f"Partition '{key}': root module '{cur_mod}' not declared."
            )
            continue

        in_gen = False
        for seg in segments[1:]:
            instances, gen_labels = get_module(cur_mod)
            base = seg.split("[", 1)[0]
            if re.fullmatch(r"\w+\[\d+\]", seg) and base in gen_labels:
                in_gen = True
                continue
            if base in instances:
                cur_mod = instances[base]
                in_gen = False
            else:
                errors.append(
                    f"Partition '{key}': '{seg}' not found under '{cur_mod}'."
                )
                cur_mod = expected_leaf
                in_gen = False
                break

        if in_gen or cur_mod != expected_leaf:
            resolved = f"generate block in '{cur_mod}'" if in_gen else f"'{cur_mod}'"
            errors.append(
                f"Partition '{key}': '{hier_path}' resolved to {resolved}, expected '{expected_leaf}'."
            )
    return errors


class SynthesisPartitionMapDriftTest(unittest.TestCase):
    """Guards OpenROAD TARGET_MAP against Chisel-elaborated SystemVerilog drift."""

    sv_text: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.sv_text = resolve_netlist_path().read_text(
            encoding="utf-8", errors="replace"
        )

    def test_manifest_invariants(self) -> None:
        self.assertEqual(len(TARGET_KEYS), len(TARGET_MAP))
        self.assertEqual(set(TARGET_KEYS), set(TARGET_MAP))
        self.assertTrue(NON_ARITH_PARTITIONS.issubset(TARGET_KEYS))

    def test_strip_comments_url_in_block_comment(self) -> None:
        stripped = _strip_comments(
            "/* http://example.com */ module Foo; endmodule"
        )
        self.assertIn("module Foo; endmodule", stripped)

    def test_target_map_matches_emitted_rtl(self) -> None:
        errors = validate_target_map_against_sv(self.sv_text, TARGET_MAP)
        self.assertEqual(errors, [], "\n".join(errors))

    def test_detects_drift(self) -> None:
        alu_base = "RvvCoreMiniAxi.core.rvvCore.rvvCoreWrapper.core.backend.u_alu"
        for bad in (
                "LsuV3$RvvCoreMiniAxi.core.lsu",
                "SCore$RvvCoreMiniAxi.core.score.lsu",
                f"rvv_backend_alu${alu_base}.ALU_UNIT[1]",
                f"rvv_backend_alu_unit${alu_base}.BAD_GEN[1].u_alu_unit",
                f"rvv_backend_alu_unit${alu_base}.ALU_UNIT[bad].u_alu_unit",
        ):
            self.assertTrue(
                validate_target_map_against_sv(self.sv_text, {"bad": bad})
            )


if __name__ == "__main__":
    unittest.main()
