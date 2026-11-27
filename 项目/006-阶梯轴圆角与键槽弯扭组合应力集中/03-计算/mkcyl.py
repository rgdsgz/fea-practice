import FreeCAD as App, Part
doc = App.newDocument("C")
c = Part.makeCylinder(14.0, 180.0, App.Vector(0,0,0), App.Vector(1,0,0))
c.exportStep(r"D:\E\Model\fem006\fe\geo\cyl_r14.step")
open(r"D:\E\Model\fem006\fe\cyl.log","w",encoding="utf-8").write(
    "vol=%.4f exp=%.4f\n" % (c.Volume, 3.141592653589793*14**4/4*0 + 3.141592653589793*196*180))
