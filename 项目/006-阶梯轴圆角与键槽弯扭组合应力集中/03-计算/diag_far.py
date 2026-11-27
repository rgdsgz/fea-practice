# -*- coding: utf-8 -*-
r"""006 诊断：为什么 r2_kw 的远端应力比梁理论低 9%？

用法
----
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\diag_far.py

背景
----
verify_kw.py 的 far 自检发现：
    r2     （无键槽）far_chk = 1.00 ~ 1.02   ← 与梁理论吻合
    r2_kw  （有键槽）far_chk = 0.89 ~ 0.95   ← 偏低 5~11%

远端区取 x=140~172，而键槽到 x=130 就结束了，那里是完整圆截面。
弯矩 M(x)=F(180−x) 由静力平衡唯一确定，理论上不该差 9%。

两个候选原因（本脚本要区分开）
------------------------------
  A. 真实物理：键槽是"应力释放槽"，Saint-Venant 衰减区内的 3D 效应
     → 加密网格后 far_chk 稳定在 0.91 左右（不回升）
  B. 采样假象：远端用 LC_MAX=8 mm 太粗，节点没落在 z=0 的真峰值点上
     → 加密网格后 far_chk 单调回升到 1.00

判据旁证：若远端峰值坐标偏离 (x, 14, 0)，说明是"最近节点"而非真峰值。

做法
----
1. 对 r2 与 r2_kw 用**均匀网格**（不加圆角场，只看远端）LC_MAX = 8 / 5.5 / 4，
   各跑一次纯弯。
2. 报 far_chk，并给出峰值坐标（看是否在 z=0）。
3. 额外：在 x=145 截面沿圆周采样 SXX 角度分布，直接看峰值在哪、有多高。

安全：DOF 上限 26 万；内存 < 5 GB 跳过；算完删大文件。
产出：fe\diag_far.log
"""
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
LOG = r"D:\E\Model\fem006\fe\diag_far.log"

R_SMALL, X_END = 14.0, 180.0
F_Y = -2500.0
E, NU = 210000.0, 0.3
I2 = math.pi * R_SMALL ** 4 / 4.0
M_NOM = abs(F_Y) * 100.0
S_NOM = M_NOM * R_SMALL / I2

LC_LEVELS = [8.0, 5.5, 4.0]
VARIANTS = [("r2", False), ("r2_kw", True)]
MAX_DOF = 260000
MIN_FREE_GB = 5.0
PROBE_X = 145.0          # 沿圆周采样截面

C3D10_FACES = {1: (0, 1, 2, 4, 5, 6), 2: (0, 3, 1, 7, 8, 4),
               3: (1, 3, 2, 8, 9, 5), 4: (2, 3, 0, 9, 7, 6)}

_log = []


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


def write_geo(path, step, lc):
    """均匀网格，不加任何场 —— 只看远端，排除场的影响。"""
    L = ['SetFactory("OpenCASCADE");',
         'Merge "%s";' % step.replace("\\", "/"),
         'Mesh.CharacteristicLengthMax = %.4f;' % lc,
         'Mesh.CharacteristicLengthMin = %.4f;' % (lc * 0.3),
         'Mesh.ElementOrder = 2;',
         'Mesh.SecondOrderIncomplete = 0;',
         'Mesh.Algorithm3D = 1;',
         'Physical Volume("SOLID") = {1};']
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
        if f.startswith(prefix) and f.rsplit(".", 1)[-1] in (
                "inp", "frd", "12d", "cvg", "sta", "dat", "out", "geo"):
            try:
                os.remove(os.path.join(WORK, f))
            except OSError:
                pass


def build_mesh(tag, lc):
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise RuntimeError("缺 STEP: " + step)
    name = "df_%s_lc%02d" % (tag, int(round(lc * 10)))
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + ".inp")
    write_geo(geo, step, lc)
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
    nflip = 0
    for c in elems.values():
        try:
            if tet_vol(nodes[c[0]], nodes[c[1]], nodes[c[2]],
                       nodes[c[3]]) <= 0.0:
                nflip += 1
        except KeyError:
            nflip += 1
    return dict(nodes=nodes, elems=elems, tg=tg, flip=nflip,
                dof=len(nodes) * 3, name=name)


