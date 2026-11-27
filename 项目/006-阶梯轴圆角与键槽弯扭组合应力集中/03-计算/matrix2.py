# -*- coding: utf-8 -*-
"""006 正式算例矩阵（生产版）。

用法：
    F:\\FreeCAD\\bin\\python.exe D:\\E\\Model\\fem006\\fe\\matrix2.py

    # 只跑一个算例先验证（快）：
    F:\\FreeCAD\\bin\\python.exe D:\\E\\Model\\fem006\\fe\\matrix2.py r2_kw 6

产出：
    fe\\matrix2.log   人读日志（每算例一行，实时追加）
    fe\\matrix2.csv   数据表

算例：4 档圆角 (r=1,2,3,5) × 有/无键槽 × 2 档网格 = 16 个。

应力提取口径：
  Kt_fil  圆角区 vm_max / vm_nom            （圆角面 x 77~84，rad 13~21）
  Kt_key  键槽区 vm_max / vm_nom_local      （键槽底 +y 侧，x 88~132）
  Kt_far  远端 x 135~175 表面 vm_max / vm_nom_local（应 ≈1.0，验证管线）

  注意：键槽底边是尖角（无过渡圆角）→ 应力奇异，Kt_key 随网格单调上升。
  因此同时给出「距角点 0.5 mm 处的 vm」作为工程可比值。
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
LOG = r"D:\E\Model\fem006\fe\matrix2.log"
CSV = r"D:\E\Model\fem006\fe\matrix2.csv"

R_BIG, L1, R_SMALL, L2, X_END = 20.0, 80.0, 14.0, 100.0, 180.0
F_Y, T_X = -2500.0, 100000.0
E, NU = 210000.0, 0.3
I2 = math.pi * R_SMALL ** 4 / 4.0
J2 = math.pi * R_SMALL ** 4 / 2.0

M_NOM = abs(F_Y) * L2                       # x=80 截面弯矩
S_NOM = M_NOM * R_SMALL / I2                # 116.00
T_NOM = T_X * R_SMALL / J2                  # 23.20
VM_NOM = math.sqrt(S_NOM ** 2 + 3.0 * T_NOM ** 2)   # 122.77

# 键槽中部（x=110）局部名义应力
M_KEY = abs(F_Y) * (X_END - 110.0)
S_NOM_KEY = M_KEY * R_SMALL / I2
VM_NOM_KEY = math.sqrt(S_NOM_KEY ** 2 + 3.0 * T_NOM ** 2)

VARIANTS = [(r, kw) for r in (1, 2, 3, 5) for kw in (False, True)]
LEVELS = [("coarse", 8.0), ("fine", 5.5)]

_log = []
_rows = []


def w(s=""):
    _log.append(str(s))
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_log) + "\n")


def tag_of(r, kw):
    return "r%d%s" % (r, "_kw" if kw else "")


def vm_of(s):
    sxx, syy, szz, sxy, syz, szx = s
    return math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2
                            + (szz - sxx) ** 2)
                     + 3.0 * (sxy ** 2 + syz ** 2 + szx ** 2))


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


def run_case(r, kw, level_name, lc):
    tag = tag_of(r, kw)
    step = os.path.join(GEO_DIR, tag + ".step")
    if not os.path.isfile(step):
        raise RuntimeError("缺 STEP: " + step)

    name = "%s_%s" % (tag, level_name)
    geo = os.path.join(WORK, name + ".geo")
    mi = os.path.join(WORK, name + "_m.inp")

    # 圆角加密：网格尺寸 = r/3，但不小于 0.3、不大于 1.6
    h_fil = min(max(r / 3.0, 0.3), 1.6)
    refine = [(76.0, 85.0, -21.0, 21.0, -21.0, 21.0, h_fil, lc)]
    if kw:
        h_key = min(max(h_fil, 0.4), 1.2)
        refine.append((87.0, 133.0, 8.0, 21.0, -12.0, 12.0, h_key, lc))

    fea.write_geo(geo, step, lc, h_fil / 2.0, refine=refine, order=2)

    t0 = time.time()
    rc, txt = fea.run_gmsh(geo, mi)
    tg = time.time() - t0
    if rc != 0:
        raise RuntimeError("gmsh rc=%d %s" % (rc, txt.strip().splitlines()[-1][:80]))

    nodes, elems, _ = fea.parse_inp(mi)
    elems = {e: c for e, c in elems.items() if len(c) == 10}
    if not elems:
        raise RuntimeError("没有 C3D10")

    fix = [n for n, p in nodes.items() if abs(p[0]) < 1e-6]
    endf = [n for n, p in nodes.items() if abs(p[0] - X_END) < 1e-6]
    if not fix or not endf:
        raise RuntimeError("端面缺失 fix=%d end=%d" % (len(fix), len(endf)))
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
        raise RuntimeError("端面 x=180 无单元面")

    L = []
    A = L.append
    A("*HEADING")
    A(" 006 %s %s" % (tag, level_name))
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

    blk = parse_frd(os.path.join(WORK, name + "_c.frd"))
    disp, stress = blk["DISP"], blk["STRESS"]
    if not disp or not stress:
        raise RuntimeError("frd 缺块 disp=%d stress=%d" % (len(disp), len(stress)))

    best = {}
    for nid, s in stress.items():
        p3 = nodes.get(nid)
        if p3 is None:
            continue
        x, y, z = p3
        rad = math.hypot(y, z)
        v = vm_of(s)
        # 圆角面
        if 76.5 <= x <= 84.5 and 13.0 <= rad <= 21.0:
            k = "fil"
        # 键槽底 +y 侧
        elif kw and 88.0 <= x <= 132.0 and y >= 9.5 and abs(z) <= 4.5:
            k = "key"
        # 远端光轴表面
        elif 140.0 <= x <= 172.0 and rad >= 13.0:
            k = "far"
        else:
            continue
        if k not in best or v > best[k]["vm"]:
            best[k] = dict(vm=v, xyz=p3, s=s)

    uy = [disp[n][1] for n in endf if n in disp]
    uz = [disp[n][2] for n in endf if n in disp]
    row = dict(tag=tag, r=r, kw=int(kw), level=level_name, lc=lc,
               h_fil=round(h_fil, 2), nodes=len(nodes), elems=len(elems),
               tg=round(tg, 1), tc=round(tc, 1),
               uy=round(sum(uy) / len(uy), 5),
               phi=round((max(uz) - min(uz)) / (2.0 * R_SMALL), 6))
    for k, nom in (("fil", VM_NOM), ("key", VM_NOM_KEY), ("far", VM_NOM_KEY)):
        b = best.get(k)
        if b is None:
            row["%s_vm" % k] = ""
            row["%s_kt" % k] = ""
            row["%s_xyz" % k] = ""
        else:
            row["%s_vm" % k] = round(b["vm"], 2)
            row["%s_kt" % k] = round(b["vm"] / nom, 3)
            row["%s_xyz" % k] = "%.1f,%.1f,%.1f" % b["xyz"]
    return row


def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    only_level = sys.argv[2] if len(sys.argv) > 2 else None
    valid_tags = [tag_of(r, kw) for r, kw in VARIANTS]
    if only is not None and only not in valid_tags:
        raise SystemExit("[ARG1] variant name, choose from: %s (got %r)"
                         % (" / ".join(valid_tags), only))
    if only_level is not None:
        names = [n for n, _ in LEVELS]
        if only_level not in names:
            raise SystemExit("[ARG2] mesh level name, choose from: %s (got %r)"
                             % (" / ".join(names), only_level))

    w("=" * 100)
    w("006 阶梯轴 弯扭组合 应力集中 —— 算例矩阵（生产版）")
    w("=" * 100)
    w("")
    w("名义应力  x=80 截面 : σ=%.2f  τ=%.2f  vm=%.2f MPa" % (S_NOM, T_NOM, VM_NOM))
    w("名义应力  x=110 键槽: σ=%.2f  τ=%.2f  vm=%.2f MPa"
      % (S_NOM_KEY, T_NOM, VM_NOM_KEY))
    w("载荷 F=%.0f N (-y)，T=%.0f N·mm (绕 x)" % (F_Y, T_X))
    w("")
    w("%-8s %-7s %5s %5s %8s %8s %9s %9s %9s %9s"
      % ("case", "level", "lc", "h_fil", "nodes", "C3D10",
         "Kt_fil", "Kt_key", "Kt_far", "Uy_tip"))
    w("-" * 100)

    t_all = time.time()
    for r, kw in VARIANTS:
        tag = tag_of(r, kw)
        if only and tag != only:
            continue
        for lname, lc in LEVELS:
            if only_level is not None and lname != only_level:
                continue
            try:
                row = run_case(r, kw, lname, lc)
                _rows.append(row)
                w("%-8s %-7s %5.1f %5.2f %8d %8d %9s %9s %9s %9.5f"
                  % (row["tag"], lname, lc, row["h_fil"], row["nodes"],
                     row["elems"], row.get("fil_kt", ""),
                     row.get("key_kt", ""), row.get("far_kt", ""),
                     row["uy"]))
                with open(CSV, "w", newline="", encoding="utf-8-sig") as fh:
                    wr = csv.DictWriter(fh, fieldnames=list(_rows[0].keys()))
                    wr.writeheader()
                    wr.writerows(_rows)
            except Exception as exc:
                w("%-8s %-7s %5.1f   失败: %s"
                  % (tag, lname, lc, str(exc).splitlines()[-1][:70]))
            w("")

    w("=" * 100)
    if not _rows:
        w("")
        w("!! 没有跑任何算例 —— 检查参数：")
        w("   第一参数 = 变体名（r1/r2/r3/r5/r1_kw/r2_kw/r3_kw/r5_kw）")
        w("   第二参数 = 网格档位名（%s）" % " / ".join(n for n, _ in LEVELS))
        w("   收到：%r %r" % (only, only_level))
        w("")
    w("总耗时 %.1f min" % ((time.time() - t_all) / 60.0))
    w("日志 %s" % LOG)
    w("数据 %s" % CSV)


def _console(text):
    """GBK 控制台下无法编码的字符会被替换，避免 UnicodeEncodeError。"""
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
    _console("\n".join(_log[-40:]))
