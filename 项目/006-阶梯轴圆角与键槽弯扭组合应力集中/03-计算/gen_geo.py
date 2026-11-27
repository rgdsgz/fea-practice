# -*- coding: utf-8 -*-
"""006 项目：参数化生成阶梯轴几何并导出 STEP（headless，8 个变体）。

用法（ASCII 路径下运行，中文路径会让 freecadcmd 静默崩溃）：
    F:\\FreeCAD\\bin\\freecadcmd.exe D:\\E\\Model\\fem006\\fe\\gen_geo.py

几何（mm）：
    固定端 Φ40 × 80（x=0…80） → 轴肩圆角 r → 自由端 Φ28 × 100（x=80…180）
    键槽（可选）：A 型平键槽，宽 8 / 深 4 / 长 40（x=90…130），端部半圆 R4，+y 侧
"""
import math
import os
import traceback

import FreeCAD as App
import Part
import Sketcher

OUT = r"D:\E\Model\fem006\fe\geo"
LOG = r"D:\E\Model\fem006\fe\gen_geo.log"

R_BIG, L1 = 20.0, 80.0     # Φ40 段
R_SMALL, L2 = 14.0, 100.0  # Φ28 段
X_END = L1 + L2            # 180
KEY_DEPTH = 4.0            # 键槽深（y 14→10）
KEY_R = 4.0                # 键槽端部半圆半径
KEY_X0, KEY_X1 = 90.0, 130.0

V_SHARP = math.pi * (R_BIG ** 2 * L1 + R_SMALL ** 2 * L2)   # 尖角轴体积
V_KEYWAY_CUT = 1168.428812                                  # 键槽切除体积（解析）

_log = []


def w(s):
    _log.append(s)
    with open(LOG, "w", encoding="utf-8") as fh:
        fh.write("\n".join(_log))


def v_expected(r, keyway):
    """解析体积：阶梯轴 + 轴肩圆角补料 − 键槽切除。"""
    v = V_SHARP + 2 * math.pi * (r * r * (R_SMALL + r / 2.0)
                                 - (math.pi * r * r / 4.0) * (R_SMALL + r)
                                 + r ** 3 / 3.0)
    if keyway:
        v -= V_KEYWAY_CUT
    return v


