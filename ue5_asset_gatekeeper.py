#!/usr/bin/env python3
"""UE5 Asset Gatekeeper — Deterministic 3D Mesh, Rig/Blendshape & Spatial Density QA CLI.

Zero external dependencies (pure Python 3.12+ stdlib). Designed for CI/CD asset gates across:
  - UE5 co-dev & photogrammetry mesh QA (manifoldness, holes, degenerates, LOD budgets)
  - BIM / structural revision spatial AABB & clearance clash diffs
  - UE5 / AccuRig skin-weight & ARKit/SGX ExpressionFrameMap validation
  - Asymmetric RTS + FPS entity-density spatial-hash tick-budget benchmarking
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import html
import json
import math
import random
import sys
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0.0"

CORE_ARKIT_SGX_BLENDSHAPES: tuple[str, ...] = (
    "jawOpen",
    "mouthSmileLeft",
    "mouthSmileRight",
    "mouthFunnel",
    "mouthPucker",
    "eyeBlinkLeft",
    "eyeBlinkRight",
    "browInnerUp",
    "browDownLeft",
    "browDownRight",
    "cheekPuff",
    "noseSneerLeft",
)

Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str  # PASS | INFO | WARN | FAIL
    message: str
    metric: Any = None


@dataclass
class MeshData:
    name: str
    vertices: list[Vec3]
    triangles: list[tuple[int, int, int]]
    group_triangles: dict[str, list[tuple[int, int, int]]] = field(default_factory=dict)


def sha256_canonical(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _tri_area(v0: Vec3, v1: Vec3, v2: Vec3) -> float:
    ax, ay, az = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
    bx, by, bz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
    cx = ay * bz - az * by
    cy = az * bx - ax * bz
    cz = ax * by - ay * bx
    return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)


def _compute_aabb(points: list[Vec3]) -> dict[str, Any]:
    if not points:
        return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "centroid": [0.0, 0.0, 0.0], "volume": 0.0}
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    mn = [round(min(xs), 6), round(min(ys), 6), round(min(zs), 6)]
    mx = [round(max(xs), 6), round(max(ys), 6), round(max(zs), 6)]
    centroid = [round((mn[i] + mx[i]) * 0.5, 6) for i in range(3)]
    vol = round(max(0.0, mx[0] - mn[0]) * max(0.0, mx[1] - mn[1]) * max(0.0, mx[2] - mn[2]), 6)
    return {"min": mn, "max": mx, "centroid": centroid, "volume": vol}


def parse_obj_text(text: str, name: str = "mesh") -> MeshData:
    vertices: list[Vec3] = []
    triangles: list[tuple[int, int, int]] = []
    group_triangles: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
    current_group = "default"

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        tag = parts[0]
        if tag == "v" and len(parts) >= 4:
            vertices.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif tag in ("o", "g") and len(parts) >= 2:
            current_group = " ".join(parts[1:])
        elif tag == "f" and len(parts) >= 4:
            idxs: list[int] = []
            for tok in parts[1:]:
                v_str = tok.split("/")[0]
                idx = int(v_str)
                idxs.append(len(vertices) + idx if idx < 0 else idx - 1)
            for k in range(1, len(idxs) - 1):
                tri = (idxs[0], idxs[k], idxs[k + 1])
                triangles.append(tri)
                group_triangles[current_group].append(tri)

    return MeshData(name=name, vertices=vertices, triangles=triangles, group_triangles=dict(group_triangles))


def parse_obj_file(path: Path) -> MeshData:
    return parse_obj_text(path.read_text(encoding="utf-8"), name=path.name)


def _box_obj(group: str, x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, v_off: int) -> tuple[str, int]:
    verts = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = [
        (1, 3, 2), (1, 4, 3), (5, 6, 7), (5, 7, 8),
        (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6),
        (3, 4, 8), (3, 8, 7), (4, 1, 5), (4, 5, 8),
    ]
    lines = [f"o {group}"]
    for vx, vy, vz in verts:
        lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
    for a, b, c in faces:
        lines.append(f"f {a + v_off} {b + v_off} {c + v_off}")
    return "\n".join(lines), v_off + 8


def generate_demo_obj(variant: str = "defective") -> str:
    """Generate deterministic Wavefront OBJ fixtures for QA & BIM clash demos."""
    if variant == "clean":
        b1, off = _box_obj("Struct_Column_A1", 0.0, 0.0, 0.0, 1.0, 1.0, 3.0, 0)
        b2, _ = _box_obj("MEP_Duct_West", 1.25, 0.2, 1.8, 2.25, 0.8, 2.4, off)
        return f"# Clean manifold BIM fixture\n{b1}\n{b2}\n"

    if variant == "rev_a":
        b1, off = _box_obj("Struct_Column_A1", 0.0, 0.0, 0.0, 1.0, 1.0, 3.0, 0)
        b2, _ = _box_obj("MEP_Duct_West", 1.25, 0.2, 1.8, 2.25, 0.8, 2.4, off)
        return f"# Structural Baseline Rev-A\n{b1}\n{b2}\n"

    # Default "defective" Rev-B fixture: non-manifold fin, open hole, degenerate tri, isolated verts, and BIM clash
    b1, off = _box_obj("Struct_Column_A1", 0.0, 0.0, 0.0, 1.0, 1.0, 3.0, 0)
    # Remove one face on the second box (open hole) & shift it to clash into Struct_Column_A1
    b2_raw, off2 = _box_obj("MEP_Duct_West", 0.72, 0.2, 1.8, 2.0, 0.8, 2.4, off)
    b2_lines = b2_raw.splitlines()
    b2_lines.pop()  # Create boundary open-hole edges (3 edges with count=1)
    # Add non-manifold fin triangle sharing edge (1, 2) already used by 2 faces of Struct_Column_A1
    extras = [
        "o Defect_Artifacts",
        f"v 0.5000 -0.5000 0.0000",  # off2 + 1
        f"f 1 2 {off2 + 1}",         # Edge (1,2) now shared by 3 triangles -> non-manifold
        f"v 3.0000 0.0000 0.0000",   # off2 + 2
        f"v 4.0000 0.0000 0.0000",   # off2 + 3
        f"v 5.0000 0.0000 0.0000",   # off2 + 4 (collinear -> zero-area degenerate)
        f"f {off2 + 2} {off2 + 3} {off2 + 4}",
        "v 9.9000 9.9000 9.9000",    # Isolated unreferenced vertex #1
        "v -9.9000 -9.9000 -9.9000", # Isolated unreferenced vertex #2
    ]
    return "\n".join(["# Defective Rev-B Mesh Fixture", b1, "\n".join(b2_lines), "\n".join(extras)]) + "\n"


def _compare_revisions(current: MeshData, reference: MeshData, clearance_m: float) -> dict[str, Any]:
    def group_aabbs(mesh: MeshData) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for gname, tris in mesh.group_triangles.items():
            pts = [mesh.vertices[i] for tri in tris for i in tri if 0 <= i < len(mesh.vertices)]
            out[gname] = _compute_aabb(pts)
        return out

    cur_global = _compute_aabb(current.vertices)
    ref_global = _compute_aabb(reference.vertices)
    cur_groups = group_aabbs(current)
    ref_groups = group_aabbs(reference)

    clashes: list[dict[str, Any]] = []
    displacements: list[dict[str, Any]] = []

    for g_cur, a in cur_groups.items():
        if g_cur in ref_groups:
            r = ref_groups[g_cur]
            dx = a["centroid"][0] - r["centroid"][0]
            dy = a["centroid"][1] - r["centroid"][1]
            dz = a["centroid"][2] - r["centroid"][2]
            shift = round(math.sqrt(dx * dx + dy * dy + dz * dz), 6)
            if shift > 1e-6:
                displacements.append({"group": g_cur, "centroid_shift_m": shift, "delta_xyz": [round(dx, 4), round(dy, 4), round(dz, 4)]})
        for g_ref, b in ref_groups.items():
            if g_cur == g_ref:
                continue
            ov = [max(0.0, min(a["max"][i], b["max"][i]) - max(a["min"][i], b["min"][i])) for i in range(3)]
            gaps = [max(0.0, max(a["min"][i] - b["max"][i], b["min"][i] - a["max"][i])) for i in range(3)]
            if all(o > 1e-9 for o in ov):
                clashes.append({
                    "type": "HARD_CLASH",
                    "current_group": g_cur,
                    "reference_group": g_ref,
                    "overlap_volume_m3": round(ov[0] * ov[1] * ov[2], 6),
                    "min_penetration_m": round(min(ov), 6),
                })
            else:
                dist = math.sqrt(sum(g * g for g in gaps))
                if dist < clearance_m:
                    clashes.append({
                        "type": "CLEARANCE_BREACH",
                        "current_group": g_cur,
                        "reference_group": g_ref,
                        "clearance_distance_m": round(dist, 6),
                        "required_clearance_m": clearance_m,
                    })

    ref_vol = ref_global["volume"]
    vol_delta_pct = round(((cur_global["volume"] - ref_vol) / ref_vol) * 100.0, 2) if ref_vol > 0 else 0.0
    return {
        "reference_name": reference.name,
        "clearance_threshold_m": clearance_m,
        "global_volume_delta_pct": vol_delta_pct,
        "group_displacements": displacements,
        "clashes": clashes,
        "clash_count": len(clashes),
    }


def audit_mesh(
    mesh: MeshData,
    lod_budget: int = 65000,
    reference_mesh: MeshData | None = None,
    clearance_m: float = 0.05,
) -> dict[str, Any]:
    edge_counts: dict[tuple[int, int], int] = defaultdict(int)
    referenced_verts: set[int] = set()
    degenerate_tris: list[int] = []
    out_of_bounds_tris: list[int] = []
    n_verts = len(mesh.vertices)

    for idx, (a, b, c) in enumerate(mesh.triangles):
        if min(a, b, c) < 0 or max(a, b, c) >= n_verts:
            out_of_bounds_tris.append(idx)
            continue
        referenced_verts.update((a, b, c))
        if len({a, b, c}) < 3 or _tri_area(mesh.vertices[a], mesh.vertices[b], mesh.vertices[c]) < 1e-10:
            degenerate_tris.append(idx)
            continue
        for u, v in ((a, b), (b, c), (c, a)):
            edge_counts[(u, v) if u < v else (v, u)] += 1

    non_manifold = [list(e) for e, cnt in edge_counts.items() if cnt > 2]
    boundary = [list(e) for e, cnt in edge_counts.items() if cnt == 1]
    isolated = [i for i in range(n_verts) if i not in referenced_verts]
    tri_count = len(mesh.triangles)
    lod_ok = tri_count <= lod_budget

    findings: list[Finding] = []
    if non_manifold:
        findings.append(Finding("MESH-NON-MANIFOLD", "FAIL", f"{len(non_manifold)} non-manifold edge(s) shared by >2 faces", len(non_manifold)))
    if boundary:
        findings.append(Finding("MESH-OPEN-HOLES", "WARN", f"{len(boundary)} open boundary edge(s) detected", len(boundary)))
    if degenerate_tris:
        findings.append(Finding("MESH-DEGENERATE-TRI", "FAIL", f"{len(degenerate_tris)} degenerate/zero-area triangle(s)", len(degenerate_tris)))
    if out_of_bounds_tris:
        findings.append(Finding("MESH-OOB-INDEX", "FAIL", f"{len(out_of_bounds_tris)} triangle(s) reference invalid vertex indices", len(out_of_bounds_tris)))
    if isolated:
        findings.append(Finding("MESH-ISOLATED-VERTS", "WARN", f"{len(isolated)} unreferenced isolated vertex(es)", len(isolated)))
    if not lod_ok:
        findings.append(Finding("MESH-LOD-OVERBUDGET", "FAIL", f"Triangle count {tri_count} exceeds LOD budget {lod_budget}", tri_count))

    bim_diff: dict[str, Any] | None = None
    if reference_mesh is not None:
        bim_diff = _compare_revisions(mesh, reference_mesh, clearance_m)
        if bim_diff["clash_count"] > 0:
            findings.append(Finding(
                "BIM-CLASH-DETECTED",
                "FAIL",
                f"{bim_diff['clash_count']} spatial clash/clearance violation(s) vs {reference_mesh.name}",
                bim_diff["clash_count"],
            ))

    if not findings:
        findings.append(Finding("MESH-CLEAN", "PASS", "Manifold watertight mesh within LOD budget", tri_count))

    verdict = "FAIL" if any(f.severity == "FAIL" for f in findings) else ("WARN" if any(f.severity == "WARN" for f in findings) else "PASS")
    result: dict[str, Any] = {
        "check": "audit-mesh",
        "asset": mesh.name,
        "verdict": verdict,
        "metrics": {
            "vertex_count": n_verts,
            "triangle_count": tri_count,
            "group_count": len(mesh.group_triangles),
            "non_manifold_edge_count": len(non_manifold),
            "boundary_edge_count": len(boundary),
            "degenerate_triangle_count": len(degenerate_tris),
            "isolated_vertex_count": len(isolated),
            "lod_budget": lod_budget,
            "lod_utilization_pct": round((tri_count / lod_budget) * 100.0, 2) if lod_budget > 0 else 0.0,
            "aabb": _compute_aabb(mesh.vertices),
        },
        "bim_revision_diff": bim_diff,
        "findings": [asdict(f) for f in findings],
    }
    result["audit_sha256"] = sha256_canonical(result)
    return result


def generate_demo_rig_manifest(clean: bool = False) -> dict[str, Any]:
    if clean:
        return {
            "asset_name": "Hero_CyberScout_AccuRig_Clean",
            "max_influences_per_vertex": 8,
            "max_frame": 60,
            "vertices": [
                {"id": 0, "weights": {"pelvis": 0.65, "spine_01": 0.35}},
                {"id": 1, "weights": {"spine_02": 0.50, "clavicle_l": 0.30, "upperarm_l": 0.20}},
                {"id": 2, "weights": {"head": 0.85, "neck_01": 0.15}},
            ],
            "expression_frame_map": {name: i + 1 for i, name in enumerate(CORE_ARKIT_SGX_BLENDSHAPES)},
        }
    return {
        "asset_name": "Hero_CyberScout_AccuRig_v04",
        "max_influences_per_vertex": 4,
        "max_frame": 52,
        "vertices": [
            {"id": 0, "weights": {"pelvis": 0.60, "spine_01": 0.40}},
            {"id": 1, "weights": {}},  # Zero-weight vertex
            {"id": 2, "weights": {"spine_01": 0.72, "spine_02": 0.12}},  # Unnormalized sum = 0.84
            {"id": 3, "weights": {"hand_r": 0.3, "index_01_r": 0.2, "middle_01_r": 0.2, "ring_01_r": 0.2, "pinky_01_r": 0.1}},  # 5 > 4
        ],
        "expression_frame_map": {
            "jawOpen": 1,
            "mouthSmileLeft": 2,
            "mouthSmileRight": 3,
            "mouthFunnel": 4,
            "mouthPucker": 4,     # Duplicate frame collision
            "eyeBlinkLeft": 6,
            "eyeBlinkRight": 7,
            "browInnerUp": 8,
            "browDownLeft": 74,   # Out-of-range (> 52)
            "browDownRight": -1,  # Out-of-range (< 0)
            # Deliberately missing: cheekPuff, noseSneerLeft
        },
    }


def load_rig_manifest(path: Path) -> dict[str, Any]:
    if path.suffix.lower() == ".ini":
        cp = configparser.ConfigParser()
        cp.optionxform = str  # preserve exact ARKit camelCase target names
        cp.read(path, encoding="utf-8")
        meta = cp["Meta"] if "Meta" in cp else {}
        expr_map: dict[str, int] = {}
        if "ExpressionFrameMap" in cp:
            for k, v in cp["ExpressionFrameMap"].items():
                expr_map[k.strip()] = int(v.strip())
        vertices: list[dict[str, Any]] = []
        if "SkinWeights" in cp:
            for vid_str, spec in cp["SkinWeights"].items():
                weights: dict[str, float] = {}
                for part in [p.strip() for p in spec.split(",") if p.strip()]:
                    bone, w = part.split(":", 1)
                    weights[bone.strip()] = float(w.strip())
                vertices.append({"id": vid_str, "weights": weights})
        return {
            "asset_name": meta.get("asset_name", path.stem),
            "max_influences_per_vertex": int(meta.get("max_influences_per_vertex", "8")),
            "max_frame": int(meta.get("max_frame", "60")),
            "vertices": vertices,
            "expression_frame_map": expr_map,
        }
    return json.loads(path.read_text(encoding="utf-8"))


def audit_rig(manifest: dict[str, Any], weight_tol: float = 1e-3) -> dict[str, Any]:
    vertices = manifest.get("vertices", [])
    expr_map: dict[str, int] = manifest.get("expression_frame_map", {})
    max_inf = int(manifest.get("max_influences_per_vertex", 8))
    max_frame = int(manifest.get("max_frame", 60))

    zero_weight: list[Any] = []
    unnormalized: list[dict[str, Any]] = []
    negative_weights: list[Any] = []
    excess_inf: list[Any] = []

    for v in vertices:
        vid = v.get("id")
        weights: dict[str, float] = v.get("weights", {})
        if any(w < 0.0 for w in weights.values()):
            negative_weights.append(vid)
        total = sum(weights.values())
        if not weights or total <= 1e-9:
            zero_weight.append(vid)
        elif abs(total - 1.0) > weight_tol:
            unnormalized.append({"id": vid, "weight_sum": round(total, 6)})
        if len(weights) > max_inf:
            excess_inf.append({"id": vid, "influences": len(weights), "limit": max_inf})

    missing_targets = [t for t in CORE_ARKIT_SGX_BLENDSHAPES if t not in expr_map]
    out_of_range = [{"target": k, "frame": f} for k, f in expr_map.items() if not isinstance(f, int) or f < 0 or f > max_frame]
    by_frame: dict[int, list[str]] = defaultdict(list)
    for k, f in expr_map.items():
        if isinstance(f, int):
            by_frame[f].append(k)
    duplicate_frames = {str(f): names for f, names in by_frame.items() if len(names) > 1}

    findings: list[Finding] = []
    if zero_weight:
        findings.append(Finding("RIG-ZERO-WEIGHT", "FAIL", f"{len(zero_weight)} unskinned zero-weight vertex(es)", zero_weight))
    if unnormalized:
        findings.append(Finding("RIG-UNNORMALIZED-WEIGHT", "FAIL", f"{len(unnormalized)} vertex(es) with weight sum != 1.0", unnormalized))
    if negative_weights:
        findings.append(Finding("RIG-NEGATIVE-WEIGHT", "FAIL", f"{len(negative_weights)} vertex(es) with negative skin weights", negative_weights))
    if excess_inf:
        findings.append(Finding("RIG-EXCESS-INFLUENCES", "WARN", f"{len(excess_inf)} vertex(es) exceed {max_inf} bone influences", excess_inf))
    if missing_targets:
        findings.append(Finding("FACE-MISSING-BLENDSHAPES", "FAIL", f"Missing {len(missing_targets)} core ARKit/SGX blendshape(s): {', '.join(missing_targets)}", missing_targets))
    if out_of_range:
        findings.append(Finding("FACE-FRAME-OOB", "FAIL", f"{len(out_of_range)} blendshape frame mapping(s) outside [0, {max_frame}]", out_of_range))
    if duplicate_frames:
        findings.append(Finding("FACE-FRAME-COLLISION", "WARN", f"{len(duplicate_frames)} frame index collision(s) in ExpressionFrameMap", duplicate_frames))
    if not findings:
        findings.append(Finding("RIG-CLEAN", "PASS", "All skin weights normalized and core ARKit/SGX targets mapped cleanly", len(expr_map)))

    verdict = "FAIL" if any(f.severity == "FAIL" for f in findings) else ("WARN" if any(f.severity == "WARN" for f in findings) else "PASS")
    result: dict[str, Any] = {
        "check": "audit-rig",
        "asset": manifest.get("asset_name", "unnamed_rig"),
        "verdict": verdict,
        "metrics": {
            "vertex_sample_count": len(vertices),
            "zero_weight_count": len(zero_weight),
            "unnormalized_count": len(unnormalized),
            "excess_influence_count": len(excess_inf),
            "blendshape_target_count": len(expr_map),
            "missing_core_blendshapes": missing_targets,
            "out_of_range_frame_count": len(out_of_range),
            "duplicate_frame_collisions": duplicate_frames,
        },
        "findings": [asdict(f) for f in findings],
    }
    result["audit_sha256"] = sha256_canonical(result)
    return result


def bench_density(
    rts_count: int = 1000,
    fps_count: int = 16,
    world_size: float = 400.0,
    radius: float = 12.0,
    ticks: int = 3,
    budget_ms: float = 16.67,
    seed: int = 42,
) -> dict[str, Any]:
    rng = random.Random(seed)
    total = rts_count + fps_count
    cell_size = max(radius, 1.0)
    r2 = radius * radius

    pos_x = [rng.uniform(0.0, world_size) for _ in range(total)]
    pos_y = [rng.uniform(0.0, world_size) for _ in range(total)]
    vel_x = [rng.uniform(-4.0, 4.0) for _ in range(total)]
    vel_y = [rng.uniform(-4.0, 4.0) for _ in range(total)]

    naive_times: list[float] = []
    grid_times: list[float] = []
    naive_checks = 0
    grid_checks = 0
    pair_count = 0
    exact_parity = True

    for _ in range(ticks):
        for i in range(total):
            pos_x[i] = (pos_x[i] + vel_x[i]) % world_size
            pos_y[i] = (pos_y[i] + vel_y[i]) % world_size

        # Naive O(N^2)
        t0 = time.perf_counter()
        naive_pairs: set[tuple[int, int]] = set()
        for i in range(total):
            xi, yi = pos_x[i], pos_y[i]
            for j in range(i + 1, total):
                naive_checks += 1
                dx = xi - pos_x[j]
                dy = yi - pos_y[j]
                if dx * dx + dy * dy <= r2:
                    naive_pairs.add((i, j))
        naive_times.append((time.perf_counter() - t0) * 1000.0)

        # Spatial Hash O(N)
        t1 = time.perf_counter()
        grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        inv_cell = 1.0 / cell_size
        for i in range(total):
            grid[(int(pos_x[i] * inv_cell), int(pos_y[i] * inv_cell))].append(i)
        grid_pairs: set[tuple[int, int]] = set()
        for (cx, cy), bucket in grid.items():
            for dx_c in (-1, 0, 1):
                for dy_c in (-1, 0, 1):
                    nb = grid.get((cx + dx_c, cy + dy_c))
                    if not nb:
                        continue
                    for i in bucket:
                        xi, yi = pos_x[i], pos_y[i]
                        for j in nb:
                            if j <= i:
                                continue
                            grid_checks += 1
                            dx = xi - pos_x[j]
                            dy = yi - pos_y[j]
                            if dx * dx + dy * dy <= r2:
                                grid_pairs.add((i, j))
        grid_times.append((time.perf_counter() - t1) * 1000.0)

        if naive_pairs != grid_pairs:
            exact_parity = False
        pair_count = len(grid_pairs)

    avg_naive = sum(naive_times) / len(naive_times)
    avg_grid = sum(grid_times) / len(grid_times)
    speedup = avg_naive / avg_grid if avg_grid > 0 else 0.0
    avoided_pct = (1.0 - (grid_checks / naive_checks)) * 100.0 if naive_checks > 0 else 0.0
    within_60hz = avg_grid <= budget_ms

    findings: list[Finding] = []
    if not exact_parity:
        findings.append(Finding("DENSITY-PARITY-MISMATCH", "FAIL", "Spatial hash neighbor set diverged from O(N^2) ground truth"))
    if not within_60hz:
        findings.append(Finding("DENSITY-BUDGET-EXCEEDED", "FAIL", f"Spatial-hash tick {avg_grid:.2f} ms exceeds {budget_ms:.2f} ms budget", round(avg_grid, 3)))
    if not findings:
        findings.append(Finding(
            "DENSITY-BUDGET-PASS",
            "PASS",
            f"Spatial hash achieved {speedup:.2f}x speedup ({avg_grid:.2f} ms vs {avg_naive:.2f} ms) with 100% pair parity",
            round(speedup, 2),
        ))

    verdict = "FAIL" if any(f.severity == "FAIL" for f in findings) else "PASS"
    result: dict[str, Any] = {
        "check": "bench-density",
        "asset": f"UE5_Asymmetric_{rts_count}RTS_{fps_count}FPS",
        "verdict": verdict,
        "metrics": {
            "rts_entities": rts_count,
            "fps_pawns": fps_count,
            "total_entities": total,
            "ticks": ticks,
            "query_radius_m": radius,
            "cell_size_m": cell_size,
            "last_tick_neighbor_pairs": pair_count,
            "exact_pair_parity": exact_parity,
            "avg_naive_ms": round(avg_naive, 3),
            "avg_spatial_hash_ms": round(avg_grid, 3),
            "speedup_x": round(speedup, 2),
            "pair_checks_avoided_pct": round(avoided_pct, 2),
            "tick_budget_ms": budget_ms,
            "within_tick_budget": within_60hz,
        },
        "findings": [asdict(f) for f in findings],
    }
    result["audit_sha256"] = sha256_canonical(result)
    return result


def render_html_report(reports: list[dict[str, Any]], title: str = "UE5 Asset Gatekeeper QA Report") -> str:
    badge_css = {"PASS": "#16a34a", "WARN": "#d97706", "FAIL": "#dc2626", "INFO": "#2563eb"}
    sections: list[str] = []
    for rep in reports:
        v = rep["verdict"]
        color = badge_css.get(v, "#475569")
        metric_rows = "".join(
            f"<tr><td><code>{html.escape(str(k))}</code></td><td>{html.escape(json.dumps(val) if isinstance(val, (dict, list)) else str(val))}</td></tr>"
            for k, val in rep["metrics"].items()
        )
        finding_rows = "".join(
            f"<tr><td><span class='badge' style='background:{badge_css.get(f['severity'], '#475569')}'>{html.escape(f['severity'])}</span></td>"
            f"<td><code>{html.escape(f['code'])}</code></td><td>{html.escape(f['message'])}</td></tr>"
            for f in rep["findings"]
        )
        diff_block = ""
        if rep.get("bim_revision_diff"):
            diff_json = html.escape(json.dumps(rep["bim_revision_diff"], indent=2))
            diff_block = f"<h3>BIM Revision Clash Diff</h3><pre>{diff_json}</pre>"
        sections.append(
            f"<section class='card'>"
            f"<div class='card-head'><h2>{html.escape(rep['check'])} &mdash; {html.escape(rep['asset'])}</h2>"
            f"<span class='badge lg' style='background:{color}'>{html.escape(v)}</span></div>"
            f"<p class='hash'>SHA-256 Audit Digest: <code>{html.escape(rep['audit_sha256'])}</code></p>"
            f"<h3>Findings</h3><table><thead><tr><th>Severity</th><th>Code</th><th>Detail</th></tr></thead><tbody>{finding_rows}</tbody></table>"
            f"<h3>Telemetry Metrics</h3><table><thead><tr><th>Metric</th><th>Value</th></tr></thead><tbody>{metric_rows}</tbody></table>"
            f"{diff_block}</section>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 24px; }}
  .wrap {{ max-width: 1080px; margin: 0 auto; }}
  header {{ border-bottom: 1px solid #334155; padding-bottom: 16px; margin-bottom: 24px; }}
  h1 {{ margin: 0 0 6px; font-size: 1.65rem; color: #f8fafc; }}
  .sub {{ color: #94a3b8; font-size: 0.92rem; margin: 0; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 20px; margin-bottom: 20px; }}
  .card-head {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; }}
  h2 {{ margin: 0; font-size: 1.2rem; color: #f1f5f9; }}
  h3 {{ margin: 16px 0 8px; font-size: 0.95rem; color: #cbd5e1; text-transform: uppercase; letter-spacing: 0.04em; }}
  .hash {{ color: #94a3b8; font-size: 0.8rem; margin: 8px 0 0; word-break: break-all; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; color: #fff; font-weight: 700; font-size: 0.75rem; }}
  .badge.lg {{ padding: 4px 12px; font-size: 0.85rem; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; margin-top: 6px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #334155; vertical-align: top; }}
  th {{ color: #94a3b8; font-weight: 600; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; color: #38bdf8; }}
  pre {{ background: #0f172a; padding: 12px; border-radius: 8px; overflow-x: auto; font-size: 0.8rem; color: #cbd5e1; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>{html.escape(title)}</h1>
    <p class="sub">Schema v{SCHEMA_VERSION} &bull; Deterministic Pure-Stdlib Asset Gate &bull; Checks Executed: {len(reports)}</p>
  </header>
  {"".join(sections)}
</div>
</body>
</html>
"""


