# -*- coding: utf-8 -*-
"""箭头与勾选标记必须**看得见**（offscreen）。

## 背景

用户报「所有的上下箭头包括勾选箭头怎么都看不见箭头」。实测两个真原因：

1. **下拉框**：QSS 用了 CSS 那种"用 border 拼三角形"的写法
   （`image: none; border-left/right/top: …`）—— **Qt 的 QSS 不支持**，
   实际只画出一个 4×5 的小方点；
2. **复选框**：`:checked` 只给了 `background: ACCENT`，**没给勾的图形**
   → 已勾选就是一块纯蓝方块，没有 ✓；三态（半选）同样没标记。

修法：把内联 SVG 落到 `data/ui_icons/`（Qt QSS 只认 `url(文件路径)`，
不支持 data URI），文件名带内容 hash 以绕开 Qt 的图片缓存。

本测试除了查样式表文本，**还直接查渲染像素** —— 因为这两个 bug 的共同点就是
"样式表看起来写了、屏幕上什么都没有"，只查文本会被骗过去。
"""
from __future__ import annotations
import os
import pathlib
import sys
import xml.etree.ElementTree as ET

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✔ " if cond else "  ✘ ") + name
          + (("  -- " + str(detail)) if detail and not cond else ""))


def main():
    from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QRadioButton,
                                   QVBoxLayout, QWidget)
    app = QApplication.instance() or QApplication([])
    import ui.style as st
    from ui.style import install_theme, QSS, T
    install_theme(app)

    print("== A. 图标资源真的生成了、且是合法 SVG ==")
    names = ("_ICON_CHEV_DOWN", "_ICON_CHEV_UP", "_ICON_CHECK", "_ICON_DASH",
             "_ICON_CHEV_DOWN_MUTED", "_ICON_CHEV_UP_MUTED")
    for nm in names:
        p = getattr(st, nm, "")
        check("%s 有路径" % nm, bool(p), p)
        if not p:
            continue
        f = pathlib.Path(p)
        check("%s 文件存在" % nm, f.exists(), p)
        if f.exists():
            try:
                root = ET.fromstring(f.read_text(encoding="utf-8"))
                check("%s 是合法 SVG" % nm, root.tag.endswith("svg"), root.tag)
            except Exception as e:
                check("%s 是合法 SVG" % nm, False, e)

    print("== B. 文件名带内容 hash（改 token 不会吃到 Qt 图片缓存）==")
    a = st._icon("probe", '<svg xmlns="http://www.w3.org/2000/svg"/>')
    b = st._icon("probe", '<svg xmlns="http://www.w3.org/2000/svg" width="2"/>')
    check("内容不同 → 路径不同", a != b, (a, b))
    check("同名同内容 → 路径稳定",
          st._icon("probe", '<svg xmlns="http://www.w3.org/2000/svg"/>') == a)
    check("路径是正向斜杠（QSS url() 要求）", "\\" not in a, a)

    print("== C. 样式表不再用 Qt 不支持的三角形写法 ==")
    combo_rule = QSS[QSS.index("QComboBox::down-arrow"):][:400]
    check("下拉箭头给了真图形 url(...)", "url(" in combo_rule, combo_rule[:120])
    check("不再 image: none", "image: none" not in combo_rule, combo_rule[:120])
    check("不再用 border 拼三角形", "border-top: 5px solid" not in QSS)

    print("== D. 勾选/半选/数字框都有图形 ==")
    chk = QSS[QSS.index("QCheckBox::indicator:checked"):][:300]
    check("已勾选有勾的图形", "image: url(" in chk, chk[:120])
    check("半选态有横杠图形", "indeterminate" in QSS and "_ICON_DASH" in QSS
          or "image: url(" in QSS[QSS.index("indeterminate"):][:300])
    for rule in ("QSpinBox::up-arrow", "QSpinBox::down-arrow"):
        seg = QSS[QSS.index(rule):][:300]
        check("%s 给了图形" % rule, "url(" in seg, seg[:100])

    print("== E. 渲染像素：勾选处必须出现白色勾 ==")
    # 这个 bug 的特征是"样式写了、屏幕没有"，所以必须看像素。
    cb = QCheckBox("x")
    cb.setChecked(True)
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.addWidget(cb)
    host.resize(120, 60)
    host.show()
    for _ in range(12):
        app.processEvents()
    def _probe(cb):
        """返回 (指示器区域内的主色像素数, 近白像素数)。

        注意：**未勾选的指示器底色本来就是白色**（`background: SURFACE`），
        所以不能只看"白像素多少"；也不该只看中心一个像素 —— 白勾正好穿过中心。
        可靠判据是"主色像素数"：勾选后被 ACCENT 填满 → 蓝色像素一大片；
        未勾选只有一圈灰边框 → 几乎没有蓝色像素。
        """
        img = cb.grab().toImage()
        blue = white = 0
        for yy in range(0, min(img.height(), 26)):
            for xx in range(0, min(img.width(), 22)):
                c = img.pixelColor(xx, yy)
                if c.blue() > 150 and c.red() < 120 and c.green() < 160:
                    blue += 1
                elif c.red() > 200 and c.green() > 200 and c.blue() > 200:
                    white += 1
        return blue, white

    for _ in range(8):
        app.processEvents()
    blue_on, white_on = _probe(cb)
    check("勾选后指示器被主色填满（修前也只有蓝色，这条是基线）",
          blue_on >= 40, "蓝色像素=%d" % blue_on)
    check("勾选后出现白色勾像素（修前为 0）", white_on >= 6, "白色像素=%d" % white_on)
    check("白色勾不会铺满整块（说明是勾不是白底）", white_on <= 140, white_on)

    cb.setChecked(False)
    for _ in range(8):
        app.processEvents()
    blue_off, _w = _probe(cb)
    check("未勾选时没有主色填充（空白框）", blue_off < 10, "蓝色像素=%d" % blue_off)

    print("\n== E2. 单选钮选中态必须有**实心内芯**（用户报『选择样式被遮挡』）==")
    # 曾经的 bug：`QRadioButton::indicator:checked { border: 4px solid ACCENT;
    # background: SURFACE; }` —— 16px 盒子里粗边框把内芯挤成近白色，
    # 在白色对话框上就是一个"空心圈"，用户读成"没选中/被盖住了"。
    # 实测：修前选中态中心像素 = #ffffff（纯白）；修后 = ACCENT 蓝。
    # 判据用 `_probe` 的"主色像素数"：空心圈只有一圈蓝 → 蓝像素少且中心是白；
    # 实心点会有一簇连续蓝像素**落在中心**。
    rb = QRadioButton("单选一")
    rb2 = QRadioButton("单选二")
    rb_off = QRadioButton("单独一个")
    host_rb = QWidget()
    _vrb = QVBoxLayout(host_rb)
    _vrb.addWidget(rb)
    _vrb.addWidget(rb2)
    host_rb.resize(220, 80)
    host_rb.show()
    rb.setChecked(True)
    for _ in range(12):
        app.processEvents()

    def _indicator_pixels(w, tol=40):
        """只量**该单选钮自己的指示器**区域（控件最左 22px），别把兄弟控件算进来。

        踩过的坑：把两个 radio 放进同一个 host 再 `host.grab()`，
        量到的会是"整行两个指示器"——第二个的选中态会污染第一个的统计。
        """
        img = w.grab().toImage()
        import ui.style as _st
        acc = _st.T.ACCENT.lstrip("#")
        ar, ag, ab = (int(acc[i:i + 2], 16) for i in (0, 2, 4))
        blue = white = 0
        for yy in range(img.height()):
            for xx in range(min(img.width(), 22)):
                c = img.pixelColor(xx, yy)
                if c.red() > 200 and c.green() > 200 and c.blue() > 200:
                    white += 1
                elif (abs(c.red() - ar) <= tol and abs(c.green() - ag) <= tol
                      and abs(c.blue() - ab) <= tol):
                    blue += 1
        cx, cy = 9, img.height() // 2
        return blue, white, img.pixelColor(cx, cy).name()

    def _center_is_accent(w, tol=40):
        """指示器正中心是不是主色（空心圈的判据就是中心为白）。"""
        _b, _w, cname = _indicator_pixels(w, tol)
        import ui.style as _st
        ar, ag, ab = (int(_st.T.ACCENT.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
        r, g, b = (int(cname[i:i + 2], 16) for i in (1, 3, 5))
        return (abs(r - ar) <= tol and abs(g - ag) <= tol
                and abs(b - ab) <= tol), cname

    ok_center, cname = _center_is_accent(rb)
    check("选中态指示器中心是主色（修前是 #ffffff 空心圈）", ok_center, cname)

    blue_rb_on, white_rb_on, _cn = _indicator_pixels(rb)
    check("选中态主色像素成簇（>=25，空心圈仅一圈细边）",
          blue_rb_on >= 25, "蓝色像素=%d" % blue_rb_on)
    check("选中态白色像素明显少于复选框那次的『空心』量",
          white_rb_on < 200, "白色像素=%d" % white_rb_on)

    # 未选中态要单独用一个 host 装**一个** radio：
    # QRadioButton 在 autoExclusive 组里不能被 `setChecked(False)` 取消
    # （只能靠选中兄弟项切换）——放同一组里根本量不到真正的未选中态。
    host_rb_off = QWidget()
    QVBoxLayout(host_rb_off).addWidget(rb_off)
    host_rb_off.resize(220, 40)
    host_rb_off.show()
    rb_off.setChecked(False)
    for _ in range(10):
        app.processEvents()
    blue_rb_off, _w2, cname_off = _indicator_pixels(rb_off)
    check("未选中时没有主色内芯", blue_rb_off < 10, "蓝色像素=%d" % blue_rb_off)
    ok_off, _c2 = _center_is_accent(rb_off)
    check("未选中时中心不是主色", not ok_off, cname_off)

    rb.setChecked(True)
    rb.setEnabled(False)
    for _ in range(8):
        app.processEvents()
    # 禁用+选中：内芯要留下来（否则回退到 :disabled 规则 → 又变空心圈）
    img_d = rb.grab().toImage()
    cnt_d = 0
    for yy in range(img_d.height()):
        for xx in range(min(img_d.width(), 22)):
            c = img_d.pixelColor(xx, yy)
            # 禁用芯色 TEXT_DISABLED #b4bac2
            if abs(c.red() - 0xB4) < 26 and abs(c.green() - 0xBA) < 26 and abs(c.blue() - 0xC2) < 26:
                cnt_d += 1
    check("禁用但仍选中时内芯仍可见（不留空心圈）", cnt_d >= 10, "芯像素=%d" % cnt_d)
    rb.setEnabled(True)

    print("== F. 下拉框箭头也是真图形（不是小方点）==")
    combo = QComboBox()
    combo.addItems(["选项一", "选项二"])
    host2 = QWidget()
    QVBoxLayout(host2).addWidget(combo)
    host2.resize(160, 60)
    host2.show()
    for _ in range(12):
        app.processEvents()
    ci = combo.grab().toImage()
    # 箭头在右侧 ~24px；找非背景的中灰像素（TEXT_SUB #5b6470）
    marks = 0
    for yy in range(0, ci.height()):
        for xx in range(max(0, ci.width() - 26), ci.width()):
            c = ci.pixelColor(xx, yy)
            if c.red() < 160 and c.green() < 160 and c.blue() < 170:
                marks += 1
    check("下拉箭头有可见笔画（修前只有几个像素的方点）", marks >= 8,
          "中灰像素=%d，控件宽=%d" % (marks, ci.width()))

    print("== G. 数字框上下按钮：不能重叠、不能反向 ==")
    # 曾经的坑：QSS 写了 `height: 50%` —— **Qt 的 QSS 不支持百分比**，把它当成 50 像素。
    # 于是上下按钮各自盖满整个控件、互相重叠，两个箭头画在同一处，
    # 糊成一个像"+"的团，且上下位置看起来是反的（用户报"所有按钮都是加，箭头位置反了"）。
    from PySide6.QtWidgets import QSpinBox, QStyle, QStyleOptionSpinBox
    check("QSS 里没有非法的百分比取值（Qt 会当像素）",
          not any(": 50%;" in ln or ":100%;" in ln.replace(" ", "")
                  for ln in QSS.splitlines()),
          [ln.strip() for ln in QSS.splitlines() if "%" in ln and ";" in ln][:4])
    sp = QSpinBox()
    sp.setRange(0, 99)
    sp.setValue(7)
    sp.resize(120, 34)
    sp.show()
    for _ in range(10):
        app.processEvents()
    opt = QStyleOptionSpinBox()
    sp.initStyleOption(opt)
    sty = sp.style()
    up = sty.subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxUp, sp)
    dn = sty.subControlRect(QStyle.CC_SpinBox, opt, QStyle.SC_SpinBoxDown, sp)
    check("上按钮在上（y 更小）", up.y() < dn.y(), (up.y(), dn.y()))
    check("两按钮不重叠", up.y() + up.height() <= dn.y() + 1,
          (up.y(), up.height(), dn.y()))
    check("按钮不超出控件高度", up.height() <= sp.height() and dn.height() <= sp.height(),
          (up.height(), dn.height(), sp.height()))
    # 图片映射也不能反：up 用 chevron-up、down 用 chevron-down
    seg = QSS[QSS.index("QSpinBox::up-arrow"):]
    seg = seg[:seg.index("}") + 1]
    check("up-arrow 用的是朝上图形", "chevron-up" in seg, seg[:110])
    seg2 = QSS[QSS.index("QSpinBox::down-arrow"):]
    seg2 = seg2[:seg2.index("}") + 1]
    check("down-arrow 用的是朝下图形", "chevron-down" in seg2, seg2[:110])
    sp.close()

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