def build(r, keyway):
    """从零建一个阶梯轴 Body，返回 (doc, body)。"""
    doc = App.newDocument("Shaft_r%s%s" % (r, "_kw" if keyway else ""))
    body = doc.addObject("PartDesign::Body", "Body")

    sk = body.newObject("Sketcher::SketchObject", "Sketch")
    sk.AttachmentSupport = [(body.Origin, "XY_Plane")]
    sk.MapMode = "FlatFace"

    # 6 点折线（逆时针）
    pts = [(0, 0), (0, R_BIG), (L1, R_BIG), (L1, R_SMALL),
           (X_END, R_SMALL), (X_END, 0)]
    for i in range(6):
        a, b = pts[i], pts[(i + 1) % 6]
        sk.addGeometry(Part.LineSegment(App.Vector(a[0], a[1], 0),
                                        App.Vector(b[0], b[1], 0)), False)
    # 首尾相接
    for i in range(5):
        sk.addConstraint(Sketcher.Constraint("Coincident", i, 2, i + 1, 1))
    sk.addConstraint(Sketcher.Constraint("Coincident", 5, 2, 0, 1))
    # 起点钉在原点、两端贴轴
    sk.addConstraint(Sketcher.Constraint("Coincident", 0, 1, -1, 1))
    sk.addConstraint(Sketcher.Constraint("PointOnObject", 0, 2, -2))   # Y 轴
    sk.addConstraint(Sketcher.Constraint("PointOnObject", 4, 2, -1))   # X 轴
    # 朝向
    sk.addConstraint(Sketcher.Constraint("Horizontal", 1))
    sk.addConstraint(Sketcher.Constraint("Vertical", 2))
    sk.addConstraint(Sketcher.Constraint("Horizontal", 3))
    sk.addConstraint(Sketcher.Constraint("Vertical", 4))
    # 尺寸
    sk.addConstraint(Sketcher.Constraint("DistanceY", 0, R_BIG))
    sk.addConstraint(Sketcher.Constraint("DistanceX", 1, L1))
    sk.addConstraint(Sketcher.Constraint("Distance", 2, R_BIG - R_SMALL))
    sk.addConstraint(Sketcher.Constraint("DistanceX", 3, L2))
    # 轴肩圆角（顶点 (80,14) = G3 起点）
    sk.fillet(3, 1, r)
    doc.recompute()

    rev = body.newObject("PartDesign::Revolution", "Revolution")
    rev.Profile = (sk, [""])
    rev.ReferenceAxis = (sk, ["H_Axis"])
    rev.Angle = 360.0
    doc.recompute()

    if keyway:
        c0, c1 = KEY_X0 + KEY_R, KEY_X1 - KEY_R
        ksk = body.newObject("Sketcher::SketchObject", "SketchKeyway")
        ksk.AttachmentSupport = [(body.Origin, "XZ_Plane")]
        ksk.MapMode = "FlatFace"
        ksk.AttachmentOffset = App.Placement(
            App.Vector(0, 0, -(R_SMALL - KEY_DEPTH)), App.Rotation())
        ksk.addGeometry(Part.ArcOfCircle(
            Part.Circle(App.Vector(c0, 0, 0), App.Vector(0, 0, 1), KEY_R),
            math.pi / 2, 3 * math.pi / 2), False)
        ksk.addGeometry(Part.ArcOfCircle(
            Part.Circle(App.Vector(c1, 0, 0), App.Vector(0, 0, 1), KEY_R),
            3 * math.pi / 2, 5 * math.pi / 2), False)
        ksk.addGeometry(Part.LineSegment(App.Vector(c0, -KEY_R, 0),
                                         App.Vector(c1, -KEY_R, 0)), False)
        ksk.addGeometry(Part.LineSegment(App.Vector(c1, KEY_R, 0),
                                         App.Vector(c0, KEY_R, 0)), False)
        for i, j in ((0, 2), (2, 1), (1, 3), (3, 0)):
            ksk.addConstraint(Sketcher.Constraint("Coincident", i, 2, j, 1))
        doc.recompute()

        pk = body.newObject("PartDesign::Pocket", "PocketKeyway")
        pk.Profile = (ksk, [""])
        pk.Type = 0
        pk.Length = KEY_DEPTH + 8.0
        pk.Reversed = False
        doc.recompute()

    return doc, body


def main():
    os.makedirs(OUT, exist_ok=True)
    ok = True
    for r in (1, 2, 3, 5):
        for kw in (False, True):
            tag = "r%d%s" % (r, "_kw" if kw else "")
            try:
                doc, body = build(r, kw)
                v = body.Shape.Volume
                ve = v_expected(r, kw)
                dev = 100.0 * (v - ve) / ve
                dst = os.path.join(OUT, tag + ".step")
                body.Shape.exportStep(dst)
                sz = os.path.getsize(dst)
                good = abs(dev) < 0.01 and body.Shape.isValid()
                ok = ok and good
                w("%-8s vol=%12.4f exp=%12.4f dev=%+8.5f%%  solids=%d faces=%2d"
                  "  step=%6.1fKB  %s"
                  % (tag, v, ve, dev, len(body.Shape.Solids),
                     len(body.Shape.Faces), sz / 1024.0,
                     "OK" if good else "FAIL"))
                App.closeDocument(doc.Name)
            except Exception:
                ok = False
                w("%-8s EXCEPTION\n%s" % (tag, traceback.format_exc()))
    w("")
    w("全部 %s" % ("OK" if ok else "有失败"))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        w("FATAL\n" + traceback.format_exc())

# freecadcmd 直接跑文件时 __name__ 不一定是 "__main__"，兜底再跑一次
if not _log:
    try:
        main()
    except Exception:
        w("FATAL\n" + traceback.format_exc())
