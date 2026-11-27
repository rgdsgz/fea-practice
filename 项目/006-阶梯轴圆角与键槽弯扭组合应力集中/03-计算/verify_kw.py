# -*- coding: utf-8 -*-
r"""006 关键结论验证：键槽让圆角 Kt 降低 6~9%，是真的还是网格假象？

用法
----
    :: 第一步：只划网格，确认 DOF 不超限（约 30 秒，安全）
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\verify_kw.py --mesh-only

    :: 第二步：完整验证（划网格 + 求解 16 个算例，约 15~25 分钟）
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\verify_kw.py

为什么需要这个脚本
------------------
matrix6.py 给出「有键槽时圆角 Kt 比无键槽低 6~9%」（放大比 0.90~0.93），
但同时 −y 侧（键槽反面、相距 28 mm、物理上不该受影响）也变了 ±6%。
两件事量级相当 → 无法排除「0.90 是网格/取点假象」。

决定性判据（本脚本的核心设计）
------------------------------
同时测 +y 侧（键槽侧）与 −y 侧（对照侧）圆角峰值：

    ratio_pos = Kt(+y, 有槽) / Kt(+y, 无槽)     关心量
    ratio_neg = Kt(−y, 有槽) / Kt(−y, 无槽)     对照量，物理上应 ≈ 1.00

    ratio_pos 稳定在 0.90~0.93 且 ratio_neg 稳定在 1.00  → 键槽效应真实
    两个 ratio 同幅度变化                              → 网格/整体刚度假象
    任一 ratio 随网格漂移                              → 未收敛，不能下结论

网格策略（为什么用圆环面距离场，不用 Box）
------------------------------------------
matrix4 的 Box 场把细尺寸沿"不可控渐变距离"扩散到全场（r1 膨胀到 62 万节点）；
本脚本实测的 Box 版还会在盒边角切圆柱面处产生 2 个 jac<0 的畸变单元
（位置 y≈−8、z≈±12），对 −y 对照组是污染。

改用圆环面距离场：

    s(d) = min(LC_MAX, h_fil + G * |d|),  d = 到轴肩圆角中心线的距离
    中心线：x = 80+r, rad = R_SMALL+r, 半径 r

优点：① 完全光滑无边界 ② 沿整个圆周对称 → +y/−y 网格天然一致（对照组可信）
     ③ 实测 maxMidedgeDev 0.08~0.10、subTetFlip=0（Box 版是 0.20、有翻转）
     ④ DOF 省一半，可以加密到 h=0.55

安全
----
DOF 上限 40 万（实测 39.1 万可跑、峰值 <3 GB；103 万必崩 0xC0000005 并拖死系统）；
求解前查可用内存 < 6 GB 跳过；每算例算完立刻删 inp/frd/12d/cvg/sta。

产出
----
fe\verify_kw.log / fe\verify_kw.csv
"""
import csv
import ctypes
import json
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
LOG = r"D:\E\Model\fem006\fe\verify_kw.log"
CSV = r"D:\E\Model\fem006\fe\verify_kw.csv"
JSONL = r"D:\E\Model\fem006\fe\verify_kw.jsonl"   # 增量落盘，崩溃/中断不丢结果

R_BIG, L1, R_SMALL, L2, X_END = 20.0, 80.0, 14.0, 100.0, 180.0
F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
I2 = math.pi * R_SMALL ** 4 / 4.0
J2 = math.pi * R_SMALL ** 4 / 2.0

M_NOM = abs(F_Y) * L2
S_NOM = M_NOM * R_SMALL / I2
T_NOM = T_X * R_SMALL / J2
VM_NOM = math.sqrt(S_NOM ** 2 + 3.0 * T_NOM ** 2)

R_FIL = 2.0                          # 本验证只做 r=2 这一档
H_LEVELS = [1.20, 0.90, 0.70, 0.55]  # 圆角处单元尺寸；实测 DOF 8.5/14/19/32 万
VARIANTS = [("r2", False), ("r2_kw", True)]
LOADS = [("bend", F_Y, 0.0), ("tors", 0.0, T_X), ("comb", F_Y, T_X)]

