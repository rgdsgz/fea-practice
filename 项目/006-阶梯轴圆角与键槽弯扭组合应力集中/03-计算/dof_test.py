# -*- coding: utf-8 -*-
"""Decisive check: which *DISTRIBUTING DOF list actually transmits bending + torsion
for a shaft whose axis is global X.

Theory for the smooth stepped shaft r2 (no keyway):
    delta_tip = 0.28411 mm   (transverse load F = -2500 N at y)
    phi_tip   = 0.002446 rad (torque T = 1e5 N*mm about x)
"""
import math
import os
import subprocess

import fea

CCX = r"D:\E\Model\tools\PrePoMax\Solver\ccx_dynamic.exe"
WORK = r"D:\E\Model\fem006\fe\work"
LOG = r"D:\E\Model\fem006\fe\dof.log"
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


def build(dofs, use_kinematic=False, name="d"):
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + "_m.inp")
    fea.write_geo(geo, STEP, 8.0, 2.0, order=2)
    rc, txt = fea.run_gmsh(geo, mi)
    if rc != 0:
        raise RuntimeError(txt[-800:])
    nodes, elems, _ = fea.parse_inp(mi)
    elems = {e: c for e, c in elems.items() if len(c) == 10}

    fix = [n for n, p in nodes.items() if abs(p[0]) < 1e-6]
    endf = [n for n, p in nodes.items() if abs(p[0] - X_END) < 1e-6]
    ref = max(nodes) + 1

    faces = fea.C3D10_FACES
    surf, seen = [], set()
    for eid in sorted(elems):
        c = elems[eid]
        for fk, idx in faces.items():
            tri = [c[i] for i in idx[:3]]
            if all(abs(nodes[n][0] - X_END) < 1e-6 for n in tri):
                k = tuple(sorted(tri))
                if k not in seen:
                    seen.add(k)
                    surf.append((eid, fk))

    L = []
    A = L.append
    A("*HEADING")
    A(" dof test")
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
    A("*KINEMATIC" if use_kinematic else "*DISTRIBUTING")
    A(dofs)
    A("*STEP")
    A("*STATIC")
    A("*BOUNDARY")
    A("FIX, 1, 3")
    A("*CLOAD")
    A("%d, 2, %.6g" % (ref, F_Y))
    A("%d, 4, %.6g" % (ref, T_X))
    A("*NODE FILE")
    A("U, RF")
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
        return dict(ok=False, err=errs[0])

    frd = os.path.join(WORK, name + "_c.frd")
    disp, forc = {}, {}
    cur = None
    for ln in open(frd, "r", encoding="utf-8", errors="replace"):
        if ln.startswith(" -4"):
            u = ln.upper()
            cur = "D" if "DISP" in u else ("F" if "FORC" in u else None)
        elif ln.startswith(" -3"):
            cur = None
        elif cur and ln.startswith(" -1"):
            try:
                nid = int(ln[3:13])
                v = tuple(float(ln[13 + 12 * k:25 + 12 * k]) for k in range(3))
            except ValueError:
                continue
            (disp if cur == "D" else forc)[nid] = v

    uy = [disp[n][1] for n in endf if n in disp]
    uz = [disp[n][2] for n in endf if n in disp]
    rf = [forc[n] for n in fix if n in forc]
    if not uy:
        return dict(ok=False, err="no disp on end face")
    return dict(ok=True, uy=sum(uy) / len(uy), uzsp=max(uz) - min(uz),
                rfy=sum(f[1] for f in rf), rfx=sum(f[0] for f in rf),
                rfz=sum(f[2] for f in rf))


def main():
    w("theory: delta=%.5f mm  phi=%.6f rad" % (D_TIP, PHI_TIP))
    w("")
    w("%-22s %10s %10s %10s %9s %9s" %
      ("DOF list", "Uy_tip", "dev%", "Uz_spread", "sumRFy", "sumRFx"))
    w("-" * 76)
    cases = [
        ("1,6  (current)", "1, 6", False),
        ("2,4", "2, 4", False),
        ("1,2,3,4,5,6", "1, 2, 3, 4, 5, 6", False),
        ("1,2,3,4 (no rot y,z)", "1, 2, 3, 4", False),
        ("1,2,3,4,5,6 KINEM", "1, 2, 3, 4, 5, 6", True),
    ]
    for i, (label, dofs, kin) in enumerate(cases):
        try:
            r = build(dofs, kin, name="dt%d" % i)
        except Exception as exc:
            w("%-22s  EXC %s" % (label, str(exc).splitlines()[-1][:40]))
            continue
        if not r["ok"]:
            w("%-22s  FAIL %s" % (label, r["err"][:50]))
            continue
        dev = 100.0 * (abs(r["uy"]) - D_TIP) / D_TIP
        w("%-22s %10.5f %10.2f %10.6f %9.1f %9.1f"
          % (label, r["uy"], dev, r["uzsp"], r["rfy"], r["rfx"]))
    w("")
    w("Expect: Uy ~ -0.2841, dev ~ 0%, sumRFy ~ +2500, sumRFx ~ 0")


try:
    main()
except Exception as exc:
    import traceback
    w("FATAL " + str(exc))
    for ln in traceback.format_exc().splitlines():
        w("  " + ln)
print("\n".join(out))
