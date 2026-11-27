# -*- coding: utf-8 -*-
r"""006 圆角应力集中系数：网格收敛 + 弯/扭分离（用于对标 Peterson 图）。

用法：
    F:\\FreeCAD\\bin\\python.exe D:\\E\Model\\fem006\\fe\\kconv.py
    F:\\FreeCAD\\bin\\python.exe D:\\E\Model\\fem006\\fe\\kconv.py r2      # 只跑无键槽
    F:\\FreeCAD\\bin\\python.exe D:\\E\Model\\fem006\\fe\\kconv.py r2_kw   # 只跑带键槽

做法：
  每个 (变体, 网格档) 只划一次网格，然后复用它跑 3 种载荷：
      bend  只加弯矩（F 在自由端，-y）
      tors  只加扭矩（T 绕 x）
      comb  弯 + 扭
  分别提取圆角 +y 侧峰值：
      Kt_bend = max SXX / σ_nom          ← 对标 Peterson Chart 3.11
      Kt_tors = max √(SXY²+SXZ²) / τ_nom  ← 对标 Peterson Chart 3.12
      Kt_vm   = max vonMises / vm_nom     ← 组合工况（论文主指标）
  再对 h 做 Richardson 外推（凸圆角、二次单元，误差 ~ h²）：
      Kt∞ = Kt(h2) + [Kt(h2) − Kt(h1)] / [(h1/h2)² − 1]

为什么只加密 +y 侧一小块：
  弯曲应力 σ_xx = M·y/I 在 y 最大处最大；扭转剪应力沿圆周近似均匀；
  两者叠加后 vm 峰值必在 (y≈+14, z≈0)。所以只把这一小块加密，
  网格量降到 1/5，可以一路算到 h=0.4 mm。

产出：
    fe\\kconv.log   人读日志（实时覆盖写）
    fe\\kconv.csv   数据表
"""
import csv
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
LOG = r"D:\E\Model\fem006\fe\kconv.log"
CSV = r"D:\E\Model\fem006\fe\kconv.csv"

R_BIG, L1, R_SMALL, L2, X_END = 20.0, 80.0, 14.0, 100.0, 180.0
F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
I2 = math.pi * R_SMALL ** 4 / 4.0
J2 = math.pi * R_SMALL ** 4 / 2.0

M_NOM = abs(F_Y) * L2
S_NOM = M_NOM * R_SMALL / I2
T_NOM = T_X * R_SMALL / J2
VM_NOM = math.sqrt(S_NOM ** 2 + 3.0 * T_NOM ** 2)

# h_fil 由粗到细；0.4 mm 在 R 圆角上约 10 个单元
H_LEVELS = [1.20, 0.90, 0.70, 0.50, 0.40]
VARIANTS = [("r2", False), ("r2_kw", True)]
LOADS = [("bend", F_Y, 0.0), ("tors", 0.0, T_X), ("comb", F_Y, T_X)]

LC_MAX = 8.0
# 圆角 +y 侧加密窗（覆盖 y 11~18.5、|z|<=7、x 78~84）
PATCH = (78.0, 84.0, 11.0, 18.5, -7.0, 7.0)
# 过渡窗（把 patch 的细网格平滑过渡到 8 mm 全局）
TRANS = (74.0, 90.0, -22.0, 22.0, -22.0, 22.0)

C3D10_FACES = {1: (0, 1, 2, 4, 5, 6), 2: (0, 3, 1, 7, 8, 4),
               3: (1, 3, 2, 8, 9, 5), 4: (2, 3, 0, 9, 7, 6)}

_log = []
_rows = []


def w(s=""):
    _log.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_log) + "\n")


def vm_of(s):
    sxx, syy, szz, sxy, syz, szx = s
    return math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2
                            + (szz - sxx) ** 2)
                     + 3.0 * (sxy ** 2 + syz ** 2 + szx ** 2))


def tau_of(s):
    return math.sqrt(s[3] ** 2 + s[5] ** 2)


# ---------------------------------------------------------------- 网格

