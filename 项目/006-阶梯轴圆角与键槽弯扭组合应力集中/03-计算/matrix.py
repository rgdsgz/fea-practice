# -*- coding: utf-8 -*-
"""006 正式算例矩阵：4 档圆角 × 有/无键槽 × 3 档网格 = 24 算例。

用法（在 PowerShell 里跑，日志写到 matrix.log）：
    F:\\FreeCAD\\bin\\python.exe D:\\E\\Model\\fem006\\fe\\matrix.py

只跑单个算例做测试：
    F:\\FreeCAD\\bin\\python.exe D:\\E\\Model\\fem006\\fe\\matrix.py r2_kw 6

输出：
    matrix.log    人读日志
    matrix.csv    每算例一行（Kt 三层口径）
"""
import csv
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
LOG = r"D:\E\Model\fem006\fe\matrix.log"
CSV = r"D:\E\Model\fem006\fe\matrix.csv"

# ---- 设计常量 ----
R_BIG, L1, R_SMALL, L2, X_END = 20.0, 80.0, 14.0, 100.0, 180.0
F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
G = E / (2.0 * (1.0 + NU))
I2 = math.pi * R_SMALL ** 4 / 4.0
J2 = math.pi * R_SMALL ** 4 / 2.0

# 名义应力（x=80 截面，Φ28）
M_NOM = abs(F_Y) * L2
S_NOM = M_NOM * R_SMALL / I2                    # 116.00 MPa
T_NOM = T_X * R_SMALL / J2                      # 23.20 MPa
VM_NOM = math.sqrt(S_NOM ** 2 + 3.0 * T_NOM ** 2)  # 122.77 MPa

VARIANTS = [(r, kw) for r in (1, 2, 3, 5) for kw in (False, True)]
LEVELS = [6.0, 4.0, 3.0]

_log = []
_rows = []


def w(s=""):
    _log.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_log) + "\n")


def tag_of(r, kw):
    return "r%d%s" % (r, "_kw" if kw else "")


# ---------------- frd 解析 ----------------
def parse_frd(path):
    """返回 {'DISP': {nid:(u1,u2,u3)}, 'STRESS': {nid:(sxx,syy,szz,sxy,syz,szx)}}"""
    out = {"DISP": {}, "STRESS": {}}
    cur = None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            if ln.startswith(" -4"):
                up = ln.upper()
                if "DISP" in up:
                    cur = "DISP"
                elif "STRESS" in up:
                    cur = "STRESS"
                else:
                    cur = None
                continue
            if ln.startswith(" -5"):
                # -5 是分量名行（SXX/D1…），块继续，不能在这里结束
                continue
            if ln.startswith(" -3"):
                cur = None
                continue
            if cur and ln.startswith(" -1"):
                try:
                    nid = int(ln[3:13])
                except ValueError:
                    continue
                if cur == "DISP":
                    try:
                        out["DISP"][nid] = tuple(
                            float(ln[13 + 12 * k:25 + 12 * k]) for k in range(3))
                    except ValueError:
                        pass
                else:
                    try:
                        out["STRESS"][nid] = tuple(
                            float(ln[13 + 12 * k:25 + 12 * k]) for k in range(6))
                    except ValueError:
                        pass
    return out


def vm_of(s):
    sxx, syy, szz, sxy, syz, szx = s
    return math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2
                            + (szz - sxx) ** 2)
                     + 3.0 * (sxy ** 2 + syz ** 2 + szx ** 2))


def tau_of(s):
    return math.hypot(s[3], s[5])


# ---------------- 区域判定 ----------------
def region_of(x, y, z):
    rad = math.hypot(y, z)
    if 77.5 <= x <= 82.5 and 14.0 <= rad <= 20.5:
        return "fillet"
    if 88.0 <= x <= 132.0 and y >= 9.0:
        return "keyway"
    if 135.0 <= x <= 175.0 and rad >= 13.0:
        return "far"
    return "other"


