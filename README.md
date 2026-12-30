# UE5 Asset Gatekeeper

Deterministic, zero-dependency Python 3.12+ CLI for automated 3D asset QA, BIM revision clash detection, UE5/AccuRig facial blendshape validation, and high-density spatial tick-budget benchmarking.

Built by **Nik Yusuf** ([github.com/YusufNik](https://github.com/YusufNik)) — pure Python stdlib, single-file entry point, SHA-256 sealed JSON & self-contained HTML QA reports.

## Architecture

```text
  [.obj Mesh / Rev-A Diff]     [JSON / AccuRig .ini Rig]     [RTS+FPS Entity Sim]
             |                            |                            |
             v                            v                            v
  +--------------------+       +---------------------+      +---------------------+
  |     audit-mesh     |       |      audit-rig      |      |    bench-density    |
  | - Non-manifold     |       | - Zero/unnorm wt    |      | - Naive O(N^2)      |
  | - Boundary holes   |       | - Max bone infl     |      | - Spatial Hash O(N) |
  | - Degenerate tris  |       | - ARKit/SGX targets |      | - Exact pair parity |
  | - Isolated verts   |       | - Frame OOB/dupes   |      | - 60Hz tick budget  |
  | - LOD + BIM clash  |       +---------------------+      +---------------------+
  +--------------------+                  |                            |
             \                            |                           /
              +---------------------------+--------------------------+
                                          v
                     +----------------------------------------+
                     | Canonical SHA-256 Digest + Report Emit |
                     |   -> stdout JSON / --json-out          |
                     |   -> Self-contained dark HTML QA page  |
                     +----------------------------------------+
```

## Quick Start (Zero Dependencies)

```bash
# 1. Run built-in self-test
python ue5_asset_gatekeeper.py --self-test

# 2. Audit a mesh + compare against a structural BIM baseline revision
python ue5_asset_gatekeeper.py audit-mesh --demo --compare-rev demo --clearance 0.05

# 3. Audit a UE5/AccuRig skin-weight & ExpressionFrameMap descriptor (JSON or .ini)
python ue5_asset_gatekeeper.py audit-rig --demo

# 4. Benchmark O(N^2) vs spatial-hash O(N) for 1,000 RTS entities + 16 FPS pawns
python ue5_asset_gatekeeper.py bench-density --rts-count 1000 --fps-count 16 --ticks 3

# 5. Run all 3 gates and emit combined JSON + self-contained HTML report
python ue5_asset_gatekeeper.py --all-demos --json-out sample_qa_report.json --html-out sample_qa_report.html
```

## Verified Sample Output (`--all-demos`)

- **`audit-mesh` (`RevB_BIM_Mesh.obj` vs `RevA_BIM_Baseline.obj`):** Verdict `FAIL` — caught `1` non-manifold edge, `5` open boundary edges, `1` degenerate zero-area triangle, `2` isolated vertices, and `2` BIM spatial violations (`HARD_CLASH` overlap `0.1008 m^3`, penetration `0.28 m` on `MEP_Duct_West` vs `Struct_Column_A1`, centroid shift `-0.39 m`).
- **`audit-rig` (`Hero_CyberScout_AccuRig_v04`):** Verdict `FAIL` — caught `1` zero-weight vertex, `1` unnormalized vertex (`sum=0.84`), `1` excess-influence vertex (`5 > 4`), `2` missing core ARKit/SGX blendshapes (`cheekPuff`, `noseSneerLeft`), `2` out-of-range frame mappings (`74`, `-1`), and `1` frame collision (`frame 4`).
- **`bench-density` (`1000 RTS + 16 FPS`, 1,016 entities, 3 ticks):** Verdict `PASS` — Spatial hash averaged **`4.955 ms/tick`** vs naive **`134.99 ms/tick`** (**`27.24x` speedup**, **`99.21%`** pair checks avoided, **`100%`** exact neighbor-pair parity across `1,436` pairs, well within the `16.67 ms` 60 Hz UE5 budget).

## Tests

```bash
pytest -v tests/test_gatekeeper.py
# or pure stdlib without pytest:
python -m unittest discover -s tests -v
```

Verified: **`13/13` tests passing** + **`5/5` `--self-test` assertions passing** (exit code `0`).