def write_geo(path, step, h_fil):
    x0, x1, y0, y1, z0, z1 = PATCH
    t0, t1, ty0, ty1, tz0, tz1 = TRANS
    v_out = min(2.5, max(1.2, h_fil * 3.0))
    L = [
        'SetFactory("OpenCASCADE");',
        'Merge "%s";' % step.replace("\\", "/"),
        'Mesh.CharacteristicLengthMax = %.4f;' % LC_MAX,
        'Mesh.CharacteristicLengthMin = %.4f;' % (h_fil * 0.5),
        'Mesh.ElementOrder = 2;',
        'Mesh.SecondOrderIncomplete = 0;',
        'Mesh.Algorithm3D = 1;',
        # 圆角 +y 侧细网格
        'Field[1] = Box;',
        'Field[1].VIn = %.4f;' % h_fil,
        'Field[1].VOut = %.4f;' % v_out,
        'Field[1].XMin = %.4f; Field[1].XMax = %.4f;' % (x0, x1),
        'Field[1].YMin = %.4f; Field[1].YMax = %.4f;' % (y0, y1),
        'Field[1].ZMin = %.4f; Field[1].ZMax = %.4f;' % (z0, z1),
        # 过渡区
        'Field[2] = Box;',
        'Field[2].VIn = %.4f;' % v_out,
        'Field[2].VOut = %.4f;' % LC_MAX,
        'Field[2].XMin = %.4f; Field[2].XMax = %.4f;' % (t0, t1),
        'Field[2].YMin = %.4f; Field[2].YMax = %.4f;' % (ty0, ty1),
        'Field[2].ZMin = %.4f; Field[2].ZMax = %.4f;' % (tz0, tz1),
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


def build_mesh(tag, h_fil):
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise RuntimeError("缺 STEP: " + step)
    name = "%s_h%03d" % (tag, int(round(h_fil * 100)))
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + "_m.inp")
    write_geo(geo, step, h_fil)

    t0 = time.time()
    p = subprocess.run([GMSH, os.path.basename(geo), "-3", "-format", "inp",
                        "-o", os.path.basename(mi), "-v", "2"],
                       cwd=WORK, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    tg = time.time() - t0
    if p.returncode != 0 or not os.path.isfile(mi):
        tail = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()
        raise RuntimeError("gmsh rc=%d %s" % (p.returncode, tail[-1][:80] if tail else ""))

    nodes, elems = parse_inp(mi)
    elems = {e: c for e, c in elems.items() if len(c) == 10}
    if not elems:
        raise RuntimeError("没有 C3D10")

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
                tg=tg, name=name)


