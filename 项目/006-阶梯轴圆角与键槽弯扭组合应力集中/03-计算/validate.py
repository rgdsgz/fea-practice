# -*- coding: utf-8 -*-
"""006 验证：无键槽 vs 有键槽，两者都与梁理论对比。

用法（你自己跑，把 validate.log 内容贴回来）：
    F:\\FreeCAD\\bin\\python.exe D:\\E\\Model\\fem006\\fe\\validate.py

判断标准：
    r2     （无键槽）端点挠度 应与梁理论吻合 ±2%   → 证明网格/边界/载荷/材料都对
    r2_kw  （有键槽）比 r2 大多少                 → 这个差值才是键槽的真实效应
"""
import math
import os
import subprocess
import sys
import time
import traceback

import fea

CCX = r"D:\E\Model\tools\PrePoMax\Solver\ccx_dynamic.exe"
GEO_DIR = r"D:\E\Model\fem006\fe\geo"
WORK = r"D:\E\Model\fem006\fe\work"
LOG = r"D:\E\Model\fem006\fe\validate.log"

R_BIG, L1 = 20.0, 80.0
R_SMALL, L2 = 14.0, 100.0
X_END = 180.0
F_Y = -2500.0
T_X = 100000.0
E_STEEL = 210000.0
NU = 0.3
G_STEEL = E_STEEL / (2.0 * (1.0 + NU))
I1 = math.pi * R_BIG ** 4 / 4.0
I2 = math.pi * R_SMALL ** 4 / 4.0
J1 = math.pi * R_BIG ** 4 / 2.0
J2 = math.pi * R_SMALL ** 4 / 2.0

C3D10_FACES = fea.C3D10_FACES
C3D4_FACES = {1: (0, 1, 2), 2: (0, 3, 1), 3: (1, 3, 2), 4: (2, 3, 0)}

_log = []


def w(s=""):
    _log.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_log) + "\n")


def theory():
    a = (X_END ** 3 - (X_END - L1) ** 3) / 3.0
    b = L2 ** 3 / 3.0
    delta = abs(F_Y) / E_STEEL * (a / I1 + b / I2)
    phi = T_X / G_STEEL * (L1 / J1 + L2 / J2)
    return dict(delta=delta, phi=phi)


