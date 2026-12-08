"""The plant drawing: one 240 x 250 SVG cell per unit, side by side, with steel running through it."""

from __future__ import annotations

from base64 import b64encode

from ..schema import UNITS

DARK, MID, LIGHT, PALE = "#2b363f", "#5d6c78", "#9aa8b3", "#cbd3d9"
HOT, GLOW, RED_HOT = "#f0641e", "#ffb14a", "#b8401a"
FLOOR = 222


def _rect(x, y, w, h, fill, extra="") -> str:
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" {extra}/>'


def _circle(x, y, r, fill, extra="") -> str:
    return f'<circle cx="{x}" cy="{y}" r="{r}" fill="{fill}" {extra}/>'


def _path(d, fill="none", extra="") -> str:
    return f'<path d="{d}" fill="{fill}" {extra}/>'


def _eaf() -> str:
    s = _rect(206, 34, 10, 188, MID) + _rect(92, 34, 120, 8, MID)                                  # mast and electrode arm
    s += "".join(_rect(x, 26, 9, 118, DARK) for x in (94, 116, 138))
    s += _path("M44 122 Q120 78 196 122 Z", LIGHT) + _rect(40, 120, 160, 9, MID)
    s += _path("M46 129 H194 V164 Q194 206 120 206 Q46 206 46 164 Z", DARK)
    s += _path("M60 152 H180 V162 Q180 194 120 194 Q60 194 60 162 Z", HOT) + _rect(60, 149, 120, 7, GLOW)
    s += "".join(_path(f"M{x} 136 l-4 8 h6 l-4 8", "none", f'stroke="{GLOW}" stroke-width="2.5"') for x in (99, 121, 143))
    return s + _path("M70 198 L60 222 H84 L90 204 Z M170 198 L180 222 H156 L150 204 Z", MID)


def _lf() -> str:
    s = _rect(30, 50, 9, 172, MID) + _rect(30, 50, 124, 8, MID)
    s += "".join(_rect(x, 44, 7, 92, DARK) for x in (103, 117, 131))
    s += _path("M72 112 Q120 88 168 112 Z", LIGHT) + _rect(66, 111, 108, 8, MID)
    s += _path("M70 119 H170 L161 206 H79 Z", DARK) + _path("M82 138 H158 L151 195 H89 Z", HOT) + _rect(82, 135, 76, 6, GLOW)
    s += "".join(_circle(x, y, r, GLOW) for x, y, r in ((112, 182, 3), (122, 168, 4), (115, 154, 3), (129, 180, 2.5), (126, 150, 2.5)))
    s += _rect(58, 146, 14, 12, LIGHT) + _rect(168, 146, 14, 12, LIGHT) + _rect(70, 206, 100, 7, MID)
    return s + _circle(86, 217, 5, DARK) + _circle(154, 217, 5, DARK)


def _caster() -> str:
    s = _rect(22, 104, 8, 118, PALE) + _rect(130, 104, 8, 118, PALE) + _rect(16, 102, 128, 6, MID)    # platform
    s += _path("M50 22 H106 L101 66 H55 Z", DARK) + _path("M58 33 H98 L95 58 H61 Z", HOT) + _rect(75, 66, 6, 12, GLOW)
    s += _path("M38 76 H122 L114 96 H46 Z", DARK) + _path("M48 81 H112 L108 90 H52 Z", HOT) + _rect(76, 96, 5, 12, GLOW)
    strand = "M78 120 V128 Q78 204 158 204 H240"
    s += _path(strand, "none", f'stroke="{HOT}" stroke-width="13"')
    s += _path(strand, "none", f'stroke="{GLOW}" stroke-width="3" class="steel"')
    s += _rect(62, 106, 9, 28, MID) + _rect(85, 106, 9, 28, MID)
    s += "".join(_circle(x, y, 5, MID) for x, y in ((67, 144), (91, 142), (73, 165), (96, 158), (86, 184), (107, 172), (105, 202),
                                                    (124, 184), (130, 214), (144, 192), (160, 216), (190, 216), (220, 216), (172, 192)))
    return s + _rect(200, 168, 5, 30, MID) + _rect(192, 162, 21, 8, DARK)                              # cutting torch