def write_deck(mesh, name, fy, tx):
    nodes, elems = mesh["nodes"], mesh["elems"]
    ref = max(nodes) + 1
    L = ["*HEADING", " 006 %s" % name,
         "*NODE, NSET=NALL"]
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
    t0 = time.time()
    p = subprocess.run([CCX, "-i", os.path.basename(deck)[:-4]], cwd=WORK,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    tc = time.time() - t0
    log = (p.stdout or "") + (p.stderr or "")
    errs = [ln.strip() for ln in log.splitlines() if "*ERROR" in ln.upper()]
    if errs:
        raise RuntimeError("ccx: " + errs[0][:90])
    frd = deck[:-4] + ".frd"
    if not os.path.isfile(frd):
        raise RuntimeError("没有 frd")
    return parse_frd(frd), tc


def peak(mesh, stress, comp):
    """圆角 +y 侧峰值。comp: 'sxx' / 'tau' / 'vm'"""
    best, bxyz = -1e30, None
    for nid, s in stress.items():
        q = mesh["nodes"].get(nid)
        if q is None:
            continue
        x, y, z = q
        if not (78.0 <= x <= 84.0 and 11.0 <= y <= 18.5 and abs(z) <= 7.0):
            continue
        v = {"sxx": lambda t: t[0],
             "tau": tau_of,
             "vm": vm_of}[comp](s)
        if v > best:
            best, bxyz = v, q
    if bxyz is None:
        raise RuntimeError("圆角加密窗内没有应力点")
    return best, bxyz


def richardson(pairs):
    """pairs: [(h, Kt), ...] 由粗到细。返回 (Kt_inf, 用到的两点)。"""
    if len(pairs) < 2:
        return None, None
    (h1, k1), (h2, k2) = pairs[-2], pairs[-1]
    den = (h1 / h2) ** 2 - 1.0
    if den <= 1e-9:
        return None, None
    return k2 + (k2 - k1) / den, (h1, h2)


# ---------------------------------------------------------------- 主流程

def run_variant(tag, kw):
    hist = {"bend": [], "tors": [], "comb": []}
    for h_fil in H_LEVELS:
        try:
            mesh = build_mesh(tag, h_fil)
        except Exception as exc:
            w("%-6s h=%.2f   网格失败: %s" % (tag, h_fil, str(exc)[:70]))
            w("")
            continue
        nnode, nelem = len(mesh["nodes"]), len(mesh["elems"])
        w("%-6s h_fil=%.2f  nodes=%d  C3D10=%d  (网格 %.1fs)"
          % (tag, h_fil, nnode, nelem, mesh["tg"]))

        got = {}
        for lname, fy, tx in LOADS:
            deck = write_deck(mesh, "%s_%s_h%03d" % (tag, lname,
                                                    int(round(h_fil * 100))),
                              fy, tx)
            try:
                blk, tc = solve(deck)
            except Exception as exc:
                w("        %-4s 求解失败: %s" % (lname, str(exc)[:70]))
                continue
            if not blk["STRESS"]:
                w("        %-4s frd 无应力块" % lname)
                continue
            comp = {"bend": "sxx", "tors": "tau", "comb": "vm"}[lname]
            v, xyz = peak(mesh, blk["STRESS"], comp)
            nom = {"bend": S_NOM, "tors": T_NOM, "comb": VM_NOM}[lname]
            kt = v / nom
            got[lname] = kt
            hist[lname].append((h_fil, kt))
            w("        %-4s %s=%8.2f MPa  Kt=%.4f   @ (%.1f, %.1f, %.1f)  %.1fs"
              % (lname, comp, v, kt, xyz[0], xyz[1], xyz[2], tc))

        row = dict(tag=tag, kw=int(kw), h_fil=h_fil, nodes=nnode, elems=nelem)
        for lname in ("bend", "tors", "comb"):
            row["kt_" + lname] = round(got[lname], 4) if lname in got else ""
        _rows.append(row)
        w("")
        try:
            with open(CSV, "w", newline="", encoding="utf-8-sig") as fh:
                wr = csv.DictWriter(fh, fieldnames=list(_rows[0].keys()))
                wr.writeheader()
                wr.writerows(_rows)
        except Exception:
            pass

    # Richardson
    w("-" * 92)
    w("%s Richardson 外推（误差 ~ h²）" % tag)
    for lname in ("bend", "tors", "comb"):
        kinf, used = richardson(hist[lname])
        if kinf is None:
            w("  %-4s  点不够，无法外推" % lname)
        else:
            w("  %-4s  Kt∞ = %.4f   （用 h=%.2f 与 h=%.2f）"
              % (lname, kinf, used[0], used[1]))
    w("")


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    valid = [t for t, _ in VARIANTS]
    if only is not None and only not in valid:
        raise SystemExit("[ARG1] variant, choose from: %s (got %r)"
                         % (" / ".join(valid), only))

    w("=" * 92)
    w("006 圆角应力集中：网格收敛 + 弯/扭分离")
    w("=" * 92)
    w("几何  D=40 d=28 D/d=1.4286   r=2  r/d=0.0714   r/D=0.05")
    w("名义  σ_nom=%.2f  τ_nom=%.2f  vm_nom=%.2f MPa（x=80 截面）"
      % (S_NOM, T_NOM, VM_NOM))
    w("载荷  F=%.0f N(-y)   T=%.0f N·mm(绕x)" % (F_Y, T_X))
    w("加密  +y 侧圆角窗 x78~84 y11~18.5 |z|<=7，h_fil=%s"
      % ", ".join("%.2f" % h for h in H_LEVELS))
    w("")

    t_all = time.time()
    for tag, kw in VARIANTS:
        if only and tag != only:
            continue
        try:
            run_variant(tag, kw)
        except Exception:
            w("%s FATAL" % tag)
            for ln in traceback.format_exc().splitlines():
                w("  " + ln)
            w("")

    w("=" * 92)
    w("总耗时 %.1f min" % ((time.time() - t_all) / 60.0))
    w("日志 %s" % LOG)
    w("数据 %s" % CSV)
    w("")
    w("对比参考（Peterson，需按你手上的图核对）：")
    w("  D/d=1.43, r/d=0.0714  弯 Kt_bend ≈ 1.9~2.0   扭 Kt_tors ≈ 1.5~1.6")
    w("  若 Kt∞ 与图表相差 >10%，先查 r 是否真的 2.0、网格窗是否盖住峰值点")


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
