# -*- coding: utf-8 -*-
r"""006 算例矩阵 v3：用 MathEval 距离场取代 Box 场（Box 场会把细网格扩散到全场）。

用法：
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix5.py mesh
        只划网格，不求解，打印 8 个变体的节点/DOF（约 1 分钟，零崩溃风险）
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix5.py
        全部 8 个变体，每个 3 种载荷（弯/扭/组合）
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix5.py r2 mesh
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix5.py r2

为什么换掉 Box 场（实测证据）：
    matrix3 用 Box 场 + V_MID=2.5，r2 得 76,667 节点；
    按体积估算只该有 ~2 万节点。matrix4 把 h_fil 从 0.55 降到 0.40，
    节点从 252,529 暴涨到 627,371（比值 2.5 ≈ (0.55/0.40)³=2.6）——
    说明 Gmsh 的 Box 场把 VIn 细尺寸沿"不可控的渐变距离"扩散到了很远，
    细网格实际覆盖的体积极大。Box 场的渐变距离没有参数可调，是陷阱。

现在的做法：MathEval 距离场，显式给出尺寸-距离关系
    s(d) = min(LC_MAX, h_fil + g·d)        d = 到圆角峰值点的距离
    单元增长率 = 1+g（g=0.22 → 每层放大 22%，在推荐范围 1.2~1.3 内）
    节点数可直接估算，且 8 个几何用同一套参数 → 网格可比。

三个安全闸：
    1) MAX_DOF = 300000，超了不求解（实测 39 万可跑、103 万必崩）
    2) 求解前可用内存 < 6 GB 跳过
    3) 求解前检查负体积单元（翻转），有就跳过
    4) 每算例算完立刻删 inp/frd 等大文件

产出：fe\matrix5.log / fe\matrix5.csv
"""
import csv
import ctypes
import math
import os
import subprocess
import sys
import time
import traceback

CCX = r"D:\E\Model\tools\PrePoMax\Solver\ccx_dynamic.exe"
GMSH = r"F:\FreeCAD\bin\gmsh.exe"
GEO_DIR = r"D:\E\Model\fem006\fe\geo"
WORK = r"D:\E\Model\fem006\fe\work"
LOG = r"D:\E\Model\fem006\fe\matrix5.log"
CSV = r"D:\E\Model\fem006\fe\matrix5.csv"

R_BIG, L1, R_SMALL, L2, X_END = 20.0, 80.0, 14.0, 100.0, 180.0
F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
I2 = math.pi * R_SMALL ** 4 / 4.0
J2 = math.pi * R_SMALL ** 4 / 2.0

M_NOM = abs(F_Y) * L2
S_NOM = M_NOM * R_SMALL / I2
T_NOM = T_X * R_SMALL / J2
VM_NOM = math.sqrt(S_NOM ** 2 + 3.0 * T_NOM ** 2)

M_KEY = abs(F_Y) * (X_END - 110.0)
S_NOM_KEY = M_KEY * R_SMALL / I2
VM_NOM_KEY = math.sqrt(S_NOM_KEY ** 2 + 3.0 * T_NOM ** 2)

VARIANTS = [(r, kw) for r in (1, 2, 3, 5) for kw in (False, True)]
LOADS = [("bend", F_Y, 0.0), ("tors", 0.0, T_X), ("comb", F_Y, T_X)]

LC_MAX = 6.0
G_FIL = 0.22          # 圆角区尺寸增长率（每 mm 增大 0.22 mm/mm）
G_KEY = 0.25
H_KEY = 1.0
MAX_DOF = 300000
MIN_FREE_GB = 6.0

C3D10_FACES = {1: (0, 1, 2, 4, 5, 6), 2: (0, 3, 1, 7, 8, 4),
               3: (1, 3, 2, 8, 9, 5), 4: (2, 3, 0, 9, 7, 6)}
EDGES = [(0, 1, 4), (1, 2, 5), (2, 0, 6), (0, 3, 7), (1, 3, 8), (2, 3, 9)]

