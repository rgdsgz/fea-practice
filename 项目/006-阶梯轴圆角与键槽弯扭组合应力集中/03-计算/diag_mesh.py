# -*- coding: utf-8 -*-
r"""006 网格质量诊断：找出 h=0.9 崩溃的原因，并对比 4 种加密策略。

用法：
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\diag_mesh.py

只划网格，不跑 ccx（所以不会再弹崩溃框），约 1 分钟。

背景：kconv.py 里 h_fil=1.20 三个载荷全部算通，h_fil=0.90 时 ccx 直接
      0xC0000005 崩溃。节点只多 3.7%，不是规模问题 → 怀疑窄加密窗
      （x78~84, y11~18.5, |z|<=7）切穿圆柱面，尺寸从 0.9 突跳到 8，
      Delaunay 产生退化/翻转的 C3D10。

本脚本对 4 种策略在同一 h_fil=0.90 下划网格，统计：
    - 节点/单元数
    - 体积 <= 0 的单元（翻转）
    - |V| < 1e-6 的单元（退化薄片）
    - 最小边长
    - 中节点偏离棱中点的最大距离（二阶单元质量）
并打印最差的 5 个单元坐标，用于定位。

产出：fe\diag_mesh.log
"""
import math
import os
import subprocess
import time

GMSH = r"F:\FreeCAD\bin\gmsh.exe"
GEO_DIR = r"D:\E\Model\fem006\fe\geo"
WORK = r"D:\E\Model\fem006\fe\work"
LOG = r"D:\E\Model\fem006\fe\diag_mesh.log"

H_FIL = 0.90
LC_MAX = 8.0
R_SMALL = 14.0

C3D10_FACES = {1: (0, 1, 2, 4, 5, 6), 2: (0, 3, 1, 7, 8, 4),
               3: (1, 3, 2, 8, 9, 5), 4: (2, 3, 0, 9, 7, 6)}

# C3D10 节点顺序（Gmsh/CalculiX 一致）：
#   0-3 角点, 4:0-1 5:1-2 6:2-0 7:0-3 8:1-3 9:2-3
EDGES = [(0, 1, 4), (1, 2, 5), (2, 0, 6),
         (0, 3, 7), (1, 3, 8), (2, 3, 9)]

_log = []


def w(s=""):
    _log.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_log) + "\n")


def geo_header(step, algo):
    return [
        'SetFactory("OpenCASCADE");',
        'Merge "%s";' % step.replace("\\", "/"),
        'Mesh.CharacteristicLengthMax = %.4f;' % LC_MAX,
        'Mesh.CharacteristicLengthMin = %.4f;' % (H_FIL * 0.4),
        'Mesh.ElementOrder = 2;',
        'Mesh.SecondOrderIncomplete = 0;',
        'Mesh.Algorithm3D = %d;' % algo,
    ]


def geo_A(step):
    """A：当前策略 —— 窄窗 x78~84 y11~18.5 |z|<=7，Delaunay"""
    x0, x1, y0, y1, z0, z1 = 78.0, 84.0, 11.0, 18.5, -7.0, 7.0
    t0, t1 = 74.0, 90.0
    v_out = min(2.5, max(1.2, H_FIL * 3.0))
    return geo_header(step, 1) + [
        'Field[1] = Box;',
        'Field[1].VIn = %.4f;' % H_FIL,
        'Field[1].VOut = %.4f;' % v_out,
        'Field[1].XMin = %.4f; Field[1].XMax = %.4f;' % (x0, x1),
        'Field[1].YMin = %.4f; Field[1].YMax = %.4f;' % (y0, y1),
        'Field[1].ZMin = %.4f; Field[1].ZMax = %.4f;' % (z0, z1),
        'Field[2] = Box;',
        'Field[2].VIn = %.4f;' % v_out,
        'Field[2].VOut = %.4f;' % LC_MAX,
        'Field[2].XMin = %.4f; Field[2].XMax = %.4f;' % (t0, t1),
        'Field[2].YMin = -22.0; Field[2].YMax = 22.0;',
        'Field[2].ZMin = -22.0; Field[2].ZMax = 22.0;',
        'Field[3] = Min;',
        'Field[3].FieldsList = {1, 2};',
        'Background Field = 3;',
        'Physical Volume("SOLID") = {1};',
    ]