def _reheat() -> str:
    s = _path("M40 112 L45 18 H65 L70 112 Z", LIGHT) + _rect(43, 34, 24, 7, MID) + _rect(42, 50, 26, 7, MID)
    s += _rect(16, 110, 208, 104, DARK) + _rect(10, 104, 220, 10, MID) + _rect(28, 130, 184, 72, "#4a2a1d")
    for x in (94, 138, 182):
        s += _rect(x - 7, 88, 14, 18, MID) + _path(f"M{x - 8} 130 Q{x} 168 {x + 8} 130 Z", GLOW)
    s += "".join(_rect(x, 182, 24, 11, c) for x, c in ((34, "#7d3a26"), (64, "#95391d"), (94, RED_HOT), (124, "#d4521b"), (154, HOT), (184, "#ff8a35")))
    s += _rect(28, 195, 184, 4, LIGHT) + _rect(0, 198, 16, 8, RED_HOT) + _rect(224, 198, 16, 8, HOT)
    return s + "".join(_rect(x, 214, 10, 8, MID) for x in (30, 80, 130, 180, 204))


def _mill() -> str:
    s = _rect(0, 199, 186, 5, HOT) + _path("M0 201.5 H186", "none", f'stroke="{GLOW}" stroke-width="2" class="steel"')
    for x in (28, 70, 112, 154):
        s += _path(f"M{x - 17} 222 V108 H{x + 17} V222 H{x + 11} V116 H{x - 11} V222 Z", DARK) + _rect(x - 6, 96, 12, 14, MID)
        s += _circle(x, 151, 13, MID) + _circle(x, 151, 4, PALE) + _circle(x, 182, 12, LIGHT) + _circle(x, 182, 3.5, DARK)
        s += _circle(x, 213, 8.5, LIGHT) + _circle(x, 213, 2.5, DARK)
    s += _circle(206, 188, 32, RED_HOT)
    s += "".join(_circle(206, 188, r, "none", f'stroke="{c}" stroke-width="2"') for r, c in ((27, HOT), (21, HOT), (15, HOT)))
    return s + _circle(206, 188, 8, DARK)


def _utilities() -> str:
    s = _path("M52 208 Q84 130 70 62 H150 Q136 130 168 208 Z", LIGHT) + _path("M110 62 H150 Q136 130 168 208 H128 Q122 130 110 62 Z", "#8796a2")
    s += _rect(67, 56, 86, 8, MID) + "".join(_rect(x, 208, 6, 14, MID) for x in (56, 78, 100, 122, 144, 160))
    s += "".join(_circle(x, y, r, "#ffffff", 'opacity=".85"') for x, y, r in ((92, 42, 13), (112, 32, 17), (133, 40, 12)))
    s += _rect(168, 196, 36, 7, "#3f7ea6") + _circle(206, 203, 15, DARK) + _circle(206, 203, 6, PALE) + _rect(192, 216, 28, 6, MID)
    return s


CELLS = {"eaf": _eaf, "lf": _lf, "caster": _caster, "reheat": _reheat, "mill": _mill, "utilities": _utilities}


def plant_svg(faulty: set[str], running: bool) -> str:
    cells = "".join(f'<g transform="translate({240 * i} 0)">'
                    + (_rect(4, 0, 232, FLOOR, "#f6d5d1") if u in faulty else "") + CELLS[u]() + "</g>" for i, u in enumerate(UNITS))
    arrows = _path("M234 208 l10 7 l-10 7 M474 208 l10 7 l-10 7", "none", f'stroke="{MID}" stroke-width="3"')
    return _image(f'{_rect(0, FLOOR, 1440, 28, "#c3ccd3")}{_rect(0, FLOOR, 1440, 2, MID)}{cells}{arrows}', 1440, 250, "plant",
                  "Drawing of the plant", running)


def unit_svg(unit: str) -> str:
    return _image(CELLS[unit]() + _rect(0, FLOOR, 240, 2, MID), 240, 224, "one", "", False)


def _image(body: str, w: int, h: int, css_class: str, alt: str, running: bool) -> str:
    """As an <img>, because Streamlit removes inline SVG."""
    move = (".steel{animation:run 1.6s linear infinite}@keyframes run{to{stroke-dashoffset:-38}}"
            "@media (prefers-reduced-motion:reduce){.steel{animation:none}}") if running else ""
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
           f"<style>.steel{{stroke-dasharray:16 22}}{move}</style>{body}</svg>")
    return f'<img class="{css_class}" alt="{alt}" src="data:image/svg+xml;base64,{b64encode(svg.encode()).decode()}">'