def run_self_test() -> int:
    clean_res = audit_mesh(parse_obj_text(generate_demo_obj("clean"), "clean.obj"))
    assert clean_res["verdict"] == "PASS", clean_res
    assert clean_res["metrics"]["non_manifold_edge_count"] == 0

    defect_res = audit_mesh(
        parse_obj_text(generate_demo_obj("defective"), "rev_b.obj"),
        reference_mesh=parse_obj_text(generate_demo_obj("rev_a"), "rev_a.obj"),
    )
    assert defect_res["verdict"] == "FAIL", defect_res
    assert defect_res["metrics"]["non_manifold_edge_count"] >= 1
    assert defect_res["metrics"]["boundary_edge_count"] >= 1
    assert defect_res["metrics"]["degenerate_triangle_count"] >= 1
    assert defect_res["metrics"]["isolated_vertex_count"] == 2
    assert defect_res["bim_revision_diff"]["clash_count"] >= 1

    rig_fail = audit_rig(generate_demo_rig_manifest(clean=False))
    assert rig_fail["verdict"] == "FAIL"
    assert rig_fail["metrics"]["zero_weight_count"] == 1
    assert rig_fail["metrics"]["unnormalized_count"] == 1
    assert len(rig_fail["metrics"]["missing_core_blendshapes"]) == 2
    assert rig_fail["metrics"]["out_of_range_frame_count"] == 2

    rig_pass = audit_rig(generate_demo_rig_manifest(clean=True))
    assert rig_pass["verdict"] == "PASS"

    bench = bench_density(rts_count=400, fps_count=16, ticks=2, seed=7)
    assert bench["metrics"]["exact_pair_parity"] is True
    assert bench["metrics"]["speedup_x"] > 1.0

    html_doc = render_html_report([clean_res, defect_res, rig_fail, bench])
    assert "UE5 Asset Gatekeeper QA Report" in html_doc
    print("SELF-TEST PASS: 5/5 internal gatekeeper assertions verified.")
    return 0