# ---------------- 单算例 ----------------
def run_case(r, kw, lc):
    tag = tag_of(r, kw)
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise RuntimeError("缺 STEP: " + step)

    name = "%s_lc%g" % (tag, lc)
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + "_m.inp")

    refine = [
        (76.0, 84.0, -21.0, 21.0, -21.0, 21.0, lc / 4.0, lc),
        (86.0, 134.0, 8.0, 21.0, -12.0, 12.0, lc / 4.0, lc),
    ]
    fea.write_geo(geo, step, lc, lc / 5.0, refine=refine, order=2)

    t0 = time.time()
    rc, txt = fea.run_gmsh(geo, mi)
    tg = time.time() - t0
    if rc != 0:
        raise RuntimeError("gmsh rc=%d\n%s" % (rc, txt[-800:]))

    nodes, elems, _ = fea.parse_inp(mi)
    elems = {e: c for e, c in elems.items() if len(c) == 10}
    if not elems:
        raise RuntimeError("没有 C3D10")

    fix = [n for n, p in nodes.items() if abs(p[0]) < 1e-6]
    endf = [n for n, p in nodes.items() if abs(p[0] - X_END) < 1e-6]
    if not fix or not endf:
        raise RuntimeError("端面节点缺失 fix=%d end=%d" % (len(fix), len(endf)))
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
    if not surf:
        raise RuntimeError("端面 x=180 没有单元面")

    L = []
    A = L.append
    A("*HEADING")
    A(" 006 %s lc=%g" % (tag, lc))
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

    t0 = time.time()
    p = subprocess.run([CCX, "-i", os.path.basename(deck)[:-4]], cwd=WORK,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    tc = time.time() - t0
    log = (p.stdout or "") + (p.stderr or "")
    errs = [ln.strip() for ln in log.splitlines() if "*ERROR" in ln.upper()]
    if errs:
        raise RuntimeError("ccx: " + errs[0])

    frd = os.path.join(WORK, name + "_c.frd")
    blk = parse_frd(frd)
    disp, stress = blk["DISP"], blk["STRESS"]
    if not disp:
        raise RuntimeError("frd 无位移")
    if not stress:
        raise RuntimeError("frd 无应力（检查 *EL FILE S）")

    # 分区统计
    best = {"fillet": None, "keyway": None, "far": None, "other": None}
    for nid, s in stress.items():
        p3 = nodes.get(nid)
        if p3 is None:
            continue
        reg = region_of(*p3)
        v = vm_of(s)
        if best[reg] is None or v > best[reg]["vm"]:
            best[reg] = dict(vm=v, sxx=s[0], tau=tau_of(s), xyz=p3,
                             nid=nid, s=s)

    # 端面挠度/扭角
    uy = [disp[n][1] for n in endf if n in disp]
    uz = [disp[n][2] for n in endf if n in disp]
    uy_mean = sum(uy) / len(uy)
    phi = (max(uz) - min(uz)) / (2.0 * R_SMALL)

    row = dict(tag=tag, r=r, kw=int(kw), lc=lc,
               nodes=len(nodes), elems=len(elems),
               tg=round(tg, 1), tc=round(tc, 1),
               uy=round(uy_mean, 5), phi=round(phi, 6))
    for reg in ("fillet", "keyway", "far"):
        b = best[reg]
        if b is None:
            row["%s_vm" % reg] = ""
            row["%s_kt" % reg] = ""
            row["%s_sxx" % reg] = ""
            row["%s_tau" % reg] = ""
            row["%s_x" % reg] = ""
        else:
            row["%s_vm" % reg] = round(b["vm"], 2)
            row["%s_kt" % reg] = round(b["vm"] / VM_NOM, 3)
            row["%s_sxx" % reg] = round(b["sxx"], 2)
            row["%s_tau" % reg] = round(b["tau"], 2)
            row["%s_x" % reg] = "%.1f,%.1f,%.1f" % b["xyz"]
    return row


# ---------------- 主流程 ----------------
def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    only_lc = float(sys.argv[2]) if len(sys.argv) > 2 else None

    w("=" * 96)
    w("006 阶梯轴 弯扭组合 应力集中 —— 算例矩阵")
    w("=" * 96)
    w("")
    w("名义应力（x=80，Φ28 截面）：σ_nom=%.2f MPa  τ_nom=%.2f MPa  vm_nom=%.2f MPa"
      % (S_NOM, T_NOM, VM_NOM))
    w("载荷：F=%.0f N (-y)  T=%.0f N·mm (绕 x)" % (F_Y, T_X))
    w("")
    w("%-8s %5s %8s %8s %9s %9s %9s %9s %9s"
      % ("case", "lc", "nodes", "C3D10", "Kt_fil", "Kt_key", "Kt_far",
         "Uy_tip", "phi"))
    w("-" * 96)

    t_all = time.time()
    for r, kw in VARIANTS:
        tag = tag_of(r, kw)
        if only and tag != only:
            continue
        for lc in LEVELS:
            if only_lc is not None and abs(lc - only_lc) > 1e-6:
                continue
            try:
                row = run_case(r, kw, lc)
                _rows.append(row)
                w("%-8s %5.1f %8d %8d %9s %9s %9s %9.5f %9.6f"
                  % (row["tag"], lc, row["nodes"], row["elems"],
                     row.get("fillet_kt", ""), row.get("keyway_kt", ""),
                     row.get("far_kt", ""), row["uy"], row["phi"]))
                with open(CSV, "w", newline="", encoding="utf-8-sig") as fh:
                    if _rows:
                        wr = csv.DictWriter(fh, fieldnames=list(_rows[0].keys()))
                        wr.writeheader()
                        wr.writerows(_rows)
            except Exception as exc:
                w("%-8s %5.1f   失败: %s"
                  % (tag, lc, str(exc).splitlines()[-1][:60]))
            w("")

    w("=" * 96)
    w("总耗时 %.1f s" % (time.time() - t_all))
    w("日志 %s" % LOG)
    w("数据 %s" % CSV)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        w("FATAL")
        for ln in traceback.format_exc().splitlines():
            w("  " + ln)
    print("\n".join(_log))
