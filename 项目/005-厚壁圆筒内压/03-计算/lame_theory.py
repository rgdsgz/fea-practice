# -*- coding: utf-8 -*-
"""
005 厚壁圆筒内压 —— Lamé 理论解
============================================
几何：内半径 RI=20 mm，外半径 RO=40 mm（k = RO/RI = 2），半长 L=50 mm
      （用 z=0 的对称面，等效总长 100 mm）
载荷：内壁均布压力 P = 50 MPa，外壁自由
材料：钢 E = 210000 MPa，nu = 0.30
条件：两端自由 → 开口圆筒，轴向应力 sigma_z = 0（平面应力）

Lamé 解（仅内压 p，外压为 0）：
    A = p * ri^2 / (ro^2 - ri^2)
    sigma_r(r) = A * (1 - ro^2/r^2)      <-- 内壁 = -p，外壁 = 0
    sigma_theta(r) = A * (1 + ro^2/r^2)  <-- 内壁最大
    sigma_z = 0                            (开口)
径向位移（平面应力）：
    u_r(r) = p*ri^2/(E*(ro^2-ri^2)) * [ (1-nu)*r + (1+nu)*ro^2/r ]

输出：04-结果/lame_theory.md（UTF-8），控制台打印 ASCII 摘要
"""
import math
import os

# ---------------- 参数 ----------------
RI = 20.0        # 内半径 mm
RO = 40.0        # 外半径 mm
L = 50.0         # 半长 mm
P = 50.0         # 内压 MPa
E = 210000.0     # 弹性模量 MPa
NU = 0.30        # 泊松比

K = RO / RI
A = P * RI ** 2 / (RO ** 2 - RI ** 2)

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
OUT = os.path.join(PROJ, "04-结果", "lame_theory.md")


def lame_open(r):
    """开口圆筒：sigma_z = 0"""
    sr = A * (1.0 - RO ** 2 / r ** 2)
    st = A * (1.0 + RO ** 2 / r ** 2)
    sz = 0.0
    vm = math.sqrt(st ** 2 + sr ** 2 - st * sr)
    return sr, st, sz, vm


def lame_closed(r):
    """闭口圆筒（端盖承压）：sigma_z = A 常数"""
    sr, st, _, _ = lame_open(r)
    sz = A
    vm = math.sqrt(st ** 2 + sr ** 2 + sz ** 2 - st * sr - sr * sz - sz * st)
    return sr, st, sz, vm


def u_radial(r):
    """开口圆筒径向位移 mm"""
    return P * RI ** 2 / (E * (RO ** 2 - RI ** 2)) * ((1 - NU) * r + (1 + NU) * RO ** 2 / r)