_log = []
_rows = []


def w(s=""):
    _log.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_log) + "\n")


class _MSX(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def free_ram_gb():
    try:
        m = _MSX()
        m.dwLength = ctypes.sizeof(_MSX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.ullAvailPhys / (1024.0 ** 3)
    except Exception:
        return 99.0


def vm_of(s):
    sxx, syy, szz, sxy, syz, szx = s
    return math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2
                            + (szz - sxx) ** 2)
                     + 3.0 * (sxy ** 2 + syz ** 2 + szx ** 2))


def tau_of(s):
    return math.sqrt(s[3] ** 2 + s[5] ** 2)


def h_fil_of(r):
    return min(max(r / 2.0, 0.55), 1.20)


def peak_center(r):
    """圆角峰值点（由 matrix3 实测坐标归纳：x ≈ 80+0.72r，y ≈ 14，z ≈ 0）。"""
    return (80.0 + 0.72 * r, R_SMALL, 0.0)


def write_geo(path, step, r, h_fil, kw):
    cx, cy, cz = peak_center(r)
    f_fil = ("min(%.4f, %.4f + %.4f*sqrt((x-%.4f)^2+(y-%.4f)^2+(z-%.4f)^2))"
             % (LC_MAX, h_fil, G_FIL, cx, cy, cz))
    L = [
        'SetFactory("OpenCASCADE");',
        'Merge "%s";' % step.replace("\\", "/"),
        'Mesh.CharacteristicLengthMax = %.4f;' % LC_MAX,
        'Mesh.CharacteristicLengthMin = %.4f;' % (h_fil * 0.6),
        'Mesh.ElementOrder = 2;',
        'Mesh.SecondOrderIncomplete = 0;',
        'Mesh.Algorithm3D = 1;',
        'Field[1] = MathEval;',
        'Field[1].F = "%s";' % f_fil,
    ]
    if kw:
        # 键槽底边（x 94~126, y=10, z=0）的距离场
        f_key = ("min(%.4f, %.4f + %.4f*sqrt((max(0.0,abs(x-110.0)-16.0))^2"
                 "+(y-10.0)^2+z^2))" % (LC_MAX, H_KEY, G_KEY))
        L += [
            'Field[2] = MathEval;',
            'Field[2].F = "%s";' % f_key,
            'Field[3] = Min;',
            'Field[3].FieldsList = {1, 2};',
            'Background Field = 3;',
        ]
    else:
        L.append('Background Field = 1;')
    L.append('Physical Volume("SOLID") = {1};')
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")


def parse_inp(path):
    nodes, elems = {}, {}
    cur = None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            s = ln.strip()
            if not s:
                continue
            if s.startswith("*"):
                up = s.upper()
                cur = "n" if up.startswith("*NODE") else (
                    "e" if up.startswith("*ELEMENT") else None)
                continue
            if cur == "n":
                p = s.split(",")
                if len(p) >= 4:
                    try:
                        nodes[int(p[0])] = (float(p[1]), float(p[2]),
                                            float(p[3]))
                    except ValueError:
                        pass
            elif cur == "e":
                p = [t.strip() for t in s.split(",") if t.strip()]
                if len(p) > 2:
                    try:
                        elems[int(p[0])] = tuple(int(t) for t in p[1:])
                    except ValueError:
                        pass
    return nodes, elems


def tet_vol(p1, p2, p3, p4):
    ax, ay, az = p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]
    bx, by, bz = p3[0] - p1[0], p3[1] - p1[1], p3[2] - p1[2]
    cx, cy, cz = p4[0] - p1[0], p4[1] - p1[1], p4[2] - p1[2]
    return (ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx)
            + az * (bx * cy - by * cx)) / 6.0


def purge(prefix):
    for f in os.listdir(WORK):
        if f.startswith(prefix) and f.split(".")[-1] in (
                "inp", "frd", "12d", "cvg", "sta", "dat", "out"):
            try:
                os.remove(os.path.join(WORK, f))
            except OSError:
                pass


