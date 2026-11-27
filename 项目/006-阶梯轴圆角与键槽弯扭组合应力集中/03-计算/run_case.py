# -*- coding: utf-8 -*-
"""006：单算例流水线（STEP → Gmsh → CalculiX deck → ccx → 与梁理论对比）。

用法：
    F:\\FreeCAD\\bin\\python.exe D:\\E\\Model\\fem006\\fe\\run_case.py r2_kw 8 2
参数：变体名  最大网格尺寸(mm)  单元阶次(1=C3D4 / 2=C3D10)
"""
import math
import os
import subprocess
import sys
import time

import fea

CCX = r"D:\E\Model\tools\PrePoMax\Solver\ccx_dynamic.exe"
GEO_DIR = r"D:\E\Model\fem006\fe\geo"
WORK = r"D:\E\Model\fem006\fe\work"

# ---- 设计常量（mm-N-MPa）----
R_BIG, L1 = 20.0, 80.0
R_SMALL, L2 = 14.0, 100.0
X_END = 180.0
F_Y = -2500.0          # N，横向力（-y）
T_X = 100000.0         # N·mm，扭矩（绕 x）
E_STEEL = 210000.0
NU = 0.3
G_STEEL = E_STEEL / (2.0 * (1.0 + NU))

I1 = math.pi * R_BIG ** 4 / 4.0
I2 = math.pi * R_SMALL ** 4 / 4.0
J1 = math.pi * R_BIG ** 4 / 2.0
J2 = math.pi * R_SMALL ** 4 / 2.0

C3D4_FACES = {1: (0, 1, 2), 2: (0, 3, 1), 3: (1, 3, 2), 4: (2, 3, 0)}
C3D10_FACES = fea.C3D10_FACES


def theory():
    """梁理论：端点挠度、扭角、名义应力。"""
    a = (X_END ** 3 - (X_END - L1) ** 3) / 3.0
    b = L2 ** 3 / 3.0
    delta = abs(F_Y) / E_STEEL * (a / I1 + b / I2)
    phi = T_X / G_STEEL * (L1 / J1 + L2 / J2)
    m_nom = abs(F_Y) * L2
    s_nom = m_nom * R_SMALL / I2
    t_nom = T_X * R_SMALL / J2
    vm = math.sqrt(s_nom ** 2 + 3.0 * t_nom ** 2)
    s_root = abs(F_Y) * X_END * R_BIG / I1
    return dict(delta=delta, phi=phi, s_nom=s_nom, t_nom=t_nom, vm=vm,
                s_root=s_root)


