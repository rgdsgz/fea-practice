# -*- coding: utf-8 -*-
r"""006 正式算例矩阵 v2：修正网格膨胀 + 弯/扭/组合分离 + 双侧峰值分别报告。

用法：
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix4.py
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix4.py r2
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix4.py r2_kw
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix4.py r2 3      # 3 档网格收敛

相对 matrix3.py 的三处修正：
  1) 过渡区尺寸 VIn 固定 2.5 mm，不再跟 h_fil 联动。
     matrix3 里 v_out = h_fil*3，r=1 时 h_fil=0.55 → v_out=1.65，
     铺满整个过渡箱（14×44×44）→ 25 万节点 / 76 万 DOF，直接被跳过。
  2) h_fil = clamp(r/2.5, 0.40, 1.20)：r=1→0.40 r=2→0.80 r=3/5→1.20
  3) 峰值分 +y 侧 / −y 侧分别报告。
     键槽在 +y 侧，两侧在纯弯下 |σ| 相等、vm 几乎相同，
     matrix3 用「全场最大值」会让 r5_kw 的峰值跑到 −y 侧（实测 y=−13.8），
     与其他档不同源。本脚本固定 +y 侧为叠加效应判据，−y 侧作对照。

内存安全（本机 15.7 GB 实测）：
    DOF <= 36 万可跑；103 万必崩（0xC0000005）。
    本脚本硬上限 MAX_DOF = 360000；求解前要求可用内存 >= 6 GB；
    每算例算完立刻删 inp/frd 等大文件。

产出：
    fe\matrix4.log   人读日志
    fe\matrix4.csv   数据表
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
LOG = r"D:\E\Model\fem006\fe\matrix4.log"
CSV = r"D:\E\Model\fem006\fe\matrix4.csv"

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

LC_MAX = 8.0
V_MID = 2.5               # 过渡区特征尺寸，固定不随 h_fil 变
MAX_DOF = 360000
MIN_FREE_GB = 6.0

C3D10_FACES = {1: (0, 1, 2, 4, 5, 6), 2: (0, 3, 1, 7, 8, 4),
               3: (1, 3, 2, 8, 9, 5), 4: (2, 3, 0, 9, 7, 6)}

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
    """圆角上约 2.5 个单元（0.40 下限保证 r=1 也不至于只有 1 层）。"""
    return min(max(r / 2.5, 0.40), 1.20)


def patch_of(r):
    """圆角 +y 侧加密窗。凸圆角面从 (80, 14+r) 到 (80+r, 14)，圆心 (80+r, 14+r)。"""
    return (80.0 - 1.0, 80.0 + r + 2.0,
            R_SMALL - 1.0, R_SMALL + r + 2.0,
            -7.0, 7.0)


def write_geo(path, step, r, h_fil):
    x0, x1, y0, y1, z0, z1 = patch_of(r)
    v_out = min(V_MID, max(1.2, h_fil * 2.5))
    L = [
        'SetFactory("OpenCASCADE");',
        'Merge "%s";' % step.replace("\\", "/"),
        'Mesh.CharacteristicLengthMax = %.4f;' % LC_MAX,
        'Mesh.CharacteristicLengthMin = %.4f;' % (h_fil * 0.6),
        'Mesh.ElementOrder = 2;',
        'Mesh.SecondOrderIncomplete = 0;',
        'Mesh.Algorithm3D = 1;',
        # 层 1：圆角细网格
        'Field[1] = Box;',
        'Field[1].VIn = %.4f;' % h_fil,
        'Field[1].VOut = %.4f;' % v_out,
        'Field[1].XMin = %.4f; Field[1].XMax = %.4f;' % (x0, x1),
        'Field[1].YMin = %.4f; Field[1].YMax = %.4f;' % (y0, y1),
        'Field[1].ZMin = %.4f; Field[1].ZMax = %.4f;' % (z0, z1),
        # 层 2：过渡区，VIn 固定 V_MID（这是 matrix3 的 bug 所在）
        'Field[2] = Box;',
        'Field[2].VIn = %.4f;' % V_MID,
        'Field[2].VOut = %.4f;' % LC_MAX,
        'Field[2].XMin = %.4f; Field[2].XMax = %.4f;' % (x0 - 4.0, x1 + 6.0),
        'Field[2].YMin = -22.0; Field[2].YMax = 22.0;',
        'Field[2].ZMin = -22.0; Field[2].ZMax = 22.0;',
        'Field[3] = Min;',
        'Field[3].FieldsList = {1, 2};',
        'Background Field = 3;',
        'Physical Volume("SOLID") = {1};',
    ]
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


def purge(prefix):
    n = 0
    for f in os.listdir(WORK):
        if f.startswith(prefix) and f.split(".")[-1] in (
                "inp", "frd", "12d", "cvg", "sta", "dat", "out"):
            try:
                os.remove(os.path.join(WORK, f))
                n += 1
            except OSError:
                pass
    return n


def build_mesh(tag, r, h_fil):
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise RuntimeError("缺 STEP: " + step)
    name = "%s_m" % tag
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + ".inp")
    write_geo(geo, step, r, h_fil)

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
    dof = len(nodes) * 3
    if dof > MAX_DOF:
        raise RuntimeError("网格太大 %d 节点 / %d DOF > 上限 %d"
                           % (len(nodes), dof, MAX_DOF))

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
    return dict(nodes=nodes, elems=elems, fix=fix, endf=endf, surf=surf,
                tg=tg, dof=dof)


def write_deck(mesh, name, fy, tx):
    nodes, elems = mesh["nodes"], mesh["elems"]
    ref = max(nodes) + 1
    L = ["*HEADING", " 006 %s" % name, "*NODE, NSET=NALL"]
    for n in sorted(nodes):
        x, y, z = nodes[n]
        L.append("%d, %.9g, %.9g, %.9g" % (n, x, y, z))
    L.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for eid in sorted(elems):
        L.append("%d, %s" % (eid, ", ".join(str(n) for n in elems[eid])))
    L.append("*NSET, NSET=FIX")
    for i in range(0, len(mesh["fix"]), 10):
        L.append(", ".join(str(n) for n in mesh["fix"][i:i + 10]))
    L += ["*NODE, NSET=REFN",
          "%d, %.9g, %.9g, %.9g" % (ref, X_END, 0.0, 0.0),
          "*SURFACE, NAME=ENDS, TYPE=ELEMENT"]
    for eid, fk in mesh["surf"]:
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
    return deck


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
        raise RuntimeError("可用内存只剩 %.1f GB < %.1f GB，跳过"
                           % (fr, MIN_FREE_GB))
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
        raise RuntimeError("ccx 无输出（可能内存不足被系统终止）")
    return parse_frd(frd), tc


def in_fillet(r, x, y, z):
    """圆角区：x 在圆角跨度内、到轴心距离在 R_SMALL..R_SMALL+r 之间。"""
    rad = math.hypot(y, z)
    return (80.0 - 1.0 <= x <= 80.0 + r + 2.0
            and R_SMALL - 1.0 <= rad <= R_SMALL + r + 2.0)


def in_keyway(x, y, z):
    return 88.0 <= x <= 132.0 and y >= 9.5 and abs(z) <= 4.5


def in_far(x, y, z):
    return 140.0 <= x <= 172.0 and math.hypot(y, z) >= 13.0


def peaks(mesh, stress, r, kw):
    """返回 dict: {side: {region: (value, xyz, s)}}，side = 'pos'/'neg'。"""
    out = {"pos": {}, "neg": {}}
    for nid, s in stress.items():
        q = mesh["nodes"].get(nid)
        if q is None:
            continue
        x, y, z = q
        side = "pos" if y >= 8.0 else ("neg" if y <= -8.0 else None)
        if side is None:
            continue
        for region, fn in (("fil", lambda: in_fillet(r, x, y, z)),
                           ("key", lambda: kw and in_keyway(x, y, z)),
                           ("far", lambda: in_far(x, y, z))):
            if not fn():
                continue
            v = vm_of(s)
            d = out[side]
            if region not in d or v > d[region][0]:
                d[region] = (v, q, s)
            break
    return out


def run_case(r, kw, h_fil=None, load=None):
    tag = "r%d%s" % (r, "_kw" if kw else "")
    h_fil = h_fil if h_fil is not None else h_fil_of(r)
    loads = [(load, {"bend": (F_Y, 0.0), "tors": (0.0, T_X),
                     "comb": (F_Y, T_X)}[load])] if load else LOADS
    mesh = build_mesh(tag, r, h_fil)
    nnode, nelem, dof = len(mesh["nodes"]), len(mesh["elems"]), mesh["dof"]

    base = dict(tag=tag, r=r, kw=int(kw), h_fil=round(h_fil, 2),
                nodes=nnode, elems=nelem, dof=dof, tg=round(mesh["tg"], 1))
    rows = []
    for lname, (fy, tx) in loads:
        deck = write_deck(mesh, "%s_%s" % (tag, lname), fy, tx)
        blk, tc = solve(deck)
        if not blk["STRESS"]:
            raise RuntimeError("frd 无应力块")
        pk = peaks(mesh, blk["STRESS"], r, kw)
        uy = [blk["DISP"][n][1] for n in mesh["endf"] if n in blk["DISP"]]
        uz = [blk["DISP"][n][2] for n in mesh["endf"] if n in blk["DISP"]]

        row = dict(base)
        row.update(load=lname, tc=round(tc, 1),
                   uy=round(sum(uy) / len(uy), 5) if uy else "",
                   phi=round((max(uz) - min(uz)) / (2.0 * R_SMALL), 6)
                   if uz else "")
        nom = {"bend": S_NOM, "tors": T_NOM, "comb": VM_NOM}[lname]
        nom_key = {"bend": S_NOM_KEY, "tors": T_NOM,
                   "comb": VM_NOM_KEY}[lname]
        for side in ("pos", "neg"):
            for region in ("fil", "key", "far"):
                b = pk[side].get(region)
                pre = "%s_%s" % (region, side)
                if b is None:
                    row[pre + "_kt"] = ""
                    row[pre + "_vm"] = ""
                    row[pre + "_xyz"] = ""
                    row[pre + "_sxx"] = ""
                else:
                    n0 = nom_key if region in ("key", "far") else nom
                    row[pre + "_kt"] = round(b[0] / n0, 3)
                    row[pre + "_vm"] = round(b[0], 2)
                    row[pre + "_xyz"] = "%.1f,%.1f,%.1f" % b[1]
                    row[pre + "_sxx"] = round(b[2][0], 2)
        rows.append(row)
        purge("%s_%s" % (tag, lname))
    purge("%s_m" % tag)
    return rows


def richardson(pairs):
    if len(pairs) < 2:
        return None
    (h1, k1), (h2, k2) = pairs[-2], pairs[-1]
    den = (h1 / h2) ** 2 - 1.0
    if den <= 1e-9:
        return None
    return k2 + (k2 - k1) / den


def main():
    args = sys.argv[1:]
    only = args[0] if args else None
    nlevel = int(args[1]) if len(args) > 1 else 1
    valid = ["r%d%s" % (r, "_kw" if kw else "") for r, kw in VARIANTS]
    if only is not None and only not in valid:
        raise SystemExit("[ARG1] variant, choose from: %s (got %r)"
                         % (" / ".join(valid), only))

    w("=" * 108)
    w("006 阶梯轴 弯扭组合 应力集中 —— 算例矩阵 v2")
    w("=" * 108)
    w("")
    w("名义  x=80 截面 : σ=%.2f  τ=%.2f  vm=%.2f MPa" % (S_NOM, T_NOM, VM_NOM))
    w("名义  x=110 键槽: σ=%.2f  τ=%.2f  vm=%.2f MPa"
      % (S_NOM_KEY, T_NOM, VM_NOM_KEY))
    w("载荷  F=%.0f N (-y)   T=%.0f N·mm (绕 x)" % (F_Y, T_X))
    w("网格  圆角 h_fil=clamp(r/2.5,0.40,1.20)  过渡区 %.1f mm  全局 %.1f mm"
      % (V_MID, LC_MAX))
    w("      上限 %d DOF   要求可用内存 >= %.0f GB   当前 %.1f GB"
      % (MAX_DOF, MIN_FREE_GB, free_ram_gb()))
    w("")

    t_all = time.time()
    for r, kw in VARIANTS:
        tag = "r%d%s" % (r, "_kw" if kw else "")
        if only and tag != only:
            continue

        if nlevel <= 1:
            try:
                _rows.extend(run_case(r, kw))
            except Exception as exc:
                msg = str(exc).splitlines()[-1] if str(exc) else "?"
                w("%-7s   失败: %s" % (tag, msg[:86]))
                purge(tag)
            w("")
            continue

        # 收敛模式：h 依次减半
        h0 = h_fil_of(r)
        hs = [h0 * (1.6 ** k) for k in range(nlevel - 1, -1, -1)]
        hs = [h for h in hs if h <= h0 * 2.0]
        hist = {"bend": [], "tors": [], "comb": []}
        for h in hs:
            try:
                rr = run_case(r, kw, h_fil=h, load=None)
            except Exception as exc:
                msg = str(exc).splitlines()[-1] if str(exc) else "?"
                w("%-7s h=%.2f  失败: %s" % (tag, h, msg[:80]))
                purge(tag)
                continue
            for row in rr:
                if row.get("fil_pos_kt") != "":
                    hist[row["load"]].append((h, float(row["fil_pos_kt"])))
            _rows.extend(rr)
        w("%s 收敛外推（+y 侧圆角，误差 ~ h²）" % tag)
        for lname in ("bend", "tors", "comb"):
            ki = richardson(hist[lname])
            if ki is None:
                w("  %-4s 点不够" % lname)
            else:
                w("  %-4s Kt∞ = %.4f" % (lname, ki))
        w("")

    # ---------------- 汇总表
    w("=" * 108)
    comb = [x for x in _rows if x.get("load") == "comb"]
    if comb:
        w("组合载荷（弯+扭）结果汇总")
        w("%-7s %5s %8s %9s %10s %10s %10s %10s"
          % ("case", "h_fil", "nodes", "DOF", "Kt_fil(+y)", "Kt_fil(-y)",
             "Kt_key(+y)", "Uy_tip"))
        w("-" * 108)
        for x in comb:
            w("%-7s %5.2f %8d %9d %10s %10s %10s %9s"
              % (x["tag"], x["h_fil"], x["nodes"], x["dof"],
                 x.get("fil_pos_kt", ""), x.get("fil_neg_kt", ""),
                 x.get("key_pos_kt", ""), x["uy"]))
        w("")

        w("叠加效应：键槽对圆角 Kt 的放大（+y 侧，键槽所在侧）")
        w("%-5s %12s %12s %10s   %12s %12s %10s"
          % ("r", "无槽 Kt(+y)", "有槽 Kt(+y)", "放大比",
             "无槽 Kt(-y)", "有槽 Kt(-y)", "对照比"))
        w("-" * 108)
        by = {(x["r"], x["kw"]): x for x in comb}
        for r in (1, 2, 3, 5):
            a, b = by.get((r, 0)), by.get((r, 1))
            if not a or not b:
                continue
            pa = a.get("fil_pos_kt", "")
            pb = b.get("fil_pos_kt", "")
            na = a.get("fil_neg_kt", "")
            nb = b.get("fil_neg_kt", "")
            r1 = "%.3f" % (float(pb) / float(pa)) if pa and pb else "—"
            r2 = "%.3f" % (float(nb) / float(na)) if na and nb else "—"
            w("%-5d %12s %12s %10s   %12s %12s %10s"
              % (r, pa, pb, r1, na, nb, r2))
        w("")
        w("判读：")
        w("  放大比 > 1  → 键槽使圆角应力升高（叠加危险）")
        w("  放大比 ≈ 1  → 两个特征独立，无叠加效应（St. Venant 预期）")
        w("  对照比应 ≈ 1 → 若 -y 侧也变了同样的量，说明是网格/整体柔度")
        w("                  效应而非局部叠加，需要更细网格复核")
        w("")

    if not _rows:
        w("!! 没有跑任何算例 —— 检查参数")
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
    _console("\n".join(_log[-60:]))
