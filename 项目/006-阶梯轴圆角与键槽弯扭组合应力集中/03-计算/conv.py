# -*- coding: utf-8 -*-
"""Mesh convergence for the smooth stepped shaft r2, correct coupling DOFs.

Key finding to verify: *DISTRIBUTING DOF list must be 1,2,3,4,5,6.
With "1,6" the end face is NOT kept planar under torsion (Uz spread 0.069 mm),
so torsion is transmitted as a warping field, not a rigid rotation.
"""
import math
import os
import subprocess

import fea

CCX = r"D:\E\Model\tools\PrePoMax\Solver\ccx_dynamic.exe"
WORK = r"D:\E\Model\fem006\fe\work"
LOG = r"D:\E\Model\fem006\fe\conv.log"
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
# Timoshenko 剪切附加挠度（薄段，矩形截面修正系数 10/9）
A2 = math.pi * R_SMALL ** 2
D_SHEAR = abs(F_Y) * L2 / (G * A2) * 10.0 / 9.0

out = []


def w(s=""):
    out.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")


def run(lc, dofs="1, 2, 3, 4, 5, 6", name=None):
    name = name or ("cv%.1f" % lc).replace(".", "p")
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + "_m.inp")
    fea.write_geo(geo, STEP, lc, lc / 4.0, order=2)
    rc, txt = fea.run_gmsh(geo, mi)
    if rc != 0:
        raise RuntimeError(txt[-600:])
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
    A(" conv")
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
    # 端面扭角：取 |Uz| 最大点 / R
    phi = max(abs(u) for u in uz) / R_SMALL if uz else 0.0
    return dict(lc=lc, nodes=len(nodes), elems=len(elems),
                uy=sum(uy) / len(uy), uzsp=max(uz) - min(uz), phi=phi)


def main():
    w("=" * 78)
    w("006 阶梯轴 r2（无键槽）网格收敛 —— *DISTRIBUTING DOF = 1,2,3,4,5,6")
    w("=" * 78)
    w("")
    w("理论：")
    w("  Euler-Bernoulli 端点挠度 δ_E  = %.5f mm" % D_TIP)
    w("  Timoshenko 剪切附加        δ_S  = %.5f mm" % D_SHEAR)
    w("  δ_E + δ_S                      = %.5f mm" % (D_TIP + D_SHEAR))
    w("  端部扭角 φ = %.6f rad" % PHI_TIP)
    w("")
    w("%6s %9s %9s %11s %9s %11s %9s" %
      ("lc", "nodes", "C3D10", "Uy_tip", "dev_E%", "dev_E+S%", "Uz_spread"))
    w("-" * 78)
    rows = []
    for lc in (8.0, 6.0, 4.0, 3.0, 2.5):
        try:
            r = run(lc)
            rows.append(r)
            de = 100.0 * (abs(r["uy"]) - D_TIP) / D_TIP
            des = 100.0 * (abs(r["uy"]) - (D_TIP + D_SHEAR)) / (D_TIP + D_SHEAR)
            w("%6.1f %9d %9d %11.5f %9.2f %11.2f %9.6f"
              % (r["lc"], r["nodes"], r["elems"], r["uy"], de, des,
                 r["uzsp"]))
        except Exception as exc:
            w("%6.1f  失败 %s" % (lc, str(exc).splitlines()[-1][:40]))
    w("")
    if len(rows) >= 2:
        a, b = rows[-2], rows[-1]
        w("相邻两档差值（lc %.1f → %.1f）：Uy %.5f → %.5f，变化 %+.2f%%"
          % (a["lc"], b["lc"], a["uy"], b["uy"],
             100.0 * (abs(b["uy"]) - abs(a["uy"])) / abs(a["uy"])))
        w("")
        w("判据：与 δ_E+δ_S = %.5f mm 的偏差若稳定在 2%% 内且不再随网格变化，")
        w("      说明管线正确，剩余偏差来自圆角/耦合局部柔度，属正常。")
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