def main():
    rs = [20.0, 21.0, 22.0, 25.0, 28.0, 30.0, 32.0, 35.0, 38.0, 40.0]

    lines = []
    lines.append("# 005 厚壁圆筒内压 —— Lamé 理论解\n")
    lines.append("由 `03-计算/lame_theory.py` 自动生成。\n")
    lines.append("## 参数\n")
    lines.append("| 量 | 值 | 说明 |")
    lines.append("|---|---|---|")
    lines.append("| 内半径 $r_i$ | 20 mm | |")
    lines.append("| 外半径 $r_o$ | 40 mm | 壁厚比 $k=r_o/r_i=%.2f$ |" % K)
    lines.append("| 半长 | 50 mm | 用 z=0 对称面，等效总长 100 mm |")
    lines.append("| 内压 $p$ | 50 MPa | 外壁自由 |")
    lines.append("| $E$ / $\\nu$ | 210000 MPa / 0.30 | 钢 |")
    lines.append("")
    lines.append("## 解析式（仅内压，两端自由 → $\\sigma_z=0$）\n")
    lines.append("$$A=\\frac{p\\,r_i^2}{r_o^2-r_i^2}=%.4f\\ \\mathrm{MPa}$$" % A)
    lines.append("")
    lines.append("$$\\sigma_r(r)=A\\left(1-\\frac{r_o^2}{r^2}\\right),\\qquad"
                 "\\sigma_\\theta(r)=A\\left(1+\\frac{r_o^2}{r^2}\\right)$$")
    lines.append("")
    lines.append("$$u_r(r)=\\frac{p\\,r_i^2}{E(r_o^2-r_i^2)}"
                 "\\left[(1-\\nu)r+(1+\\nu)\\frac{r_o^2}{r}\\right]$$")
    lines.append("")
    lines.append("## 沿壁厚的应力与位移\n")
    lines.append("| r (mm) | σ_r (MPa) | σ_θ (MPa) | σ_z (MPa) | von Mises (MPa) | u_r (mm) |")
    lines.append("|---|---|---|---|---|---|")
    for r in rs:
        sr, st, sz, vm = lame_open(r)
        lines.append("| %.0f | %.3f | %.3f | %.1f | %.3f | %.6f |"
                     % (r, sr, st, sz, vm, u_radial(r)))
    lines.append("")
    lines.append("## 关键校核点\n")
    sr, st, sz, vm = lame_open(RI)
    sro, sto, szo, vmo = lame_open(RO)
    lines.append("| 量 | 理论值 |")
    lines.append("|---|---|")
    lines.append("| 内壁环向应力 σ_θ | **%.3f MPa** |" % st)
    lines.append("| 内壁径向应力 σ_r | **%.3f MPa**（= −p） |" % sr)
    lines.append("| 内壁 von Mises | **%.3f MPa**（= 7p/3，k=2 时精确） |" % vm)
    lines.append("| 内壁 Tresca | %.3f MPa（σ_θ − σ_r） |" % (st - sr))
    lines.append("| 外壁环向应力 σ_θ | %.3f MPa（= 2p/(k²−1)） |" % sto)
    lines.append("| 外壁 von Mises | %.3f MPa |" % vmo)
    lines.append("| 内壁径向位移 u_r | **%.6f mm** |" % u_radial(RI))
    lines.append("| 外壁径向位移 u_r | %.6f mm |" % u_radial(RO))
    lines.append("")
    lines.append("## 对照：三种端部条件\n")
    lines.append("| 条件 | σ_z(内壁) | von Mises(内壁) | 说明 |")
    lines.append("|---|---|---|---|")
    lines.append("| **开口（两端自由，本模型）** | 0 | **%.3f** | 平面应力，$\\sigma_z=0$ |" % lame_open(RI)[3])
    s2 = lame_closed(RI)
    lines.append("| 闭口（端盖承压） | %.3f | %.3f | 轴向被端盖拉紧，$\\sigma_z=A$ |" % (s2[2], s2[3]))
    sz_ps = NU * (lame_open(RI)[1] + lame_open(RI)[0])
    st_, sr_ = lame_open(RI)[1], lame_open(RI)[0]
    vm_ps = math.sqrt(st_ ** 2 + sr_ ** 2 + sz_ps ** 2 - st_ * sr_ - sr_ * sz_ps - sz_ps * st_)
    lines.append("| 平面应变（两端轴向约束） | %.3f | %.3f | $\\sigma_z=\\nu(\\sigma_r+\\sigma_\\theta)$ |" % (sz_ps, vm_ps))
    lines.append("")
    lines.append("> 三者 von Mises 相差不到 1%，但 σ_z 完全不同。本练习采用**开口**条件，"
                 "对应 z=0 对称面 + 顶端自由面。\n")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    # ---- ASCII 控制台摘要 ----
    print("=== 005 Lame theory (open-end, sigma_z=0) ===")
    print("ri=%.1f ro=%.1f k=%.2f p=%.1f MPa" % (RI, RO, K, P))
    print("A = %.6f MPa" % A)
    print("%6s %10s %10s %10s %10s" % ("r", "sig_r", "sig_th", "vonMises", "u_r"))
    for r in rs:
        s1, s2_, s3, v = lame_open(r)
        print("%6.1f %10.3f %10.3f %10.3f %10.6f" % (r, s1, s2_, v, u_radial(r)))
    print("---")
    print("bore: sig_th=%.3f  sig_r=%.3f  vonMises=%.3f  (7p/3=%.3f)" % (st, sr, vm, 7 * P / 3))
    print("outer: sig_th=%.3f  vonMises=%.3f" % (sto, vmo))
    print("u_r bore=%.6f mm  outer=%.6f mm" % (u_radial(RI), u_radial(RO)))
    print("closed-end: sig_z=%.3f  vonMises=%.3f" % (s2[2], s2[3]))
    print("plane-strain: sig_z=%.3f  vonMises=%.3f" % (sz_ps, vm_ps))
    print("written -> %s" % OUT)


if __name__ == "__main__":
    main()