def write_deck(mesh):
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
    L = ["*HEADING", " 006 diag_far", "*NODE, NSET=NALL"]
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
          "*STEP", "*STATIC", "*BOUNDARY", "FIX, 1, 3",
          "*CLOAD", "%d, 2, %.6g" % (ref, F_Y),
          "*NODE FILE", "U", "*EL FILE", "S", "*END STEP"]
    deck = os.path.join(WORK, mesh["name"] + ".inp")
    with open(deck, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    return deck


def parse_frd_stress(path):
    out = {}
    cur = False
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            if ln.startswith(" -4"):
                cur = "STRESS" in ln.upper()
                continue
            if ln.startswith(" -3"):
                cur = False
                continue
            if ln.startswith(" -5"):
                continue
            if cur and ln.startswith(" -1"):
                try:
                    nid = int(ln[3:13])
                    v = tuple(float(ln[13 + 12 * k:25 + 12 * k])
                              for k in range(6))
                except ValueError:
                    continue
                out[nid] = v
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
    return parse_frd_stress(frd), tc


def in_far(x, y, z):
    return 140.0 <= x <= 172.0 and math.hypot(y, z) >= 13.0


def run_one(tag, lc):
    mesh = build_mesh(tag, lc)
    if mesh["dof"] > MAX_DOF:
        purge(mesh["name"])
        raise RuntimeError("DOF %d > %d" % (mesh["dof"], MAX_DOF))
    if mesh["flip"]:
        purge(mesh["name"])
        raise RuntimeError("翻转 %d" % mesh["flip"])
    deck = write_deck(mesh)
    st, tc = solve(deck)

    # far 区峰值
    best = (-1e30, None)
    for nid, s in st.items():
        q = mesh["nodes"].get(nid)
        if q is None or not in_far(*q):
            continue
        if s[0] > best[0]:
            best = (s[0], q)
    if best[1] is None:
        purge(mesh["name"])
        raise RuntimeError("far 区无点")
    xq, yq, zq = best[1]
    s_loc = abs(F_Y) * (X_END - xq) * R_SMALL / I2
    chk = best[0] / s_loc

    # x=PROBE_X 截面的圆周分布（看峰值是否在 z=0）
    ring = []
    for nid, s in st.items():
        q = mesh["nodes"].get(nid)
        if q is None:
            continue
        x, y, z = q
        if abs(x - PROBE_X) > 1.2:
            continue
        rad = math.hypot(y, z)
        if rad < R_SMALL - 0.8:
            continue
        th = math.degrees(math.atan2(z, y))
        ring.append((th, s[0], y, z))
    ring.sort()
    peak_ring = max(ring, key=lambda t: t[1]) if ring else None
    s_theory_probe = abs(F_Y) * (X_END - PROBE_X) * R_SMALL / I2

    out = dict(tag=tag, lc=lc, nodes=len(mesh["nodes"]),
               dof=mesh["dof"], tc=round(tc, 1),
               far_sxx=round(best[0], 2),
               far_xyz="%.1f,%.1f,%.1f" % best[1],
               far_chk=round(chk, 4),
               n_ring=len(ring))
    if peak_ring:
        out["ring_th"] = round(peak_ring[0], 1)
        out["ring_sxx"] = round(peak_ring[1], 2)
        out["ring_chk"] = round(peak_ring[1] / s_theory_probe, 4)
    purge(mesh["name"])
    return out, ring


def main():
    w("=" * 100)
    w("006 诊断：r2_kw 远端应力偏低 9% —— 真实物理 还是 采样假象？")
    w("=" * 100)
    w("")
    w("远端区 x=140~172（键槽到 x=130 结束，该处是完整圆截面）")
    w("梁理论 σ(x) = F(180−x)·r/I，σ_nom(x=80)=%.2f MPa" % S_NOM)
    w("均匀网格（不加圆角场），LC_MAX = %s"
      % ", ".join("%.1f" % l for l in LC_LEVELS))
    w("DOF 上限 %d   当前可用 %.1f GB" % (MAX_DOF, free_ram_gb()))
    w("")
    w("判读：")
    w("  far_chk 随加密【回升到 1.0】→ 采样假象（原远端网格太粗，节点没落在峰值点）")
    w("  far_chk 随加密【稳定在 0.9 附近】→ 真实物理（键槽的 Saint-Venant 效应）")
    w("  ring_th 偏离 0° → 远端峰值不在 z=0，佐证是最近节点而非真峰值")
    w("")
    w("%-7s %5s %8s %8s %9s %16s %8s | %7s %9s %8s"
      % ("case", "lc", "nodes", "DOF", "far_SXX", "far 坐标", "far_chk",
         "环峰θ", "环峰SXX", "环chk"))
    w("-" * 100)

    t_all = time.time()
    results = []
    rings = {}
    for lc in LC_LEVELS:
        for tag, kw in VARIANTS:
            try:
                row, ring = run_one(tag, lc)
                results.append(row)
                rings[(tag, lc)] = ring
                w("%-7s %5.1f %8d %8d %9.2f %16s %8.4f | %7s %9s %8s"
                  % (tag, lc, row["nodes"], row["dof"], row["far_sxx"],
                     row["far_xyz"], row["far_chk"],
                     row.get("ring_th", ""), row.get("ring_sxx", ""),
                     row.get("ring_chk", "")))
            except Exception as exc:
                msg = str(exc).splitlines()[-1] if str(exc) else "?"
                w("%-7s %5.1f   失败: %s" % (tag, lc, msg[:66]))
        w("")

    w("=" * 100)
    w("趋势判定")
    for tag, _ in VARIANTS:
        arr = [(r["lc"], r["far_chk"]) for r in results if r["tag"] == tag]
        if len(arr) < 2:
            continue
        arr.sort(reverse=True)          # 粗 → 细
        w("  %-7s far_chk: %s" % (tag, "  →  ".join(
            "lc=%.1f:%.4f" % (l, c) for l, c in arr)))
        first, last = arr[0][1], arr[-1][1]
        if last - first > 0.02:
            w("          → 加密后明显回升（%+.1f%%）→ 采样假象" %
              ((last - first) * 100.0))
        elif abs(last - 1.0) > 0.05:
            w("          → 加密后仍偏离 1.0（%.4f）→ 真实物理效应" % last)
        else:
            w("          → 与梁理论吻合")
    w("")

    # 圆周分布（最细档）
    lc_fine = LC_LEVELS[-1]
    for tag, _ in VARIANTS:
        ring = rings.get((tag, lc_fine))
        if not ring:
            continue
        s_th = abs(F_Y) * (X_END - PROBE_X) * R_SMALL / I2
        w("x=%.0f 截面圆周 SXX 分布（%s，lc=%.1f，理论峰值 %.2f MPa）"
          % (PROBE_X, tag, lc_fine, s_th))
        w("   %-8s %10s %10s" % ("θ(°)", "SXX", "SXX/理论"))
        for th, sxx, y, z in ring:
            if abs(th) > 60 and abs(abs(th) - 180) > 60:
                continue
            w("   %8.1f %10.2f %10.4f" % (th, sxx, sxx / s_th))
        w("")

    w("总耗时 %.1f min" % ((time.time() - t_all) / 60.0))
    w("日志 %s" % LOG)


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
