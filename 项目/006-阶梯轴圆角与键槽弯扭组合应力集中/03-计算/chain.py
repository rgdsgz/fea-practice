# -*- coding: utf-8 -*-
"""Decisive validation chain for the 006 shaft pipeline.

Three models, all lc=6 mm, C3D10, same BC/load:
    A  plain cylinder R=14, L=180        -> exact beam theory, validates BC+coupling
    B  r2 smooth stepped shaft           -> adds shoulder + fillet
    C  r2_kw stepped shaft with keyway   -> adds keyway

Reported: tip Uy vs theory, tip twist phi vs theory.
"""
import math
import os
import subprocess

import fea

CCX = r"D:\E\Model\tools\PrePoMax\Solver\ccx_dynamic.exe"
WORK = r"D:\E\Model\fem006\fe\work"
LOG = r"D:\E\Model\fem006\fe\chain.log"
GEO = r"D:\E\Model\fem006\fe\geo"

F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
G = E / (2.0 * (1.0 + NU))

R_BIG, L1, R_SMALL, L2, X_END = 20.0, 80.0, 14.0, 100.0, 180.0
I1 = math.pi * R_BIG ** 4 / 4.0
I2 = math.pi * R_SMALL ** 4 / 4.0
J1 = math.pi * R_BIG ** 4 / 2.0
J2 = math.pi * R_SMALL ** 4 / 2.0
A2 = math.pi * R_SMALL ** 2

# plain cylinder R=14, L=180
IC = math.pi * R_SMALL ** 4 / 4.0
JC = math.pi * R_SMALL ** 4 / 2.0
D_CYL = abs(F_Y) * X_END ** 3 / (3.0 * E * IC)
D_CYL_SH = abs(F_Y) * X_END / (G * A2) * 10.0 / 9.0
PHI_CYL = T_X * X_END / (G * JC)

D_STEP = abs(F_Y) / E * (((X_END ** 3 - (X_END - L1) ** 3) / 3.0) / I1
                         + ((L2 ** 3) / 3.0) / I2)
D_STEP_SH = abs(F_Y) * L2 / (G * A2) * 10.0 / 9.0
PHI_STEP = T_X / G * (L1 / J1 + L2 / J2)

out = []


def w(s=""):
    out.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")


def make_cylinder_step():
    """Write a plain cylinder STEP via FreeCAD-free route: use Gmsh itself."""
    geo = os.path.join(WORK, "cyl.geo")
    with open(geo, "w", encoding="utf-8") as fh:
        fh.write("SetFactory(\"OpenCASCADE\");\n"
                 "Cylinder(1) = {0,0,0, 1,0,0, %g, %g, 2*Pi};\n"
                 "Physical Volume(\"SOLID\") = {1};\n"
                 % (X_END, R_SMALL))
    return geo