def _emit_outputs(reports: list[dict[str, Any]], json_out: str | None, html_out: str | None) -> None:
    payload: Any = reports[0] if len(reports) == 1 else {"schema_version": SCHEMA_VERSION, "reports": reports}
    if json_out:
        Path(json_out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if html_out:
        Path(html_out).write_text(render_html_report(reports), encoding="utf-8")
    print(json.dumps(payload, indent=2))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ue5_asset_gatekeeper", description="Deterministic UE5 Mesh, Rig & Spatial Density QA CLI")
    p.add_argument("--self-test", action="store_true", help="Run built-in verification assertions and exit")
    p.add_argument("--all-demos", action="store_true", help="Run all 3 demo pipelines (mesh+BIM diff, rig, density) together")
    p.add_argument("--json-out", help="Write structured JSON report to path")
    p.add_argument("--html-out", help="Write self-contained HTML QA report to path")

    sub = p.add_subparsers(dest="command")

    p_mesh = sub.add_parser("audit-mesh", help="Audit OBJ mesh topology, LOD budget, and optional BIM revision clash diff")
    p_mesh.add_argument("--obj", help="Path to Wavefront .obj file")
    p_mesh.add_argument("--demo", action="store_true", help="Use deterministic synthetic defective mesh fixture")
    p_mesh.add_argument("--demo-clean", action="store_true", help="Use deterministic clean manifold mesh fixture")
    p_mesh.add_argument("--lod-budget", type=int, default=65000, help="Max allowed triangle budget (default: 65000)")
    p_mesh.add_argument("--compare-rev", help="Path to reference revision .obj (or 'demo' for synthetic Rev-A)")
    p_mesh.add_argument("--clearance", type=float, default=0.05, help="Minimum inter-object clearance in meters (default: 0.05)")
    p_mesh.add_argument("--json-out", help="Write JSON report to path")
    p_mesh.add_argument("--html-out", help="Write HTML QA report to path")

    p_rig = sub.add_parser("audit-rig", help="Audit JSON/INI skin-weight normalization and ARKit/SGX ExpressionFrameMap")
    p_rig.add_argument("--manifest", help="Path to JSON or INI rig/expression manifest")
    p_rig.add_argument("--demo", action="store_true", help="Use deterministic synthetic defective rig manifest")
    p_rig.add_argument("--demo-clean", action="store_true", help="Use deterministic clean rig manifest")
    p_rig.add_argument("--json-out", help="Write JSON report to path")
    p_rig.add_argument("--html-out", help="Write HTML QA report to path")

    p_bench = sub.add_parser("bench-density", help="Benchmark O(N^2) vs spatial-hash O(N) entity tick budget")
    p_bench.add_argument("--rts-count", type=int, default=1000, help="Autonomous RTS entities (default: 1000)")
    p_bench.add_argument("--fps-count", type=int, default=16, help="FPS player pawns (default: 16)")
    p_bench.add_argument("--radius", type=float, default=12.0, help="Proximity query radius in meters (default: 12.0)")
    p_bench.add_argument("--ticks", type=int, default=3, help="Simulation ticks to average (default: 3)")
    p_bench.add_argument("--budget-ms", type=float, default=16.67, help="Tick frame budget in ms (default: 16.67)")
    p_bench.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    p_bench.add_argument("--json-out", help="Write JSON report to path")
    p_bench.add_argument("--html-out", help="Write HTML QA report to path")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.self_test:
        return run_self_test()

    if args.all_demos:
        reports = [
            audit_mesh(
                parse_obj_text(generate_demo_obj("defective"), "RevB_BIM_Mesh.obj"),
                lod_budget=65000,
                reference_mesh=parse_obj_text(generate_demo_obj("rev_a"), "RevA_BIM_Baseline.obj"),
            ),
            audit_rig(generate_demo_rig_manifest(clean=False)),
            bench_density(rts_count=1000, fps_count=16, ticks=3, seed=42),
        ]
        _emit_outputs(reports, args.json_out, args.html_out)
        return 0

    if args.command == "audit-mesh":
        if args.obj:
            mesh = parse_obj_file(Path(args.obj))
        elif args.demo_clean:
            mesh = parse_obj_text(generate_demo_obj("clean"), "demo_clean.obj")
        else:
            mesh = parse_obj_text(generate_demo_obj("defective"), "demo_rev_b.obj")

        ref_mesh = None
        if args.compare_rev:
            ref_mesh = (
                parse_obj_text(generate_demo_obj("rev_a"), "demo_rev_a.obj")
                if args.compare_rev.lower() == "demo"
                else parse_obj_file(Path(args.compare_rev))
            )
        rep = audit_mesh(mesh, lod_budget=args.lod_budget, reference_mesh=ref_mesh, clearance_m=args.clearance)
        _emit_outputs([rep], args.json_out, args.html_out)
        return 0

    if args.command == "audit-rig":
        manifest = (
            load_rig_manifest(Path(args.manifest))
            if args.manifest
            else generate_demo_rig_manifest(clean=bool(args.demo_clean))
        )
        rep = audit_rig(manifest)
        _emit_outputs([rep], args.json_out, args.html_out)
        return 0

    if args.command == "bench-density":
        rep = bench_density(
            rts_count=args.rts_count,
            fps_count=args.fps_count,
            radius=args.radius,
            ticks=args.ticks,
            budget_ms=args.budget_ms,
            seed=args.seed,
        )
        _emit_outputs([rep], args.json_out, args.html_out)
        return 0

    build_parser().print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