def geo_B(step):
    """B：同 A，但换 Frontal-Delaunay（Algorithm3D=4）"""
    L = geo_A(step)
    for i, s in enumerate(L):
        if s.startswith("Mesh.Algorithm3D"):
            L[i] = "Mesh.Algorithm3D = 4;"
    return L


def geo_C(step):
    """C：加密窗放大到整圈（只沿 x 分段），消除径向切面"""
    v_out = min(2.5, max(1.2, H_FIL * 3.0))
    return geo_header(step, 1) + [
        'Field[1] = Box;',
        'Field[1].VIn = %.4f;' % H_FIL,
        'Field[1].VOut = %.4f;' % v_out,
        'Field[1].XMin = 78.0; Field[1].XMax = 84.0;',
        'Field[1].YMin = -22.0; Field[1].YMax = 22.0;',
        'Field[1].ZMin = -22.0; Field[1].ZMax = 22.0;',
        'Field[2] = Box;',
        'Field[2].VIn = %.4f;' % v_out,
        'Field[2].VOut = %.4f;' % LC_MAX,
        'Field[2].XMin = 72.0; Field[2].XMax = 92.0;',
        'Field[2].YMin = -22.0; Field[2].YMax = 22.0;',
        'Field[2].ZMin = -22.0; Field[2].ZMax = 22.0;',
        'Field[3] = Min;',
        'Field[3].FieldsList = {1, 2};',
        'Background Field = 3;',
        'Physical Volume("SOLID") = {1};',
    ]


def geo_D(step):
    """D：三层嵌套（0.9 → 2.0 → 8），逐级过渡，无陡跳"""
    return geo_header(step, 1) + [
        'Field[1] = Box;',
        'Field[1].VIn = %.4f;' % H_FIL,
        'Field[1].VOut = 2.0;',
        'Field[1].XMin = 78.0; Field[1].XMax = 84.0;',
        'Field[1].YMin = 11.0; Field[1].YMax = 18.5;',
        'Field[1].ZMin = -7.0; Field[1].ZMax = 7.0;',
        'Field[2] = Box;',
        'Field[2].VIn = 2.0;',
        'Field[2].VOut = 4.0;',
        'Field[2].XMin = 74.0; Field[2].XMax = 90.0;',
        'Field[2].YMin = -22.0; Field[2].YMax = 22.0;',
        'Field[2].ZMin = -22.0; Field[2].ZMax = 22.0;',
        'Field[3] = Box;',
        'Field[3].VIn = 4.0;',
        'Field[3].VOut = %.4f;' % LC_MAX,
        'Field[3].XMin = 60.0; Field[3].XMax = 110.0;',
        'Field[3].YMin = -22.0; Field[3].YMax = 22.0;',
        'Field[3].ZMin = -22.0; Field[3].ZMax = 22.0;',
        'Field[4] = Min;',
        'Field[4].FieldsList = {1, 2, 3};',
        'Background Field = 4;',
        'Physical Volume("SOLID") = {1};',
    ]


STRATS = [("A", "窄窗+Delaunay(当前)", geo_A),
          ("B", "窄窗+Frontal-Delaunay", geo_B),
          ("C", "整圈加密", geo_C),
          ("D", "三层嵌套过渡", geo_D)]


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
    det = (ax * (by * cz - bz * cy)
           - ay * (bx * cz - bz * cx)
           + az * (bx * cy - by * cx))
    return det / 6.0


def dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2
                     + (a[2] - b[2]) ** 2)


