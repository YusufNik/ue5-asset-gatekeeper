"""Comprehensive unit and CLI tests for ue5_asset_gatekeeper (runs under pytest and unittest)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ue5_asset_gatekeeper as gk


class TestUE5AssetGatekeeper(unittest.TestCase):
    def test_clean_mesh_passes(self) -> None:
        mesh = gk.parse_obj_text(gk.generate_demo_obj("clean"), "clean.obj")
        res = gk.audit_mesh(mesh, lod_budget=500)
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["metrics"]["non_manifold_edge_count"], 0)
        self.assertEqual(res["metrics"]["boundary_edge_count"], 0)
        self.assertEqual(res["metrics"]["degenerate_triangle_count"], 0)
        self.assertEqual(res["metrics"]["isolated_vertex_count"], 0)

    def test_non_manifold_edge_trap(self) -> None:
        # Three triangles sharing edge (1, 2)
        obj = "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 0 1 0",
            "v 0 -1 0",
            "v 0 0 1",
            "f 1 2 3",
            "f 1 2 4",
            "f 1 2 5",
        ])
        res = gk.audit_mesh(gk.parse_obj_text(obj, "fin.obj"))
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["metrics"]["non_manifold_edge_count"], 1)
        codes = {f["code"] for f in res["findings"]}
        self.assertIn("MESH-NON-MANIFOLD", codes)

    def test_open_boundary_and_degenerate_and_isolated(self) -> None:
        obj = "\n".join([
            "v 0 0 0",
            "v 2 0 0",
            "v 0 2 0",
            "v 1 0 0",   # collinear with v1, v2 -> degenerate triangle
            "v 9 9 9",   # isolated unreferenced vertex
            "f 1 2 3",
            "f 1 2 4",
        ])
        res = gk.audit_mesh(gk.parse_obj_text(obj, "mixed.obj"))
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["metrics"]["boundary_edge_count"], 3)
        self.assertEqual(res["metrics"]["degenerate_triangle_count"], 1)
        self.assertEqual(res["metrics"]["isolated_vertex_count"], 1)

    def test_lod_budget_overrun_fails(self) -> None:
        mesh = gk.parse_obj_text(gk.generate_demo_obj("clean"), "clean.obj")
        res = gk.audit_mesh(mesh, lod_budget=10)
        self.assertEqual(res["verdict"], "FAIL")
        codes = {f["code"] for f in res["findings"]}
        self.assertIn("MESH-LOD-OVERBUDGET", codes)
        self.assertGreater(res["metrics"]["lod_utilization_pct"], 100.0)

    def test_bim_hard_clash_diff_detection(self) -> None:
        rev_a = gk.parse_obj_text(gk.generate_demo_obj("rev_a"), "RevA.obj")
        rev_b = gk.parse_obj_text(gk.generate_demo_obj("defective"), "RevB.obj")
        res = gk.audit_mesh(rev_b, reference_mesh=rev_a, clearance_m=0.05)
        diff = res["bim_revision_diff"]
        self.assertIsNotNone(diff)
        self.assertGreaterEqual(diff["clash_count"], 1)
        clash_types = {c["type"] for c in diff["clashes"]}
        self.assertIn("HARD_CLASH", clash_types)
        self.assertTrue(any(d["group"] == "MEP_Duct_West" for d in diff["group_displacements"]))

    def test_bim_clearance_breach_without_overlap(self) -> None:
        # Box A ends at x=1.0; Box B starts at x=1.03 (0.03m gap < 0.10m required clearance)
        b1, off = gk._box_obj("Column_A", 0.0, 0.0, 0.0, 1.0, 1.0, 2.0, 0)
        b2, _ = gk._box_obj("Pipe_B", 1.03, 0.2, 0.5, 1.5, 0.8, 1.2, off)
        mesh_cur = gk.parse_obj_text(f"{b1}\n{b2}", "cur.obj")
        mesh_ref = gk.parse_obj_text(b1, "ref.obj")
        res = gk.audit_mesh(mesh_cur, reference_mesh=mesh_ref, clearance_m=0.10)
        clashes = res["bim_revision_diff"]["clashes"]
        self.assertEqual(len(clashes), 1)
        self.assertEqual(clashes[0]["type"], "CLEARANCE_BREACH")
        self.assertAlmostEqual(clashes[0]["clearance_distance_m"], 0.03, places=4)

    def test_rig_clean_manifest_passes(self) -> None:
        res = gk.audit_rig(gk.generate_demo_rig_manifest(clean=True))
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["metrics"]["zero_weight_count"], 0)
        self.assertEqual(res["metrics"]["unnormalized_count"], 0)
        self.assertEqual(res["metrics"]["missing_core_blendshapes"], [])

    def test_rig_defective_manifest_catches_all_faults(self) -> None:
        res = gk.audit_rig(gk.generate_demo_rig_manifest(clean=False))
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["metrics"]["zero_weight_count"], 1)
        self.assertEqual(res["metrics"]["unnormalized_count"], 1)
        self.assertEqual(res["metrics"]["excess_influence_count"], 1)
        self.assertEqual(len(res["metrics"]["missing_core_blendshapes"]), 2)
        self.assertEqual(res["metrics"]["out_of_range_frame_count"], 2)
        self.assertIn("4", res["metrics"]["duplicate_frame_collisions"])

    def test_rig_ini_expression_frame_map_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "Character_ExpressionFrameMap.ini"
            lines = [
                "[Meta]",
                "asset_name = SGX_TestFace",
                "max_frame = 30",
                "[SkinWeights]",
                "v0 = head:0.75, neck_01:0.25",
                "v1 = head:0.50, neck_01:0.20",  # Unnormalized = 0.70
                "[ExpressionFrameMap]",
            ]
            for idx, name in enumerate(gk.CORE_ARKIT_SGX_BLENDSHAPES, start=1):
                lines.append(f"{name} = {idx}")
            ini_path.write_text("\n".join(lines), encoding="utf-8")

            manifest = gk.load_rig_manifest(ini_path)
            res = gk.audit_rig(manifest)
            self.assertEqual(res["asset"], "SGX_TestFace")
            self.assertEqual(res["metrics"]["missing_core_blendshapes"], [])
            self.assertEqual(res["metrics"]["unnormalized_count"], 1)
            self.assertEqual(res["verdict"], "FAIL")

    def test_spatial_hash_exact_parity_and_speedup(self) -> None:
        res = gk.bench_density(rts_count=600, fps_count=16, ticks=2, radius=12.0, seed=101)
        m = res["metrics"]
        self.assertTrue(m["exact_pair_parity"])
        self.assertGreater(m["speedup_x"], 2.0)
        self.assertGreater(m["pair_checks_avoided_pct"], 85.0)
        self.assertEqual(m["total_entities"], 616)

    def test_deterministic_audit_sha256(self) -> None:
        m1 = gk.audit_mesh(gk.parse_obj_text(gk.generate_demo_obj("defective"), "x.obj"))
        m2 = gk.audit_mesh(gk.parse_obj_text(gk.generate_demo_obj("defective"), "x.obj"))
        self.assertEqual(m1["audit_sha256"], m2["audit_sha256"])
        self.assertEqual(len(m1["audit_sha256"]), 64)

    def test_cli_all_demos_writes_json_and_html(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            j_out = Path(td) / "out.json"
            h_out = Path(td) / "out.html"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "ue5_asset_gatekeeper.py"),
                    "--all-demos",
                    "--json-out",
                    str(j_out),
                    "--html-out",
                    str(h_out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(j_out.read_text(encoding="utf-8"))
            self.assertEqual(len(data["reports"]), 3)
            html_text = h_out.read_text(encoding="utf-8")
            self.assertIn("UE5 Asset Gatekeeper QA Report", html_text)
            self.assertIn("BIM Revision Clash Diff", html_text)

    def test_cli_subcommands_obj_file_and_self_test(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            obj_path = Path(td) / "sample.obj"
            obj_path.write_text(gk.generate_demo_obj("clean"), encoding="utf-8")
            p1 = subprocess.run(
                [sys.executable, str(ROOT / "ue5_asset_gatekeeper.py"), "audit-mesh", "--obj", str(obj_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertEqual(json.loads(p1.stdout)["verdict"], "PASS")

            p2 = subprocess.run(
                [sys.executable, str(ROOT / "ue5_asset_gatekeeper.py"), "--self-test"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertIn("SELF-TEST PASS", p2.stdout)


if __name__ == "__main__":
    unittest.main()