def write_deck(deck_path, nodes, elems, ref_node, order):
    fix = [n for n, (x, y, z) in nodes.items() if abs(x) < 1e-6]
    endf = [n for n, (x, y, z) in nodes.items() if abs(x - X_END) < 1e-6]
    if not fix or not endf:
        raise RuntimeError("端面节点缺失 fix=%d end=%d" % (len(fix), len(endf)))

    faces = C3D10_FACES if order == 2 else C3D4_FACES
    etype = "C3D10" if order == 2 else "C3D4"
    ncorner = 3

    surf, seen = [], set()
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
        raise RuntimeError("端面 x=180 上没有单元面")

    L = []
    A = L.append
    A("*HEADING")
    A(" 006 validate : %s" % os.path.basename(deck_path))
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
    A("U, RF")
    A("*EL FILE")
    A("S")
    A("*END STEP")
    with open(deck_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return fix, endf, surf


def parse_frd(path):
    """返回 {"DISP": {nid:(u1,u2,u3)}, "FORC": {nid:(f1,f2,f3)}}。定宽，不能 split。"""
    out = {"DISP": {}, "FORC": {}}
    cur = None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            if ln.startswith(" -4"):
                up = ln.upper()
                cur = "DISP" if "DISP" in up else ("FORC" if "FORC" in up else None)
                continue
            if ln.startswith(" -3"):
                cur = None
                continue
            if cur and ln.startswith(" -1"):
                try:
                    nid = int(ln[3:13])
                    v = tuple(float(ln[13 + 12 * k:25 + 12 * k]) for k in range(3))
                except ValueError:
                    continue
                out[cur][nid] = v
    return out


def solve_case(tag, lc, order=2):
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise RuntimeError("缺 STEP: %s" % step)
    os.makedirs(WORK, exist_ok=True)

    geo = os.path.join(WORK, tag + "_v.geo")
    mesh_inp = os.path.join(WORK, tag + "_v_mesh.inp")
    fea.write_geo(geo, step, lc, lc / 4.0, order=order)

    t0 = time.time()
    rc, out = fea.run_gmsh(geo, mesh_inp)
    tg = time.time() - t0
    if rc != 0:
        raise RuntimeError("gmsh 失败 rc=%d\n%s" % (rc, out[-1500:]))

    nodes, elems, _sets = fea.parse_inp(mesh_inp)
    want = 10 if order == 2 else 4
    elems = {e: c for e, c in elems.items() if len(c) == want}
    if not elems:
        raise RuntimeError("没有 %d 节点体单元" % want)

    ref = max(nodes) + 1
    deck = os.path.join(WORK, tag + "_v_ccx.inp")
    fix, endf, surf = write_deck(deck, nodes, elems, ref, order)

    t0 = time.time()
    p = subprocess.run([CCX, "-i", os.path.basename(deck)[:-4]],
                       cwd=WORK, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    tc = time.time() - t0
    log = (p.stdout or "") + (p.stderr or "")
    if p.returncode != 0 or "*ERROR" in log:
        errs = [ln for ln in log.splitlines() if "*ERROR" in ln.upper()]
        raise RuntimeError("ccx 失败 rc=%d\n%s" % (p.returncode, "\n".join(errs)))

    frd = os.path.join(WORK, tag + "_v_ccx.frd")
    blocks = parse_frd(frd)
    disp, forc = blocks["DISP"], blocks["FORC"]
    if not disp:
        raise RuntimeError("frd 没有位移块")

    uy_tip = [disp[n][1] for n in endf if n in disp]
    uz_tip = [disp[n][2] for n in endf if n in disp]
    rf = [forc[n] for n in fix if n in forc]
    srf = tuple(sum(f[k] for f in rf) for k in range(3))

    return dict(tag=tag, lc=lc, nodes=len(nodes), elems=len(elems),
                nfix=len(fix), nend=len(endf), nsurf=len(surf),
                tg=tg, tc=tc,
                uy_mean=sum(uy_tip) / len(uy_tip),
                uy_min=min(uy_tip), uy_max=max(uy_tip),
                uz_spread=max(uz_tip) - min(uz_tip),
                rf=srf, nrf=len(rf))


def main():
    th = theory()
    w("=" * 72)
    w("006 阶梯轴 弯扭组合 —— 管线验证")
    w("=" * 72)
    w("")
    w("梁理论（光滑阶梯轴，不含键槽）：")
    w("  端点挠度 δ = %.5f mm" % th["delta"])
    w("  端部扭角 φ = %.6f rad" % th["phi"])
    w("  载荷：F = %.0f N (-y)，T = %.0f N·mm (绕 x)" % (F_Y, T_X))
    w("  材料：E = %.0f MPa，ν = %.2f" % (E_STEEL, NU))
    w("")

    res = {}
    for tag in ("r2", "r2_kw"):
        w("-" * 72)
        w("算例 %s" % tag)
        w("-" * 72)
        try:
            r = solve_case(tag, lc=6.0, order=2)
            res[tag] = r
            dev = 100.0 * (abs(r["uy_mean"]) - th["delta"]) / th["delta"]
            w("  网格   %d 节点 / %d 个 C3D10（%.1f s）"
              % (r["nodes"], r["elems"], r["tg"]))
            w("  边界   固定 %d 节点，端面 %d 节点 / %d 个面" %
              (r["nfix"], r["nend"], r["nsurf"]))
            w("  求解   ccx %.1f s" % r["tc"])
            w("")
            w("  端面 Uy   均值 %.5f mm（范围 %.5f … %.5f）"
              % (r["uy_mean"], r["uy_min"], r["uy_max"]))
            w("  端面 Uz   极差 %.6f mm（扭转平面性检查）" % r["uz_spread"])
            w("  固定端反力 Σ = (%.1f, %.1f, %.1f) N（应为 (0, +%.0f, 0)）"
              % (r["rf"][0], r["rf"][1], r["rf"][2], abs(F_Y)))
            w("")
            w("  挠度 FEA %.5f mm  vs  理论 %.5f mm   偏差 %+.2f%%"
              % (abs(r["uy_mean"]), th["delta"], dev))
        except Exception:
            w("  失败：")
            for ln in traceback.format_exc().splitlines():
                w("    " + ln)
        w("")

    if "r2" in res and "r2_kw" in res:
        d0 = abs(res["r2"]["uy_mean"])
        d1 = abs(res["r2_kw"]["uy_mean"])
        w("=" * 72)
        w("结论")
        w("=" * 72)
        w("  无键槽 r2     δ = %.5f mm，对理论 %+.2f%%"
          % (d0, 100.0 * (d0 - th["delta"]) / th["delta"]))
        w("  有键槽 r2_kw  δ = %.5f mm，对理论 %+.2f%%"
          % (d1, 100.0 * (d1 - th["delta"]) / th["delta"]))
        w("  键槽使挠度增加 %.2f%%（这才是键槽的真实柔化效应）"
          % (100.0 * (d1 - d0) / d0))
        w("")
        if abs(d0 - th["delta"]) / th["delta"] < 0.02:
            w("  >>> r2 与理论吻合在 ±2% 内：网格/边界/载荷/材料全部正确，管线可信")
        else:
            w("  >>> r2 与理论偏差超过 ±2%：管线本身有问题，先别往下走")
    w("")
    w("（日志已写入 %s）" % LOG)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        w("FATAL")
        for ln in traceback.format_exc().splitlines():
            w("  " + ln)
    print("\n".join(_log))