def quality(nodes, elems):
    neg, degen, worst = 0, 0, []
    min_edge = 1e30
    max_mid_dev = 0.0
    for eid, c in elems.items():
        if len(c) != 10:
            continue
        try:
            p = [nodes[n] for n in c]
        except KeyError:
            continue
        v = tet_vol(p[0], p[1], p[2], p[3])
        if v <= 0.0:
            neg += 1
        elif v < 1e-6:
            degen += 1
        for a, b, m in EDGES:
            le = dist(p[a], p[b])
            if le < min_edge:
                min_edge = le
            mid = ((p[a][0] + p[b][0]) / 2.0,
                   (p[a][1] + p[b][1]) / 2.0,
                   (p[a][2] + p[b][2]) / 2.0)
            d = dist(mid, p[m])
            if d > max_mid_dev:
                max_mid_dev = d
        if v <= 1e-6:
            worst.append((v, eid, p[0]))
    worst.sort(key=lambda t: t[0])
    return neg, degen, min_edge, max_mid_dev, worst[:5]


def main():
    step = os.path.join(GEO_DIR, "r2.step")
    if not os.path.isfile(step):
        raise SystemExit("缺 STEP: " + step)

    w("=" * 96)
    w("006 网格质量诊断   h_fil=%.2f   lc_max=%.1f" % (H_FIL, LC_MAX))
    w("=" * 96)
    w("")
    w("%-3s %-24s %8s %8s %6s %6s %10s %10s"
      % ("#", "策略", "nodes", "C3D10", "翻转", "退化", "最小边长", "中节点偏移"))
    w("-" * 96)

    results = {}
    for key, desc, fn in STRATS:
        geo = os.path.join(WORK, "diag_%s.geo" % key)
        mi = os.path.join(WORK, "diag_%s.inp" % key)
        with open(geo, "w", encoding="utf-8") as fh:
            fh.write("\n".join(fn(step)) + "\n")
        t0 = time.time()
        p = subprocess.run([GMSH, os.path.basename(geo), "-3", "-format",
                            "inp", "-o", os.path.basename(mi), "-v", "2"],
                           cwd=WORK, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        tg = time.time() - t0
        if p.returncode != 0 or not os.path.isfile(mi):
            tail = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()
            w("%-3s %-24s  网格失败: %s"
              % (key, desc, tail[-1][:50] if tail else "?"))
            continue
        nodes, elems = parse_inp(mi)
        e10 = {e: c for e, c in elems.items() if len(c) == 10}
        neg, degen, min_edge, max_mid, worst = quality(nodes, e10)
        results[key] = dict(nodes=len(nodes), elems=len(e10), neg=neg,
                            degen=degen, min_edge=min_edge,
                            max_mid=max_mid, worst=worst, tg=tg)
        w("%-3s %-24s %8d %8d %6d %6d %10.4f %10.4f   (%.1fs)"
          % (key, desc, len(nodes), len(e10), neg, degen, min_edge,
             max_mid, tg))
    w("")

    for key in ("A", "B", "C", "D"):
        r = results.get(key)
        if not r or not r["worst"]:
            continue
        w("%s 最差单元（按体积）:" % key)
        for v, eid, p0 in r["worst"]:
            w("    V=%+.3e  单元 %d  角点 (%.2f, %.2f, %.2f)"
              % (v, eid, p0[0], p0[1], p0[2]))
        w("")

    w("=" * 96)
    w("判读：")
    w("  翻转 > 0        → ccx 必崩（负雅可比），该策略直接弃用")
    w("  退化 > 0        → 薄片单元，ccx 可能崩或给出错误应力")
    w("  最小边长 < 0.05 → 尺寸场失控，有零长边")
    w("  中节点偏移 > 0.1×边长 → 二阶单元形状差，应力不准")
    w("")
    w("  预期：A 有问题（这是当前崩溃的策略），找一个翻转=0 且退化=0 的替代。")
    w("")
    good = [k for k in ("A", "B", "C", "D")
            if results.get(k) and results[k]["neg"] == 0
            and results[k]["degen"] == 0]
    if good:
        best = min(good, key=lambda k: results[k]["nodes"])
        w("  结论：可用策略 = %s（节点最少且质量干净，%d 节点）"
          % (" / ".join(good), results[best]["nodes"]))
    else:
        w("  结论：4 种策略都不干净 —— 需要改用距离场或换加密思路。")


def _console(text):
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "gbk"
        sys.stdout.write(text.encode(enc, "replace").decode(enc, "replace") + "\n")


if __name__ == "__main__":
    main()
    _console("\n".join(_log))
