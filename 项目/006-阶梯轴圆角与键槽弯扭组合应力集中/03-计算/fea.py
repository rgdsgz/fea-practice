# -*- coding: utf-8 -*-
"""006：STEP → Gmsh 网格（C3D10）→ 提取节点/单元/边界面。

只依赖标准库 + subprocess 调 gmsh.exe（本机没有 gmsh python 模块）。
"""
import os
import re
import subprocess
import sys

GMSH = r"F:\FreeCAD\bin\gmsh.exe"

# C3D10 的 4 个三角形面（0 基节点序号）
C3D10_FACES = {
    1: (0, 1, 2, 4, 5, 6),
    2: (0, 3, 1, 7, 8, 4),
    3: (1, 3, 2, 8, 9, 5),
    4: (2, 3, 0, 9, 7, 6),
}


def write_geo(path, step, lc_max, lc_min, refine=None, order=2):
    """写 .geo 文件。refine = [(xmin,xmax,ymin,ymax,zmin,zmax,vin,vout), ...]"""
    lines = [
        'SetFactory("OpenCASCADE");',
        'Merge "%s";' % step.replace("\\", "/"),
        'Mesh.CharacteristicLengthMax = %.4f;' % lc_max,
        'Mesh.CharacteristicLengthMin = %.4f;' % lc_min,
        'Mesh.ElementOrder = %d;' % order,
        'Mesh.SecondOrderIncomplete = 0;',
        'Mesh.Algorithm3D = 1;',
    ]
    if refine:
        fids = []
        for k, (x0, x1, y0, y1, z0, z1, vin, vout) in enumerate(refine, start=1):
            lines += [
                'Field[%d] = Box;' % k,
                'Field[%d].VIn = %.4f;' % (k, vin),
                'Field[%d].VOut = %.4f;' % (k, vout),
                'Field[%d].XMin = %.4f; Field[%d].XMax = %.4f;' % (k, x0, k, x1),
                'Field[%d].YMin = %.4f; Field[%d].YMax = %.4f;' % (k, y0, k, y1),
                'Field[%d].ZMin = %.4f; Field[%d].ZMax = %.4f;' % (k, z0, k, z1),
            ]
            fids.append(k)
        if len(fids) == 1:
            lines.append('Background Field = %d;' % fids[0])
        else:
            n = len(fids) + 1
            lines.append('Field[%d] = Min;' % n)
            lines.append('Field[%d].FieldsList = {%s};'
                         % (n, ", ".join(str(f) for f in fids)))
            lines.append('Background Field = %d;' % n)
    lines.append('Physical Volume("SOLID") = {1};')
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def run_gmsh(geo, inp, cwd=None):
    """跑 gmsh，返回 (returncode, stdout)。"""
    p = subprocess.run([GMSH, os.path.basename(geo), "-3", "-format", "inp",
                        "-o", os.path.basename(inp), "-v", "2"],
                       cwd=cwd or os.path.dirname(geo),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    return p.returncode, (p.stdout or "") + (p.stderr or "")


NODE_RE = re.compile(r"^\s*(\d+)\s*,\s*([-\d.eE+]+)\s*,\s*([-\d.eE+]+)\s*,\s*([-\d.eE+]+)")
ELEM_RE = re.compile(r"^\s*(\d+)\s*,\s*([\d,\s]+)$")


def parse_inp(path):
    """解析 gmsh 导出的 inp：返回 nodes{nid:(x,y,z)}, elems{eid:tuple},
    sets{name:[ids]}。"""
    nodes = {}
    elems = {}
    sets = {}
    cur = None      # ("node"|"elem", name, npernode)
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            s = ln.strip()
            if not s:
                continue
            if s.startswith("*"):
                up = s.upper()
                if up.startswith("*NODE"):
                    cur = ("node", None, 0)
                elif up.startswith("*ELEMENT"):
                    m = re.search(r"ELSET\s*=\s*([\w\-]+)", s, re.I)
                    name = m.group(1) if m else "?"
                    cur = ("elem", name, 0)
                    sets.setdefault(name, [])
                else:
                    cur = None
                continue
            if cur is None:
                continue
            if cur[0] == "node":
                m = NODE_RE.match(s)
                if m:
                    nodes[int(m.group(1))] = (float(m.group(2)),
                                              float(m.group(3)),
                                              float(m.group(4)))
            else:
                m = ELEM_RE.match(s)
                if m:
                    eid = int(m.group(1))
                    ids = [int(t) for t in m.group(2).split(",") if t.strip()]
                    elems[eid] = tuple(ids)
                    sets[cur[1]].append(eid)
    return nodes, elems, sets


def surface_faces(nodes, elems, volset_ids, pred):
    """从体单元提取满足 pred(点) 的边界三角形面。

    pred(pts) -> True 表示该面在边界上。返回 [(n1..n6), ...]（C3D10 面节点）。
    这里用「面三个角点都满足 pred」判定，够用于平面端面。
    """
    faces = []
    seen = set()
    for eid in volset_ids:
        conn = elems[eid]
        for fk, idx in C3D10_FACES.items():
            fn = tuple(conn[i] for i in idx)
            key = tuple(sorted(fn[:3]))
            if key in seen:
                continue
            if pred([nodes[n] for n in fn[:3]]):
                seen.add(key)
                faces.append(fn)
    return faces