def write_deck(deck_path, nodes, elems, ref_node, order):
    """组装 CalculiX deck。"""
    fix = [n for n, (x, y, z) in nodes.items() if abs(x) < 1e-6]
    endf = [n for n, (x, y, z) in nodes.items() if abs(x - X_END) < 1e-6]
    if not fix or not endf:
        raise RuntimeError("找不到端面节点 fix=%d end=%d" % (len(fix), len(endf)))

    faces = C3D10_FACES if order == 2 else C3D4_FACES
    ncorner = 3
    etype = "C3D10" if order == 2 else "C3D4"

    surf = []
    seen = set()
    for eid in sorted(elems):
        conn = elems[eid]
        for fk, idx in faces.items():
            tri = [conn[i] for i in idx[:ncorner]]
            if all(abs(nodes[n][0] - X_END) < 1e-6 for n in tri):
                k = tuple(sorted(tri))
                if k not in seen:
                    seen.add(k)
                    surf.append((eid, fk))
    if not surf:
        raise RuntimeError("端面 x=%.1f 上没有找到单元面" % X_END)

    L = []
    A = L.append
    A("*HEADING")
    A(" 006 shaft : bending + torsion")
    A("**")
    A("*NODE, NSET=NALL")
    for n in sorted(nodes):
        x, y, z = nodes[n]
        A("%d, %.9g, %.9g, %.9g" % (n, x, y, z))
    A("**")
    A("*ELEMENT, TYPE=%s, ELSET=EALL" % etype)
    for eid in sorted(elems):
        A("%d, %s" % (eid, ", ".join(str(n) for n in elems[eid])))
    A("**")
    A("*NSET, NSET=FIX")
    for i in range(0, len(fix), 10):
        A(", ".join(str(n) for n in fix[i:i + 10]))
    A("**")
    A("*NODE, NSET=REFN")
    A("%d, %.9g, %.9g, %.9g" % (ref_node, X_END, 0.0, 0.0))
    A("**")
    A("*SURFACE, NAME=ENDS, TYPE=ELEMENT")
    for eid, fk in surf:
        A("%d, S%d" % (eid, fk))
    A("**")
    A("*MATERIAL, NAME=STEEL")
    A("*ELASTIC")
    A("%.6g, %.4g" % (E_STEEL, NU))
    A("**")
    A("*SOLID SECTION, ELSET=EALL, MATERIAL=STEEL")
    A("**")
    A("*COUPLING, CONSTRAINT NAME=CPEND, REF NODE=%d, SURFACE=ENDS" % ref_node)
    A("*DISTRIBUTING")
    A("1, 6")
    A("**")
    A("*STEP")
    A("*STATIC")
    A("*BOUNDARY")
    A("FIX, 1, 3")
    A("*CLOAD")
    A("%d, 2, %.6g" % (ref_node, F_Y))
    A("%d, 4, %.6g" % (ref_node, T_X))
    A("*NODE FILE")
    A("U")
    A("*EL FILE")
    A("S")
    A("*NODE PRINT, NSET=REFN")
    A("U")
    A("*END STEP")
    with open(deck_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return len(fix), len(endf), len(surf)


def parse_frd_disp(path):
    """解析 .frd 位移块 → {nid: (u1,u2,u3)}。定宽格式，不能 split。"""
    res = {}
    inblk = False
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            if ln.startswith(" -4") and "DISP" in ln.upper():
                inblk = True
                continue
            if ln.startswith(" -3") or ln.startswith(" -4"):
                inblk = False
                continue
            if inblk and ln.startswith(" -1"):
                try:
                    nid = int(ln[3:13])
                    u = tuple(float(ln[13 + 12 * k:25 + 12 * k]) for k in range(3))
                    res[nid] = u
                except ValueError:
                    pass
    return res


def main():
    tag = sys.argv[1] if len(sys.argv) > 1 else "r2_kw"
    lc = float(sys.argv[2]) if len(sys.argv) > 2 else 8.0
    order = int(sys.argv[3]) if len(sys.argv) > 3 else 2

    os.makedirs(WORK, exist_ok=True)
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise SystemExit("缺 STEP: %s" % step)

    geo = os.path.join(WORK, tag + ".geo")
    mesh_inp = os.path.join(WORK, tag + "_mesh.inp")
    fea.write_geo(geo, step, lc, lc / 4.0, order=order)

    t0 = time.time()
    rc, out = fea.run_gmsh(geo, mesh_inp)
    tg = time.time() - t0
    if rc != 0:
        print(out[-2500:])
        raise SystemExit("gmsh 失败 rc=%d" % rc)
    nodes, elems, sets = fea.parse_inp(mesh_inp)
    want = 10 if order == 2 else 4
    elems = {e: c for e, c in elems.items() if len(c) == want}
    if not elems:
        raise SystemExit("没有 %d 节点体单元（检查 ElementOrder）" % want)
    print("gmsh: %d 节点, %d 个 %s (%.1fs, %.1f MB)"
          % (len(nodes), len(elems), "C3D10" if order == 2 else "C3D4",
             tg, os.path.getsize(mesh_inp) / 1048576.0))

    ref = max(nodes) + 1
    deck = os.path.join(WORK, tag + "_ccx.inp")
    nfix, nend, nsurf = write_deck(deck, nodes, elems, ref, order)
    print("deck: 固定 %d 节点, 端面 %d 节点 / %d 面, 参考节点 %d"
          % (nfix, nend, nsurf, ref))

    t0 = time.time()
    p = subprocess.run([CCX, "-i", os.path.basename(deck)[:-4]],
                       cwd=WORK, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    tc = time.time() - t0
    log = (p.stdout or "") + (p.stderr or "")
    if p.returncode != 0 or "*ERROR" in log:
        for ln in log.splitlines():
            if "*ERROR" in ln.upper():
                print("  " + ln)
        raise SystemExit("ccx 失败 rc=%d" % p.returncode)

    frd = os.path.join(WORK, tag + "_ccx.frd")
    disp = parse_frd_disp(frd)
    th = theory()
    if not disp:
        raise SystemExit("frd 里没有位移块")
    ux = [d[0] for d in disp.values()]
    uy = [d[1] for d in disp.values()]
    uz = [d[2] for d in disp.values()]
    uref = disp.get(ref)

    print("ccx: %.1fs  位移 %d 节点" % (tc, len(disp)))
    print("  全场 Uy %.5f … %.5f mm" % (min(uy), max(uy)))
    print("  全场 Ux %.5f … %.5f mm" % (min(ux), max(ux)))
    print("  理论端点挠度 %.5f mm，理论扭角 %.6f rad" % (th["delta"], th["phi"]))
    if uref:
        print("  参考节点 U=(%.6f, %.6f, %.6f)  → 挠度偏差 %+.2f%%"
              % (uref[0], uref[1], uref[2],
                 100.0 * (abs(uref[1]) - th["delta"]) / th["delta"]))
    print("  名义应力 σ=%.2f τ=%.2f vm=%.2f MPa（x=80 截面）"
          % (th["s_nom"], th["t_nom"], th["vm"]))


if __name__ == "__main__":
    main()
