# -*- coding: utf-8 -*-
"""圆角局部加密收敛性：同一几何 r2，只改圆角附近的单元尺寸。

理论目标（Peterson Chart 3.11，D/d=1.4286）：
    r/d = 1/28 = 0.0357  → Kt_bend ≈ 2.6
    r/d = 2/28 = 0.0714  → Kt_bend ≈ 2.1
    r/d = 3/28 = 0.1071  → Kt_bend ≈ 1.85
    r/d = 5/28 = 0.1786  → Kt_bend ≈ 1.6
（弯扭组合的 vm 口径会略高于纯弯，因为 τ 也有集中）
"""
import math
import os
import subprocess

import fea

CCX = r"D:\E\Model\tools\PrePoMax\Solver\ccx_dynamic.exe"
WORK = r"D:\E\Model\fem006\fe\work"
LOG = r"D:\E\Model\fem006\fe\refine.log"
GEO = r"D:\E\Model\fem006\fe\geo"

F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
R_SMALL, X_END, L2 = 14.0, 180.0, 100.0
I2 = math.pi * R_SMALL ** 4 / 4.0
J2 = math.pi * R_SMALL ** 4 / 2.0
S_NOM = abs(F_Y) * L2 * R_SMALL / I2
T_NOM = T_X * R_SMALL / J2
VM_NOM = math.sqrt(S_NOM ** 2 + 3.0 * T_NOM ** 2)

out = []


def w(s=""):
    out.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")


def vm_of(s):
    sxx, syy, szz, sxy, syz, szx = s
    return math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2
                            + (szz - sxx) ** 2)
                     + 3.0 * (sxy ** 2 + syz ** 2 + szx ** 2))


def run(vin, lcmax=8.0, name=None):
    name = name or ("rf%d" % int(vin * 100))
    step = os.path.join(GEO, "r2.step")
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + "_m.inp")
    refine = [(77.0, 84.0, -21.0, 21.0, -21.0, 21.0, vin, lcmax)]
    fea.write_geo(geo, step, lcmax, vin / 2.0, refine=refine, order=2)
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
    A(" refine")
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
    A("*EL FILE")
    A("S")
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
    stress = {}
    cur = None
    for ln in open(frd, "r", encoding="utf-8", errors="replace"):
        if ln.startswith(" -4"):
            cur = "S" if "STRESS" in ln.upper() else None
        elif ln.startswith(" -3"):
            cur = None
        elif cur and ln.startswith(" -1"):
            try:
                nid = int(ln[3:13])
                stress[nid] = tuple(float(ln[13 + 12 * k:25 + 12 * k])
                                    for k in range(6))
            except ValueError:
                continue

    # 圆角区（x 77~84，rad 13.5~20.5）
    best = None
    for nid, s in stress.items():
        p3 = nodes.get(nid)
        if p3 is None:
            continue
        x, y, z = p3
        rad = math.hypot(y, z)
        if 77.0 <= x <= 84.0 and 13.0 <= rad <= 21.0:
            v = vm_of(s)
            if best is None or v > best[0]:
                best = (v, s, p3)
    if best is None:
        raise RuntimeError("圆角区没有应力点")
    return dict(nodes=len(nodes), elems=len(elems), vm=best[0],
                sxx=best[1][0], xyz=best[2])


def main():
    w("=" * 84)
    w("圆角局部加密收敛（r2，D/d=1.4286，r/d=0.0714）")
    w("=" * 84)
    w("名义：σ=%.2f τ=%.2f vm=%.2f MPa" % (S_NOM, T_NOM, VM_NOM))
    w("Peterson 纯弯参考 Kt≈2.1（弯扭组合 vm 口径会略高）")
    w("")
    w("%8s %9s %9s %10s %9s %10s %9s"
      % ("h_fillet", "nodes", "C3D10", "vm_max", "Kt_vm", "sxx", "x,y,z"))
    w("-" * 84)
    prev = None
    for vin in (1.5, 1.0, 0.7, 0.5, 0.35):
        try:
            r = run(vin)
            kt = r["vm"] / VM_NOM
            d = ""
            if prev is not None:
                d = " %+6.2f%%" % (100.0 * (r["vm"] - prev) / prev)
            w("%8.2f %9d %9d %10.2f %9.3f %10.2f  %s%s"
              % (vin, r["nodes"], r["elems"], r["vm"], kt, r["sxx"],
                 "%.1f,%.1f,%.1f" % r["xyz"], d))
            prev = r["vm"]
        except Exception as exc:
            w("%8.2f  失败 %s" % (vin, str(exc).splitlines()[-1][:45]))
    w("")
    w("判据：相邻两档 Kt 变化 <2% 即认为圆角应力已收敛。")


try:
    main()
except Exception as exc:
    import traceback
    w("FATAL " + str(exc))
    for ln in traceback.format_exc().splitlines():
        w("  " + ln)
print("\n".join(out))
