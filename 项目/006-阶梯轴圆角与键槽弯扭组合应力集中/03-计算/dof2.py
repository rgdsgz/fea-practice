# -*- coding: utf-8 -*-
"""Determine the correct *DISTRIBUTING DOF list by measuring BOTH
tip deflection AND twist angle against beam theory.

r2 smooth shaft, theory:
    delta = 0.28411 mm (Euler-Bernoulli), +0.00559 shear
    phi   = 0.002446 rad
"""
import math
import os
import subprocess

import fea

CCX = r"D:\E\Model\tools\PrePoMax\Solver\ccx_dynamic.exe"
WORK = r"D:\E\Model\fem006\fe\work"
LOG = r"D:\E\Model\fem006\fe\dof2.log"
STEP = r"D:\E\Model\fem006\fe\geo\r2.step"

R_BIG, L1, R_SMALL, L2, X_END = 20.0, 80.0, 14.0, 100.0, 180.0
F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
G = E / (2.0 * (1.0 + NU))
I1 = math.pi * R_BIG ** 4 / 4.0
I2 = math.pi * R_SMALL ** 4 / 4.0
J1 = math.pi * R_BIG ** 4 / 2.0
J2 = math.pi * R_SMALL ** 4 / 2.0
D_TIP = abs(F_Y) / E * (((X_END ** 3 - (X_END - L1) ** 3) / 3.0) / I1
                        + ((L2 ** 3) / 3.0) / I2)
PHI_TIP = T_X / G * (L1 / J1 + L2 / J2)

out = []


def w(s=""):
    out.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")


def run(dofs, name):
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + "_m.inp")
    fea.write_geo(geo, STEP, 6.0, 1.5, order=2)
    rc, txt = fea.run_gmsh(geo, mi)
    if rc != 0:
        raise RuntimeError(txt[-500:])
    nodes, elems, _ = fea.parse_inp(mi)
    elems = {e: c for e, c in elems.items() if len(c) == 10}

    fix = [n for n, p in nodes.items() if abs(p[0]) < 1e-6]
    endf = [n for n, p in nodes.items() if abs(p[0] - X_END) < 1e-6]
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
    A(" dof2")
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
    A(dofs)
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
    phi = (max(uz) - min(uz)) / (2.0 * R_SMALL)
    return dict(nodes=len(nodes), uy=sum(uy) / len(uy), phi=phi,
                uzsp=max(uz) - min(uz))


def main():
    w("theory: delta_E=%.5f mm, phi=%.6f rad" % (D_TIP, PHI_TIP))
    w("")
    w("%-22s %8s %11s %9s %11s %9s" %
      ("DOF list", "nodes", "Uy_tip", "d%", "phi_meas", "p%"))
    w("-" * 76)
    for i, dofs in enumerate(["1, 6", "2, 4", "1, 2, 3, 4, 5, 6",
                              "1, 2, 3, 4", "1, 2, 3, 4, 5, 6, 7",
                              "1,2,3,4,5,6,7,8"]):
        name = "q%d" % i
        try:
            r = run(dofs, name)
        except Exception as exc:
            w("%-22s FAIL %s" % (dofs, str(exc).splitlines()[-1][:40]))
            continue
        dd = 100.0 * (abs(r["uy"]) - D_TIP) / D_TIP
        dp = 100.0 * (r["phi"] - PHI_TIP) / PHI_TIP
        w("%-22s %8d %11.5f %9.2f %11.6f %9.2f"
          % (dofs, r["nodes"], r["uy"], dd, r["phi"], dp))
    w("")
    w("Both d% and p% near 0 => that DOF list is correct.")
    w("p% ~ -100 => torsion NOT transmitted.")


try:
    main()
except Exception as exc:
    import traceback
    w("FATAL " + str(exc))
    for ln in traceback.format_exc().splitlines():
        w("  " + ln)
print("\n".join(out))
