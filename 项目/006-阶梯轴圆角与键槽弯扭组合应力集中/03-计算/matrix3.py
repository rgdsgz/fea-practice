# -*- coding: utf-8 -*-
r"""006 正式算例矩阵：4 档圆角 × 有/无键槽 = 8 几何，弯扭组合载荷。

用法：
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix3.py
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix3.py r2
    F:\FreeCAD\bin\python.exe D:\E\Model\fem006\fe\matrix3.py r2_kw

设计依据（kconv.py 实测，见 kconv.log）：
    r=2 圆角，Richardson 外推收敛值
        Kt_bend = 1.92 ± 0.03   （Peterson 弯 ~1.9-2.0）
        Kt_tors = 1.44 ± 0.02   （Peterson 扭 ~1.4-1.5）
        Kt_vm   = 1.78 ± 0.02
    说明「+y 侧局部加密 + C3D10 + *DISTRIBUTING 1,6」这套管线可信。

内存安全（本机 15.7 GB，实测）：
    h=1.2 → 75k 节点 22.7 万 DOF  ✅ 30 s
    h=0.9 → 78k 节点 23.5 万 DOF  ✅ 30 s
    h=0.7 → 130k 节点 39.1 万 DOF ✅ 60 s
    h=0.5 → 344k 节点 103 万 DOF  ❌ ccx 崩溃（0xC0000005）
    h=0.4 → 655k 节点 196 万 DOF  ❌ 崩溃
    本脚本硬上限 MAX_DOF = 360000，超了直接跳过不划网格；
    每次求解前检查可用内存 < 6 GB 也跳过。算完立刻删大文件。

产出：
    fe\matrix3.log   人读日志（实时覆盖写）
    fe\matrix3.csv   数据表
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
LOG = r"D:\E\Model\fem006\fe\matrix3.log"
CSV = r"D:\E\Model\fem006\fe\matrix3.csv"

R_BIG, L1, R_SMALL, L2, X_END = 20.0, 80.0, 14.0, 100.0, 180.0
F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
I2 = math.pi * R_SMALL ** 4 / 4.0
J2 = math.pi * R_SMALL ** 4 / 2.0

M_NOM = abs(F_Y) * L2
S_NOM = M_NOM * R_SMALL / I2
T_NOM = T_X * R_SMALL / J2
VM_NOM = math.sqrt(S_NOM ** 2 + 3.0 * T_NOM ** 2)

# 键槽中部（x=110）局部名义应力，用于键槽区 Kt
M_KEY = abs(F_Y) * (X_END - 110.0)
S_NOM_KEY = M_KEY * R_SMALL / I2
VM_NOM_KEY = math.sqrt(S_NOM_KEY ** 2 + 3.0 * T_NOM ** 2)

VARIANTS = [(r, kw) for r in (1, 2, 3, 5) for kw in (False, True)]

LC_MAX = 8.0
MAX_DOF = 360000          # 超过就跳过（实测 39.1 万 DOF 可跑，103 万崩）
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


# ---------------------------------------------------------------- 网格

def patch_of(r):
    """加密窗随 r 缩放。凸圆角面从 (80, 14+r) 到 (80+r, 14)，圆心 (80+r, 14+r)。
    r=2 时实测峰值在 (81.6, 14.0)，即圆角靠小直径一侧的切点附近。"""
    return (80.0 - 1.0, 80.0 + r + 2.0,
            R_SMALL - 1.0, R_SMALL + r + 2.0,
            -7.0, 7.0)


def h_fil_of(r):
    """圆角上约 4~6 个单元。r=1→0.55, r=2→1.0, r=3→1.2, r=5→1.2"""
    return min(max(r / 2.0, 0.55), 1.20)


def write_geo(path, step, r, h_fil):
    x0, x1, y0, y1, z0, z1 = patch_of(r)
    v_out = min(2.5, max(1.2, h_fil * 3.0))
    L = [
        'SetFactory("OpenCASCADE");',
        'Merge "%s";' % step.replace("\\", "/"),
        'Mesh.CharacteristicLengthMax = %.4f;' % LC_MAX,
        'Mesh.CharacteristicLengthMin = %.4f;' % (h_fil * 0.5),
        'Mesh.ElementOrder = 2;',
        'Mesh.SecondOrderIncomplete = 0;',
        'Mesh.Algorithm3D = 1;',
        'Field[1] = Box;',
        'Field[1].VIn = %.4f;' % h_fil,
        'Field[1].VOut = %.4f;' % v_out,
        'Field[1].XMin = %.4f; Field[1].XMax = %.4f;' % (x0, x1),
        'Field[1].YMin = %.4f; Field[1].YMax = %.4f;' % (y0, y1),
        'Field[1].ZMin = %.4f; Field[1].ZMax = %.4f;' % (z0, z1),
        'Field[2] = Box;',
        'Field[2].VIn = %.4f;' % v_out,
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
    """删掉某算例的大文件（inp/frd/12d/cvg/sta/dat），只留 log/csv。"""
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
        raise RuntimeError("网格太大 %d 节点 / %d DOF > 上限 %d，跳过以免 ccx 崩溃"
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
                tg=tg, name=name, dof=dof, geo=geo, mi=mi)


def write_deck(mesh, tag):
    nodes, elems = mesh["nodes"], mesh["elems"]
    ref = max(nodes) + 1
    L = ["*HEADING", " 006 %s" % tag, "*NODE, NSET=NALL"]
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
          "*STEP", "*STATIC", "*BOUNDARY", "FIX, 1, 3", "*CLOAD",
          "%d, 2, %.6g" % (ref, F_Y),
          "%d, 4, %.6g" % (ref, T_X),
          "*NODE FILE", "U", "*EL FILE", "S", "*END STEP"]
    deck = os.path.join(WORK, tag + ".inp")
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


def classify(r, kw):
    """返回判定函数与区域名。"""
    x0, x1, y0, y1, z0, z1 = patch_of(r)

    def fil(x, y, z):
        rad = math.hypot(y, z)
        return (80.0 - 1.0 <= x <= 80.0 + r + 2.0
                and R_SMALL - 1.0 <= rad <= R_SMALL + r + 2.0
                and abs(z) <= 7.0)

    def key(x, y, z):
        return (kw and 88.0 <= x <= 132.0 and y >= 9.5 and abs(z) <= 4.5)

    def far(x, y, z):
        rad = math.hypot(y, z)
        return 140.0 <= x <= 172.0 and rad >= 13.0

    return fil, key, far


def run_case(r, kw):
    tag = "r%d%s" % (r, "_kw" if kw else "")
    h_fil = h_fil_of(r)
    mesh = build_mesh(tag, r, h_fil)
    nnode, nelem, dof = len(mesh["nodes"]), len(mesh["elems"]), mesh["dof"]

    deck = write_deck(mesh, tag)
    blk, tc = solve(deck)
    if not blk["STRESS"]:
        raise RuntimeError("frd 无应力块")

    fil, key, far = classify(r, kw)
    best = {}
    for nid, s in blk["STRESS"].items():
        q = mesh["nodes"].get(nid)
        if q is None:
            continue
        x, y, z = q
        v = vm_of(s)
        for name, fn in (("fil", fil), ("key", key), ("far", far)):
            if fn(x, y, z):
                if name not in best or v > best[name][0]:
                    best[name] = (v, q, s)
                break

    uy = [blk["DISP"][n][1] for n in mesh["endf"] if n in blk["DISP"]]
    uz = [blk["DISP"][n][2] for n in mesh["endf"] if n in blk["DISP"]]
    row = dict(tag=tag, r=r, kw=int(kw), h_fil=round(h_fil, 2),
               nodes=nnode, elems=nelem, dof=dof,
               tg=round(mesh["tg"], 1), tc=round(tc, 1),
               uy=round(sum(uy) / len(uy), 5) if uy else "",
               phi=round((max(uz) - min(uz)) / (2.0 * R_SMALL), 6) if uz else "")
    for name, nom in (("fil", VM_NOM), ("key", VM_NOM_KEY),
                      ("far", VM_NOM_KEY)):
        b = best.get(name)
        if b is None:
            row[name + "_vm"] = ""
            row[name + "_kt"] = ""
            row[name + "_xyz"] = ""
        else:
            row[name + "_vm"] = round(b[0], 2)
            row[name + "_kt"] = round(b[0] / nom, 3)
            row[name + "_xyz"] = "%.1f,%.1f,%.1f" % b[1]

    # 键槽对圆角 Kt 的放大比（叠加效应核心指标）
    row["_sxx_fil"] = round(best["fil"][2][0], 2) if "fil" in best else ""
    purge(tag)
    return row


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    valid = ["r%d%s" % (r, "_kw" if kw else "") for r, kw in VARIANTS]
    if only is not None and only not in valid:
        raise SystemExit("[ARG1] variant, choose from: %s (got %r)"
                         % (" / ".join(valid), only))

    w("=" * 104)
    w("006 阶梯轴 弯扭组合 应力集中 —— 算例矩阵（带内存上限 %d DOF）" % MAX_DOF)
    w("=" * 104)
    w("")
    w("名义  x=80 截面 : σ=%.2f  τ=%.2f  vm=%.2f MPa" % (S_NOM, T_NOM, VM_NOM))
    w("名义  x=110 键槽: σ=%.2f  τ=%.2f  vm=%.2f MPa"
      % (S_NOM_KEY, T_NOM, VM_NOM_KEY))
    w("载荷  F=%.0f N (-y)   T=%.0f N·mm (绕 x)" % (F_Y, T_X))
    w("起始可用内存 %.1f GB，求解前要求 >= %.1f GB" % (free_ram_gb(), MIN_FREE_GB))
    w("")
    w("%-7s %5s %8s %8s %9s %9s %9s %9s %9s %9s %8s"
      % ("case", "h_fil", "nodes", "C3D10", "DOF", "Kt_fil", "Kt_key",
         "Kt_far", "fil_vm", "Uy_tip", "phi"))
    w("-" * 104)

    t_all = time.time()
    for r, kw in VARIANTS:
        tag = "r%d%s" % (r, "_kw" if kw else "")
        if only and tag != only:
            continue
        try:
            row = run_case(r, kw)
            _rows.append(row)
            w("%-7s %5.2f %8d %8d %9d %9s %9s %9s %9s %9.5f %8.5f"
              % (row["tag"], row["h_fil"], row["nodes"], row["elems"],
                 row["dof"], row.get("fil_kt", ""), row.get("key_kt", ""),
                 row.get("far_kt", ""), row.get("fil_vm", ""),
                 row["uy"], row["phi"]))
            with open(CSV, "w", newline="", encoding="utf-8-sig") as fh:
                wr = csv.DictWriter(fh, fieldnames=list(_rows[0].keys()))
                wr.writeheader()
                wr.writerows(_rows)
        except Exception as exc:
            msg = str(exc).splitlines()[-1] if str(exc) else "?"
            w("%-7s   失败: %s" % (tag, msg[:80]))
            purge(tag)
        w("")

    # 叠加效应汇总
    w("=" * 104)
    if _rows:
        w("叠加效应：键槽对圆角 Kt 的放大")
        w("%-6s %10s %10s %10s" % ("r", "Kt_fil 无槽", "Kt_fil 有槽", "放大比"))
        w("-" * 104)
        by = {(row["r"], row["kw"]): row for row in _rows}
        for r in (1, 2, 3, 5):
            a, b = by.get((r, 0)), by.get((r, 1))
            if a and b and a.get("fil_kt") != "" and b.get("fil_kt") != "":
                ratio = float(b["fil_kt"]) / float(a["fil_kt"])
                w("%-6d %10.3f %10.3f %10.3f"
                  % (r, a["fil_kt"], b["fil_kt"], ratio))
        w("")
    if not _rows:
        w("!! 没有跑任何算例 —— 检查参数")
        w("")
    w("总耗时 %.1f min" % ((time.time() - t_all) / 60.0))
    w("日志 %s" % LOG)
    w("数据 %s" % CSV)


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
    _console("\n".join(_log[-50:]))