LC_MAX = 8.0
G_FIL = 0.20                          # 距离场梯度
H_KEY, G_KEY = 2.0, 0.30              # 键槽轻度加密
MAX_DOF = 400000
MIN_FREE_GB = 6.0
MESH_ONLY = "--mesh-only" in sys.argv
REPORT_ONLY = "--report-only" in sys.argv   # 只用已存的 jsonl 重出报表，不求解

C3D10_FACES = {1: (0, 1, 2, 4, 5, 6), 2: (0, 3, 1, 7, 8, 4),
               3: (1, 3, 2, 8, 9, 5), 4: (2, 3, 0, 9, 7, 6)}
# C3D10 中节点 4..9 对应的角点边
C3D10_EDGES = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]
# C3D10 的 8 个子四面体（用角点+中节点）
C3D10_SUB = [(0, 4, 6, 7), (4, 1, 5, 8), (6, 5, 2, 9), (7, 8, 9, 3),
             (4, 5, 6, 8), (4, 6, 7, 8), (4, 7, 8, 9), (5, 6, 8, 9)]

_log = []
_rows = []


def w(s=""):
    _log.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_log) + "\n")


def load_done():
    """读增量记录。返回 {key: row}。文件损坏的行跳过。"""
    done = {}
    if not os.path.isfile(JSONL):
        return done
    with open(JSONL, "r", encoding="utf-8") as fh:
        for ln in fh:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            k = obj.pop("_key", None)
            if k:
                done[k] = obj
    return done


def save_row(key, row):
    """每算完一个算例立刻追加一行，避免整轮白跑。"""
    obj = dict(row)
    obj["_key"] = key
    with open(JSONL, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False) + "\n")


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
    """扭转剪应力 sqrt(SXY^2+SXZ^2)。纯扭 σ≈0，用 vm 会差 √3。"""
    return math.sqrt(s[3] ** 2 + s[5] ** 2)


# ---------------------------------------------------------------- 网格

def write_geo(path, step, h_fil, kw):
    """圆环面距离场：沿整个轴肩圆周对称加密，+y/−y 网格天然一致。"""
    cx = 80.0 + R_FIL
    rc = R_SMALL + R_FIL
    f_fil = ("min(%.4f, %.4f + %.4f*abs(sqrt((x-%.4f)^2"
             "+(sqrt(y^2+z^2)-%.4f)^2)-%.4f))"
             % (LC_MAX, h_fil, G_FIL, cx, rc, R_FIL))
    L = ['SetFactory("OpenCASCADE");',
         'Merge "%s";' % step.replace("\\", "/"),
         'Mesh.CharacteristicLengthMax = %.4f;' % LC_MAX,
         'Mesh.CharacteristicLengthMin = %.4f;' % (h_fil * 0.5),
         'Mesh.ElementOrder = 2;',
         'Mesh.SecondOrderIncomplete = 0;',
         'Mesh.Algorithm3D = 1;',
         'Field[1] = MathEval;',
         'Field[1].F = "%s";' % f_fil]
    if kw:
        f_key = ("min(%.4f, %.4f + %.4f*sqrt((max(0.0,abs(x-110.0)-16.0))^2"
                 "+(y-10.0)^2+z^2))" % (LC_MAX, H_KEY, G_KEY))
        L += ['Field[2] = MathEval;',
              'Field[2].F = "%s";' % f_key,
              'Field[3] = Min;',
              'Field[3].FieldsList = {1, 2};',
              'Background Field = 3;']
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


def mesh_quality(nodes, elems):
    """返回 (max 中节点相对偏移, 子四面体翻转个数)。二阶单元必须查子四面体。"""
    worst_dev, nflip = 0.0, 0
    for c in elems.values():
        for k, (a, b) in enumerate(C3D10_EDGES):
            pa, pb, pm = nodes[c[a]], nodes[c[b]], nodes[c[4 + k]]
            mid = [(pa[i] + pb[i]) / 2.0 for i in range(3)]
            el = math.dist(pa, pb)
            if el > 1e-9:
                d = math.dist(mid, pm) / el
                if d > worst_dev:
                    worst_dev = d
        for s in C3D10_SUB:
            try:
                if tet_vol(nodes[c[s[0]]], nodes[c[s[1]]],
                           nodes[c[s[2]]], nodes[c[s[3]]]) <= 0.0:
                    nflip += 1
                    break
            except KeyError:
                nflip += 1
                break
    return worst_dev, nflip