def run_geo(geo, name, lc=6.0):
    mi = os.path.join(WORK, name + "_m.inp")
    rc, txt = fea.run_gmsh(geo, mi)
    if rc != 0:
        raise RuntimeError(txt[-600:])
    nodes, elems, _ = fea.parse_inp(mi)
    elems = {e: c for e, c in elems.items() if len(c) == 10}
    if not elems:
        raise RuntimeError("no C3D10")

    fix = [n for n, p in nodes.items() if abs(p[0]) < 1e-6]
    endf = [n for n, p in nodes.items() if abs(p[0] - X_END) < 1e-6]
    if not fix or not endf:
        raise RuntimeError("fix=%d end=%d" % (len(fix), len(endf)))
    ref = max(nodes) + 1

    surf, seen = [], set()
    for eid in sorted(elems):
        c = elems[eid]
        for fk, idx in fea.C3D10_FACES.items():
            tri = [c[i] for i in idx[:3]]
            if all(abs(nodes[n][0] - X_END) < 1e-6 for n in tri):
                k = tuple(sorted(tri))
                if k not in seen:
                    seen.add(k)
                    surf.append((eid, fk))

    L = []
    A = L.append
    A("*HEADING")
    A(" chain")
    A("*NODE, NSET=NALL")
    for n in sorted(nodes):
        x, y, z = nodes[n]
        A("%d, %.9g, %.9g, %.9g" % (n, x, y, z))
    A("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for eid in sorted(elems):
        A("%d, %s" % (eid, ", ".join(str(n) for n in elems[eid])))
    A("*NSET, NSET=FIX")
    for i in range(0, len(fix), 10):
        A(", ".join(str(n) for n in fix[i:i + 10]))
    A("*NODE, NSET=REFN")
    A("%d, %.9g, %.9g, %.9g" % (ref, X_END, 0.0, 0.0))
    A("*SURFACE, NAME=ENDS, TYPE=ELEMENT")
    for eid, fk in surf:
        A("%d, S%d" % (eid, fk))
    A("*MATERIAL, NAME=STEEL")
    A("*ELASTIC")
    A("%.6g, %.4g" % (E, NU))
    A("*SOLID SECTION, ELSET=EALL, MATERIAL=STEEL")
    A("*COUPLING, CONSTRAINT NAME=CP, REF NODE=%d, SURFACE=ENDS" % ref)
    A("*DISTRIBUTING")
    A("1, 6")
    A("*STEP")
    A("*STATIC")
    A("*BOUNDARY")
    A("FIX, 1, 3")
    A("*CLOAD")
    A("%d, 2, %.6g" % (ref, F_Y))
    A("%d, 4, %.6g" % (ref, T_X))
    A("*NODE FILE")
    A("U")
    A("*END STEP")
    deck = os.path.join(WORK, name + "_c.inp")
    with open(deck, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")

    p = subprocess.run([CCX, "-i", os.path.basename(deck)[:-4]], cwd=WORK,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    log = (p.stdout or "") + (p.stderr or "")
    errs = [ln.strip() for ln in log.splitlines() if "*ERROR" in ln.upper()]
    if errs:
        raise RuntimeError(errs[0])

    frd = os.path.join(WORK, name + "_c.frd")
    disp = {}
    cur = None
    for ln in open(frd, "r", encoding="utf-8", errors="replace"):
        if ln.startswith(" -4"):
            cur = "D" if "DISP" in ln.upper() else None
        elif ln.startswith(" -3"):
            cur = None
        elif cur and ln.startswith(" -1"):
            try:
                nid = int(ln[3:13])
                disp[nid] = tuple(float(ln[13 + 12 * k:25 + 12 * k])
                                  for k in range(3))
            except ValueError:
                continue
    uy = [disp[n][1] for n in endf if n in disp]
    uz = [disp[n][2] for n in endf if n in disp]
    return dict(nodes=len(nodes), elems=len(elems),
                uy=sum(uy) / len(uy), phi=(max(uz) - min(uz)) / (2.0 * R_SMALL))


def main():
    w("=" * 80)
    w("006 管线验证链 —— 逐层加特征，每层都对梁理论")
    w("=" * 80)
    w("")
    w("%-26s %8s %8s %11s %9s %11s %9s"
      % ("model", "nodes", "C3D10", "Uy_tip", "dev%", "phi", "dev%"))
    w("-" * 80)

    # A: plain cylinder (STEP exported from FreeCAD)
    try:
        geo = os.path.join(WORK, "ch_cyl.geo")
        fea.write_geo(geo, os.path.join(GEO, "cyl_r14.step"), 6.0, 1.5, order=2)
        r = run_geo(geo, "ch_cyl")
        dd = 100.0 * (abs(r["uy"]) - (D_CYL + D_CYL_SH)) / (D_CYL + D_CYL_SH)
        dp = 100.0 * (r["phi"] - PHI_CYL) / PHI_CYL
        w("%-26s %8d %8d %11.5f %9.2f %11.6f %9.2f"
          % ("A 光圆柱 R14 L180", r["nodes"], r["elems"], r["uy"], dd,
             r["phi"], dp))
        w("    theory: delta_E=%.5f  +shear=%.5f  phi=%.6f"
          % (D_CYL, D_CYL_SH, PHI_CYL))
    except Exception as exc:
        w("A 光圆柱  失败: %s" % str(exc).splitlines()[-1][:60])
    w("")

    # B / C: stepped shaft from STEP
    for tag, label in (("r2", "B 阶梯轴 r2（无键槽）"),
                       ("r2_kw", "C 阶梯轴 r2 + 键槽")):
        step = os.path.join(GEO, tag + ".step")
        if not os.path.isfile(step):
            w("%-26s 缺 STEP" % label)
            continue
        geo = os.path.join(WORK, "ch_" + tag + ".geo")
        fea.write_geo(geo, step, 6.0, 1.5, order=2)
        try:
            r = run_geo(geo, "ch_" + tag)
            dd = 100.0 * (abs(r["uy"]) - (D_STEP + D_STEP_SH)) / (D_STEP + D_STEP_SH)
            dp = 100.0 * (r["phi"] - PHI_STEP) / PHI_STEP
            w("%-26s %8d %8d %11.5f %9.2f %11.6f %9.2f"
              % (label, r["nodes"], r["elems"], r["uy"], dd, r["phi"], dp))
        except Exception as exc:
            w("%-26s 失败: %s" % (label, str(exc).splitlines()[-1][:60]))
    w("")
    w("阶梯轴理论：delta_E=%.5f  +shear=%.5f  phi=%.6f"
      % (D_STEP, D_STEP_SH, PHI_STEP))
    w("")
    w("判据：A 必须 <1%（验证边界/耦合/材料/单位）；")
    w("      B 与 A 的偏差量级说明圆角/轴肩的梁理论误差；")
    w("      C 与 B 之差 = 键槽的真实柔化效应。")
    w("")
    w("（日志：%s）" % LOG)


try:
    main()
except Exception as exc:
    import traceback
    w("FATAL " + str(exc))
    for ln in traceback.format_exc().splitlines():
        w("  " + ln)
print("\n".join(out))