def build_mesh(tag, r, h_fil, kw):
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise RuntimeError("缺 STEP: " + step)
    name = "%s_m" % tag
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + ".inp")
    write_geo(geo, step, r, h_fil, kw)

    t0 = time.time()
    p = subprocess.run([GMSH, os.path.basename(geo), "-3", "-format", "inp",
                        "-o", os.path.basename(mi), "-v", "2"],
                       cwd=WORK, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    tg = time.time() - t0
    if p.returncode != 0 or not os.path.isfile(mi):
        tail = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()
        raise RuntimeError("gmsh rc=%d %s"
                           % (p.returncode, tail[-1][:70] if tail else "?"))

    nodes, elems = parse_inp(mi)
    elems = {e: c for e, c in elems.items() if len(c) == 10}
    if not elems:
        raise RuntimeError("没有 C3D10")

    # 翻转/退化单元检查
    bad = 0
    for c in elems.values():
        try:
            v = tet_vol(nodes[c[0]], nodes[c[1]], nodes[c[2]], nodes[c[3]])
        except KeyError:
            bad += 1
            continue
        if v <= 0.0:
            bad += 1
    return dict(nodes=nodes, elems=elems, tg=tg, bad=bad,
                dof=len(nodes) * 3, mi=mi)


def write_deck(mesh, name, fy, tx):
    nodes, elems = mesh["nodes"], mesh["elems"]
    ref = max(nodes) + 1
    fix = [n for n, q in nodes.items() if abs(q[0]) < 1e-6]
    endf = [n for n, q in nodes.items() if abs(q[0] - X_END) < 1e-6]
    if not fix or not endf:
        raise RuntimeError("端面缺失 fix=%d end=%d" % (len(fix), len(endf)))

    surf, seen = [], set()
    for eid in sorted(elems):
        c = elems[eid]
        for fk, idx in C3D10_FACES.items():
            tri = [c[i] for i in idx[:3]]
            if all(abs(nodes[n][0] - X_END) < 1e-6 for n in tri):
                k = tuple(sorted(tri))
                if k not in seen:
                    seen.add(k)
                    surf.append((eid, fk))
    if not surf:
        raise RuntimeError("端面 x=180 无单元面")

    L = ["*HEADING", " 006 %s" % name, "*NODE, NSET=NALL"]
    for n in sorted(nodes):
        x, y, z = nodes[n]
        L.append("%d, %.9g, %.9g, %.9g" % (n, x, y, z))
    L.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for eid in sorted(elems):
        L.append("%d, %s" % (eid, ", ".join(str(n) for n in elems[eid])))
    L.append("*NSET, NSET=FIX")
    for i in range(0, len(fix), 10):
        L.append(", ".join(str(n) for n in fix[i:i + 10]))
    L += ["*NODE, NSET=REFN",
          "%d, %.9g, %.9g, %.9g" % (ref, X_END, 0.0, 0.0),
          "*SURFACE, NAME=ENDS, TYPE=ELEMENT"]
    for eid, fk in surf:
        L.append("%d, S%d" % (eid, fk))
    L += ["*MATERIAL, NAME=STEEL", "*ELASTIC", "%.6g, %.4g" % (E, NU),
          "*SOLID SECTION, ELSET=EALL, MATERIAL=STEEL",
          "*COUPLING, CONSTRAINT NAME=CP, REF NODE=%d, SURFACE=ENDS" % ref,
          "*DISTRIBUTING", "1, 6",
          "*STEP", "*STATIC", "*BOUNDARY", "FIX, 1, 3", "*CLOAD"]
    if abs(fy) > 1e-9:
        L.append("%d, 2, %.6g" % (ref, fy))
    if abs(tx) > 1e-9:
        L.append("%d, 4, %.6g" % (ref, tx))
    L += ["*NODE FILE", "U", "*EL FILE", "S", "*END STEP"]
    deck = os.path.join(WORK, name + ".inp")
    with open(deck, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return deck, endf


def parse_frd(path):
    out = {"DISP": {}, "STRESS": {}}
    cur = None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            if ln.startswith(" -4"):
                up = ln.upper()
                cur = "DISP" if "DISP" in up else (
                    "STRESS" if "STRESS" in up else None)
                continue
            if ln.startswith(" -3"):
                cur = None
                continue
            if ln.startswith(" -5"):
                continue
            if cur and ln.startswith(" -1"):
                try:
                    nid = int(ln[3:13])
                    v = tuple(float(ln[13 + 12 * k:25 + 12 * k])
                              for k in range(3 if cur == "DISP" else 6))
                except ValueError:
                    continue
                out[cur][nid] = v
    return out


def solve(deck):
    fr = free_ram_gb()
    if fr < MIN_FREE_GB:
        raise RuntimeError("可用内存只剩 %.1f GB < %.0f GB，跳过" % (fr, MIN_FREE_GB))
    t0 = time.time()
    p = subprocess.run([CCX, "-i", os.path.basename(deck)[:-4]], cwd=WORK,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    tc = time.time() - t0
    log = (p.stdout or "") + (p.stderr or "")
    errs = [ln.strip() for ln in log.splitlines() if "*ERROR" in ln.upper()]
    if errs:
        raise RuntimeError("ccx: " + errs[0][:80])
    frd = deck[:-4] + ".frd"
    if not os.path.isfile(frd) or os.path.getsize(frd) < 1024:
        raise RuntimeError("ccx 无输出（可能内存不足被终止）")
    return parse_frd(frd), tc


def in_fillet(r, x, y, z):
    rad = math.hypot(y, z)
    return (80.0 - 1.0 <= x <= 80.0 + r + 2.0
            and R_SMALL - 1.0 <= rad <= R_SMALL + r + 2.0)


def in_keyway(x, y, z):
    return 88.0 <= x <= 132.0 and y >= 9.5 and abs(z) <= 4.5


def in_far(x, y, z):
    return 140.0 <= x <= 172.0 and math.hypot(y, z) >= 13.0


def peaks(mesh, stress, r, kw):
    out = {"pos": {}, "neg": {}}
    for nid, s in stress.items():
        q = mesh["nodes"].get(nid)
        if q is None:
            continue
        x, y, z = q
        side = "pos" if y >= 8.0 else ("neg" if y <= -8.0 else None)
        if side is None:
            continue
        v = vm_of(s)
        d = out[side]
        if in_fillet(r, x, y, z):
            reg = "fil"
        elif kw and in_keyway(x, y, z):
            reg = "key"
        elif in_far(x, y, z):
            reg = "far"
        else:
            continue
        if reg not in d or v > d[reg][0]:
            d[reg] = (v, q, s)
    return out


def run_case(r, kw, mesh_only=False):
    tag = "r%d%s" % (r, "_kw" if kw else "")
    h_fil = h_fil_of(r)
    mesh = build_mesh(tag, r, h_fil, kw)
    nnode, nelem, dof = len(mesh["nodes"]), len(mesh["elems"]), mesh["dof"]
    w("%-7s h_fil=%.2f  nodes=%6d  C3D10=%6d  DOF=%7d  %s  翻转=%d  (%.1fs)"
      % (tag, h_fil, nnode, nelem, dof,
         "OK " if dof <= MAX_DOF else "超限", mesh["bad"], mesh["tg"]))

    base = dict(tag=tag, r=r, kw=int(kw), h_fil=round(h_fil, 2),
                nodes=nnode, elems=nelem, dof=dof, tg=round(mesh["tg"], 1),
                flipped=mesh["bad"])
    if mesh_only:
        purge(tag + "_m")
        return [base]
    if dof > MAX_DOF:
        raise RuntimeError("DOF %d > 上限 %d，不求解" % (dof, MAX_DOF))
    if mesh["bad"] > 0:
        raise RuntimeError("有 %d 个翻转单元，不求解" % mesh["bad"])

    rows = []
    for lname, fy, tx in LOADS:
        deck, endf = write_deck(mesh, "%s_%s" % (tag, lname), fy, tx)
        blk, tc = solve(deck)
        if not blk["STRESS"]:
            raise RuntimeError("frd 无应力块")
        pk = peaks(mesh, blk["STRESS"], r, kw)
        uy = [blk["DISP"][n][1] for n in endf if n in blk["DISP"]]
        uz = [blk["DISP"][n][2] for n in endf if n in blk["DISP"]]
        row = dict(base)
        row.update(load=lname, tc=round(tc, 1),
                   uy=round(sum(uy) / len(uy), 5) if uy else "",
                   phi=round((max(uz) - min(uz)) / (2.0 * R_SMALL), 6)
                   if uz else "")
        nom = {"bend": S_NOM, "tors": T_NOM, "comb": VM_NOM}[lname]
        nom_key = {"bend": S_NOM_KEY, "tors": T_NOM,
                   "comb": VM_NOM_KEY}[lname]
        for side in ("pos", "neg"):
            for reg in ("fil", "key", "far"):
                b = pk[side].get(reg)
                pre = "%s_%s" % (reg, side)
                if b is None:
                    row[pre + "_kt"] = ""
                    row[pre + "_vm"] = ""
                    row[pre + "_xyz"] = ""
                    row[pre + "_sxx"] = ""
                else:
                    n0 = nom_key if reg in ("key", "far") else nom
                    row[pre + "_kt"] = round(b[0] / n0, 3)
                    row[pre + "_vm"] = round(b[0], 2)
                    row[pre + "_xyz"] = "%.1f,%.1f,%.1f" % b[1]
                    row[pre + "_sxx"] = round(b[2][0], 2)
        rows.append(row)
        purge("%s_%s" % (tag, lname))
    purge("%s_m" % tag)
    return rows


def main():
    args = sys.argv[1:]
    mesh_only = "mesh" in args
    rest = [a for a in args if a != "mesh"]
    only = rest[0] if rest else None
    valid = ["r%d%s" % (r, "_kw" if kw else "") for r, kw in VARIANTS]
    if only is not None and only not in valid:
        raise SystemExit("[ARG1] variant, choose from: %s (got %r)"
                         % (" / ".join(valid), only))

    w("=" * 100)
    w("006 阶梯轴 弯扭组合 应力集中 —— 算例矩阵 v3（MathEval 距离场）")
    w("=" * 100)
    w("")
    w("名义  x=80 : σ=%.2f  τ=%.2f  vm=%.2f MPa" % (S_NOM, T_NOM, VM_NOM))
    w("名义  x=110: σ=%.2f  τ=%.2f  vm=%.2f MPa"
      % (S_NOM_KEY, T_NOM, VM_NOM_KEY))
    w("网格  s(d)=min(%.1f, h_fil+%.2f·d)  h_fil=clamp(r/2,0.55,1.20)"
      % (LC_MAX, G_FIL))
    w("      DOF 上限 %d   内存门槛 %.0f GB   当前可用 %.1f GB"
      % (MAX_DOF, MIN_FREE_GB, free_ram_gb()))
    if mesh_only:
        w("      模式：只划网格，不求解")
    w("")
    w("%-8s %-6s %7s %7s %8s %7s %6s %7s"
      % ("case", "h_fil", "nodes", "C3D10", "DOF", "状态", "翻转", "耗时"))
    w("-" * 100)

    t_all = time.time()
    for r, kw in VARIANTS:
        tag = "r%d%s" % (r, "_kw" if kw else "")
        if only and tag != only:
            continue
        try:
            _rows.extend(run_case(r, kw, mesh_only=mesh_only))
        except Exception as exc:
            msg = str(exc).splitlines()[-1] if str(exc) else "?"
            w("%-8s   失败: %s" % (tag, msg[:76]))
            purge(tag)

    w("")
    w("=" * 100)
    if not mesh_only:
        comb = [x for x in _rows if x.get("load") == "comb"]
        if comb:
            w("组合载荷（弯+扭）")
            w("%-8s %7s %10s %10s %10s %10s %10s"
              % ("case", "h_fil", "Kt_fil(+y)", "Kt_fil(-y)", "Kt_key(+y)",
                 "Kt_far", "Uy_tip"))
            w("-" * 100)
            for x in comb:
                w("%-8s %7.2f %10s %10s %10s %10s %9s"
                  % (x["tag"], x["h_fil"], x.get("fil_pos_kt", ""),
                     x.get("fil_neg_kt", ""), x.get("key_pos_kt", ""),
                     x.get("far_pos_kt", ""), x["uy"]))
            w("")
            w("弯 / 扭 分离（+y 侧圆角，对标 Peterson Chart 3.11 / 3.12）")
            w("%-8s %12s %12s" % ("case", "Kt_bend", "Kt_tors"))
            w("-" * 100)
            by = {}
            for x in _rows:
                by.setdefault(x["tag"], {})[x.get("load")] = x
            for r, kw in VARIANTS:
                tg = "r%d%s" % (r, "_kw" if kw else "")
                d = by.get(tg, {})
                b, t = d.get("bend"), d.get("tors")
                w("%-8s %12s %12s"
                  % (tg, b.get("fil_pos_kt", "") if b else "",
                     t.get("fil_pos_kt", "") if t else ""))
            w("")
            w("叠加效应：键槽对圆角 Kt 的放大（+y 侧=键槽侧，-y 侧=对照）")
            w("%-4s %12s %12s %9s   %12s %12s %9s"
              % ("r", "无槽(+y)", "有槽(+y)", "放大比",
                 "无槽(-y)", "有槽(-y)", "对照比"))
            w("-" * 100)
            for r in (1, 2, 3, 5):
                a = by.get("r%d" % r, {}).get("comb")
                b = by.get("r%d_kw" % r, {}).get("comb")
                if not a or not b:
                    continue
                pa, pb = a.get("fil_pos_kt", ""), b.get("fil_pos_kt", "")
                na, nb = a.get("fil_neg_kt", ""), b.get("fil_neg_kt", "")
                r1 = "%.3f" % (float(pb) / float(pa)) if pa and pb else "—"
                r2 = "%.3f" % (float(nb) / float(na)) if na and nb else "—"
                w("%-4d %12s %12s %9s   %12s %12s %9s"
                  % (r, pa, pb, r1, na, nb, r2))
            w("")
            w("判读：放大比≈1 且对照比≈1 → 两特征独立（St. Venant 预期）；")
            w("      放大比>1 而对照比≈1 → 真实叠加效应；")
            w("      两个比同时偏离 → 网格/整体柔度差异，需复核。")
            w("")
    if not _rows:
        w("!! 没有跑任何算例")
        w("")
    w("总耗时 %.1f min" % ((time.time() - t_all) / 60.0))
    w("日志 %s" % LOG)
    w("数据 %s" % CSV)
    if _rows:
        keys = []
        for row in _rows:
            for k in row:
                if k not in keys:
                    keys.append(k)
        with open(CSV, "w", newline="", encoding="utf-8-sig") as fh:
            wr = csv.DictWriter(fh, fieldnames=keys)
            wr.writeheader()
            wr.writerows(_rows)


def _console(text):
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "gbk"
        sys.stdout.write(text.encode(enc, "replace").decode(enc, "replace") + "\n")


if __name__ == "__main__":
    try:
        main()
    except SystemExit as exc:
        _console(str(exc))
        raise SystemExit(1)
    except Exception:
        w("FATAL")
        for ln in traceback.format_exc().splitlines():
            w("  " + ln)
    _console("\n".join(_log[-70:]))