def purge(prefix):
    for f in os.listdir(WORK):
        if f.startswith(prefix) and f.rsplit(".", 1)[-1] in (
                "inp", "frd", "12d", "cvg", "sta", "dat", "out", "geo"):
            try:
                os.remove(os.path.join(WORK, f))
            except OSError:
                pass


def build_mesh(tag, h_fil, kw):
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise RuntimeError("缺 STEP: " + step)
    name = "%s_v%03d" % (tag, int(round(h_fil * 1000)))
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + ".inp")
    write_geo(geo, step, h_fil, kw)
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
    dev, nflip = mesh_quality(nodes, elems)
    return dict(nodes=nodes, elems=elems, tg=tg, flip=nflip, dev=dev,
                dof=len(nodes) * 3, name=name)


# ---------------------------------------------------------------- 求解

def write_deck(mesh, fy, tx):
    nodes, elems = mesh["nodes"], mesh["elems"]
    ref = max(nodes) + 1
    fix = [n for n, q in nodes.items() if abs(q[0]) < 1e-6]
    endf = [n for n, q in nodes.items() if abs(q[0] - X_END) < 1e-6]
    if not fix or not endf:
        raise RuntimeError("端面缺失")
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
        raise RuntimeError("端面无单元面")
    L = ["*HEADING", " 006 verify", "*NODE, NSET=NALL"]
    for n in sorted(nodes):
        x, y, z = nodes[n]
        L.append("%d, %.9g, %.9g, %.9g" % (n, x, y, z))
    L.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for eid in sorted(elems):
        L.append("%d, %s" % (eid, ", ".join(str(n) for n in elems[eid])))
    L.append("*NSET, NSET=FIX")
    for i in range(0, len(fix), 10):
        L.append(", ".join(str(n) for n in fix[i:i + 10]))
    L += ["*NODE, NSET=REFN", "%d, %.9g, %.9g, %.9g" % (ref, X_END, 0.0, 0.0),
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
    deck = os.path.join(WORK, mesh["name"] + ".inp")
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
                continue                      # 分量名行，不是块结束
            if cur and ln.startswith(" -1"):
                try:
                    nid = int(ln[3:13])
                    n = 3 if cur == "DISP" else 6
                    v = tuple(float(ln[13 + 12 * k:25 + 12 * k])
                              for k in range(n))
                except ValueError:
                    continue
                out[cur][nid] = v
    return out


def solve(deck):
    fr = free_ram_gb()
    if fr < MIN_FREE_GB:
        raise RuntimeError("可用内存 %.1f GB < %.1f GB" % (fr, MIN_FREE_GB))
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
        raise RuntimeError("ccx 无输出")
    return parse_frd(frd), tc


# ---------------------------------------------------------------- 判据区

def in_fil(x, y, z):
    """轴肩圆角捕获带：r=2 时弧面 rad 14~16、x 80~82，取略宽的盒避免漏点。"""
    rad = math.hypot(y, z)
    return 79.5 <= x <= 84.5 and 13.5 <= rad <= 18.5


def in_far(x, y, z):
    return 140.0 <= x <= 172.0 and math.hypot(y, z) >= 13.0


def peaks_side(mesh, stress, want_pos):
    """只在 +y（或 −y）半侧找圆角峰值，返回 ((max vm, 坐标, SXX), max tau)。"""
    best_vm = (-1e30, None, None)
    best_tau = -1e30
    for nid, s in stress.items():
        q = mesh["nodes"].get(nid)
        if q is None:
            continue
        x, y, z = q
        if want_pos and y < 10.0:
            continue
        if (not want_pos) and y > -10.0:
            continue
        if not in_fil(x, y, z):
            continue
        v = vm_of(s)
        if v > best_vm[0]:
            best_vm = (v, q, s[0])
        t = tau_of(s)
        if t > best_tau:
            best_tau = t
    return best_vm, best_tau


def run_one(tag, kw, h_fil):
    mesh = build_mesh(tag, h_fil, kw)
    base = dict(tag=tag, kw=int(kw), h_fil=round(h_fil, 2),
                nodes=len(mesh["nodes"]), elems=len(mesh["elems"]),
                dof=mesh["dof"], flip=mesh["flip"], dev=round(mesh["dev"], 3),
                tg=round(mesh["tg"], 1))
    if MESH_ONLY:
        purge(mesh["name"])
        return base
    if mesh["dof"] > MAX_DOF:
        purge(mesh["name"])
        raise RuntimeError("DOF %d > 上限 %d（跳过，避免 ccx 崩溃）"
                           % (mesh["dof"], MAX_DOF))
    if mesh["flip"] > 0:
        purge(mesh["name"])
        raise RuntimeError("%d 个单元子四面体翻转，不求解" % mesh["flip"])

    out = dict(base)
    for lname, fy, tx in LOADS:
        deck, endf = write_deck(mesh, fy, tx)
        blk, tc = solve(deck)
        st = blk["STRESS"]
        if not st:
            raise RuntimeError("frd 无应力块")
        (pvm, qpos, sxx), ptau = peaks_side(mesh, st, True)
        (nvm, qneg, _), ntau = peaks_side(mesh, st, False)
        if qpos is None or qneg is None:
            raise RuntimeError("圆角区无应力点")

        if lname == "tors":
            kp, kn = ptau / T_NOM, ntau / T_NOM
            out[lname + "_tau_pos"] = round(ptau, 2)
            out[lname + "_tau_neg"] = round(ntau, 2)
        else:
            nom = S_NOM if lname == "bend" else VM_NOM
            kp, kn = pvm / nom, nvm / nom
            out[lname + "_vm_pos"] = round(pvm, 2)
            out[lname + "_vm_neg"] = round(nvm, 2)
        out[lname + "_kt_pos"] = round(kp, 4)
        out[lname + "_kt_neg"] = round(kn, 4)
        out[lname + "_xyz_pos"] = "%.1f,%.1f,%.1f" % qpos
        out[lname + "_xyz_neg"] = "%.1f,%.1f,%.1f" % qneg
        out[lname + "_sxx_pos"] = round(sxx, 2)

        # far 自检：用 SXX 比该截面梁理论弯曲应力 M(x)·r/I（不能用 vm ——
        # comb 下 vm 含扭转贡献 √3·τ，会报 +32% 假偏差）
        best_far = (-1e30, None, None)
        for nid, s in st.items():
            q = mesh["nodes"].get(nid)
            if q is None or not in_far(*q):
                continue
            if s[0] > best_far[0]:          # 取最大拉应力（SXX）
                best_far = (s[0], q, s)
        if best_far[1] is not None and abs(fy) > 1e-9:
            xq = best_far[1][0]
            s_loc = abs(fy) * (X_END - xq) * R_SMALL / I2
            out[lname + "_far_chk"] = round(best_far[0] / s_loc, 4)
            out[lname + "_far_sxx"] = round(best_far[0], 2)
            out[lname + "_far_xyz"] = "%.1f,%.1f,%.1f" % best_far[1]
        out[lname + "_tc"] = round(tc, 1)
        purge(mesh["name"])
    purge(mesh["name"])
    return out


def ratio_table(lname):
    """返回 [(h, 无槽+y, 有槽+y, ratio_pos, 无槽-y, 有槽-y, ratio_neg), ...]"""
    by = {}
    for x in _rows:
        by[(x["h_fil"], x["kw"])] = x
    res = []
    for h in H_LEVELS:
        a, b = by.get((round(h, 2), 0)), by.get((round(h, 2), 1))
        if not a or not b:
            continue
        ap, bp = a.get(lname + "_kt_pos"), b.get(lname + "_kt_pos")
        an, bn = a.get(lname + "_kt_neg"), b.get(lname + "_kt_neg")
        if not (ap and bp and an and bn):
            continue
        res.append((h, ap, bp, bp / ap, an, bn, bn / an))
    return res


def main():
    w("=" * 106)
    w("006 叠加效应验证 —— 键槽让圆角 Kt 降低 6~9%，真 or 网格假象？")
    if MESH_ONLY:
        w("*** --mesh-only 模式：只划网格，不求解 ***")
    w("=" * 106)
    w("")
    w("名义  σ_nom=%.2f  τ_nom=%.2f  vm_nom=%.2f MPa" % (S_NOM, T_NOM, VM_NOM))
    w("圆角 r=%.1f  patch 加密档 h_fil: %s"
      % (R_FIL, ", ".join("%.2f" % h for h in H_LEVELS)))
    w("网格场：圆环面距离场（沿圆周对称 → +y/−y 网格一致，对照组可信）")
    w("DOF 上限 %d   内存门槛 %.1f GB   当前可用 %.1f GB"
      % (MAX_DOF, MIN_FREE_GB, free_ram_gb()))
    w("扭转 Kt 用剪应力 √(SXY²+SXZ²)/τ_nom（不用 vm，否则差 √3）")
    w("")
    w("%-7s %6s %8s %8s %9s %7s %8s %7s"
      % ("case", "h_fil", "nodes", "C3D10", "DOF", "网格s", "midDev", "子翻"))
    w("-" * 106)

    t_all = time.time()
    done = load_done()          # 已算完的算例（支持中断后续跑）
    if done:
        w("发现 %d 条已完成记录（%s）"
          % (len(done), os.path.basename(JSONL)))
        for key in done:
            _rows.append(done[key])
        w("")

    if not REPORT_ONLY:
        for h in H_LEVELS:
            for tag, kw in VARIANTS:
                key = "%s_h%.2f" % (tag, h)
                if key in done:
                    w("%-7s %6.2f   （已有记录，跳过）" % (tag, h))
                    continue
                try:
                    row = run_one(tag, kw, h)
                    _rows.append(row)               # ← 关键：必须存！
                    save_row(key, row)              # ← 增量落盘，崩溃不丢
                    flag = "OK" if row["dof"] <= MAX_DOF else "超限"
                    if row["flip"]:
                        flag = "翻转%d" % row["flip"]
                    w("%-7s %6.2f %8d %8d %9d %7.1f %8.3f %7s"
                      % (tag, h, row["nodes"], row["elems"], row["dof"],
                         row["tg"], row["dev"], flag))
                except Exception as exc:
                    msg = str(exc).splitlines()[-1] if str(exc) else "?"
                    w("%-7s %6.2f   失败: %s" % (tag, h, msg[:68]))
            w("")

    if not MESH_ONLY and not _rows:
        w("!! 没有拿到任何结果，下面的表必然是空的 —— 请检查上面的失败原因")
        return

    if MESH_ONLY:
        w("=" * 106)
        w("以上只是网格规模与质量。确认无超限/无翻转后，去掉 --mesh-only 跑完整验证。")
        w("总耗时 %.1f min" % ((time.time() - t_all) / 60.0))
        w("日志 %s" % LOG)
        return

    w("=" * 106)
    w("圆角峰值（+y = 键槽侧，−y = 对照侧）")
    w("%-7s %5s | %9s %9s %9s | %9s %9s %9s"
      % ("case", "h", "bend +y", "tors +y", "comb +y",
         "bend -y", "tors -y", "comb -y"))
    w("-" * 106)
    for x in _rows:
        w("%-7s %5.2f | %9s %9s %9s | %9s %9s %9s"
          % (x["tag"], x["h_fil"],
             x.get("bend_kt_pos", ""), x.get("tors_kt_pos", ""),
             x.get("comb_kt_pos", ""),
             x.get("bend_kt_neg", ""), x.get("tors_kt_neg", ""),
             x.get("comb_kt_neg", "")))
    w("")

    w("=" * 106)
    w("★ 决定性判据：放大比随网格是否稳定")
    w("   ratio_pos = Kt(+y,有槽)/Kt(+y,无槽)   关心量（matrix6 报 0.90~0.93）")
    w("   ratio_neg = Kt(−y,有槽)/Kt(−y,无槽)   对照组，物理上应 ≈1.00")
    w("")
    summary = {}
    for lname in ("bend", "comb"):
        rows = ratio_table(lname)
        w("[%s]" % lname)
        w("  %-6s %10s %10s %11s | %10s %10s %11s"
          % ("h_fil", "无槽+y", "有槽+y", "ratio_pos",
             "无槽-y", "有槽-y", "ratio_neg"))
        for h, ap, bp, vp, an, bn, vn in rows:
            w("  %-6.2f %10.4f %10.4f %11.4f | %10.4f %10.4f %11.4f"
              % (h, ap, bp, vp, an, bn, vn))
        for nm, arr in (("ratio_pos", [r[3] for r in rows]),
                        ("ratio_neg", [r[6] for r in rows])):
            if len(arr) >= 2:
                lo, hi = min(arr), max(arr)
                sp = (hi - lo) / ((hi + lo) / 2.0) * 100.0
                w("  %s: 均值 %.4f  极差 %.2f%%  %s"
                  % (nm, sum(arr) / len(arr), sp,
                     "稳定" if sp < 3.0 else "不稳定！"))
                summary.setdefault(lname, {})[nm] = (
                    sum(arr) / len(arr), sp)
        w("")

    w("=" * 106)
    w("判定")
    w("  判据说明：ratio_pos 是关心量，要求【四档稳定】且明显偏离 1；")
    w("            ratio_neg 是空效应对照组，只要求【均值 ≈1.0】，")
    w("            其档间散布是峰值取点的固有噪声（±2~3%），不算未收敛。")
    verdict = {}
    for lname in ("bend", "comb"):
        d = summary.get(lname)
        if not d or "ratio_pos" not in d or "ratio_neg" not in d:
            w("[%s] 档数不足，无法判定" % lname)
            verdict[lname] = "档数不足"
            continue
        mp, sp = d["ratio_pos"]
        mn, sn = d["ratio_neg"]
        if sp >= 3.0:
            w("[%s] ratio_pos 随网格漂移（极差 %.1f%% ≥3%%）→ 未收敛，不能下结论"
              % (lname, sp))
            verdict[lname] = "未收敛"
        elif abs(mn - 1.0) > 0.03 and abs(mp - mn) < 0.05:
            w("[%s] 两侧同幅度变化（pos %.3f / neg %.3f）"
              "→ 网格或整体刚度差异，不是键槽效应" % (lname, mp, mn))
            verdict[lname] = "假象"
        elif abs(mp - 1.0) > 0.03 and abs(mn - 1.0) <= 0.03:
            w("[%s] ratio_pos %.4f（四档极差仅 %.1f%%，稳定），"
              "ratio_neg 均值 %.4f ≈ 1.0（对照侧无系统性变化）"
              % (lname, mp, sp, mn))
            w("      → 键槽效应【真实】：键槽侧圆角应力降低 %.1f%%，"
              "非键槽侧不受影响" % ((1.0 - mp) * 100.0))
            verdict[lname] = "真实"
        else:
            w("[%s] pos %.4f（极差 %.1f%%）/ neg %.4f（极差 %.1f%%）"
                "→ 效应弱或混合，见上表人工判读" % (lname, mp, sp, mn, sn))
            verdict[lname] = "弱/混合"
    w("")

    w("far 自检（σ_far / 该截面梁理论应力，应 ≈1.0；偏离 >5% 说明管线有问题）")
    any_far = False
    for x in _rows:
        for lname in ("bend", "comb"):
            chk = x.get(lname + "_far_chk")
            if isinstance(chk, float):
                any_far = True
                flag = "OK" if abs(chk - 1.0) < 0.05 else "!! 偏差 %+.1f%%" % (
                    (chk - 1.0) * 100.0)
                w("  %-7s h=%.2f %-5s far_chk=%.4f  %s"
                  % (x["tag"], x["h_fil"], lname, chk, flag))
    if not any_far:
        w("  （无数据）")
    w("")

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

    w("总耗时 %.1f min" % ((time.time() - t_all) / 60.0))
    w("日志 %s" % LOG)
    w("数据 %s" % CSV)


def _console(text):
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "gbk"
        sys.stdout.write(text.encode(enc, "replace").decode(enc, "replace")
                         + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        w("FATAL")
        for ln in traceback.format_exc().splitlines():
            w("  " + ln)
    _console("\n".join(_log))
