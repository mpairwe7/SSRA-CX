#!/usr/bin/env python3
"""Deterministic W3C DTCG 2025.10 token generator with WCAG 2.2 AA & APCA Lc dual-contrast gate."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOKENS_PATH = ROOT / "packages" / "ui" / "tokens" / "ssra-design-tokens.tokens.json"
OUT_JS = ROOT / "packages" / "ui" / "tokens" / "generated.js"
OUT_DTS = ROOT / "packages" / "ui" / "tokens" / "generated.d.ts"
OUT_CSS = ROOT / "packages" / "ui" / "tokens" / "generated.css"

_HEX_6_RE = re.compile(r"^[0-9a-fA-F]{6}$")
_JS_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_GENERIC_FAMILIES = frozenset(
    {"sans-serif", "serif", "monospace", "system-ui", "-apple-system", "ui-monospace"}
)


def _format_css_color(token: dict[str, Any]) -> str:
    if token.get("$type") != "color" or "$value" not in token:
        raise ValueError(f"Expected DTCG color token, got {token!r}")
    val = token["$value"]
    if not isinstance(val, dict):
        raise ValueError(f"DTCG 2025.10 color $value must be an object, got {val!r}")
    if "hex" in val and isinstance(val["hex"], str):
        return val["hex"]
    comps = val.get("components")
    if (
        val.get("colorSpace") != "srgb"
        or not isinstance(comps, list)
        or len(comps) != 3
        or any(not isinstance(c, (int, float)) for c in comps)
    ):
        raise ValueError(f"Unsupported DTCG color value: {val!r}")
    r, g, b = (round(float(c) * 255) for c in comps)
    alpha = val.get("alpha", 1.0)
    if alpha < 1.0:
        return f"rgba({r}, {g}, {b}, {alpha:g})"
    return f"#{r:02X}{g:02X}{b:02X}"


def _format_css_dim(token: dict[str, Any]) -> str:
    if token.get("$type") != "dimension" or "$value" not in token:
        raise ValueError(f"Expected DTCG dimension token, got {token!r}")
    val = token["$value"]
    if (
        not isinstance(val, dict)
        or not isinstance(val.get("value"), (int, float))
        or val.get("unit") not in ("px", "rem")
    ):
        raise ValueError(f"DTCG 2025.10 dimension must be {{value, unit}}, got {val!r}")
    num = val["value"]
    num_str = str(int(num)) if isinstance(num, int) or num.is_integer() else str(num)
    return f"{num_str}{val['unit']}"


def _format_font_stack(token: dict[str, Any]) -> str:
    if token.get("$type") != "fontFamily" or not isinstance(token.get("$value"), list):
        raise ValueError(f"Expected DTCG fontFamily array token, got {token!r}")
    parts = [
        f'"{fam}"' if fam not in _GENERIC_FAMILIES and " " in fam else str(fam)
        for fam in token["$value"]
    ]
    return ", ".join(parts)


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if not _HEX_6_RE.fullmatch(cleaned):
        raise ValueError(f"Expected 6-digit hex color, got {hex_color!r}")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _srgb_channel_to_linear(channel: int) -> float:
    c = channel / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def wcag_contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    fr, fg, fb = _hex_to_rgb(fg_hex)
    br, bg, bb = _hex_to_rgb(bg_hex)
    lum_fg = (
        0.2126 * _srgb_channel_to_linear(fr)
        + 0.7152 * _srgb_channel_to_linear(fg)
        + 0.0722 * _srgb_channel_to_linear(fb)
    )
    lum_bg = (
        0.2126 * _srgb_channel_to_linear(br)
        + 0.7152 * _srgb_channel_to_linear(bg)
        + 0.0722 * _srgb_channel_to_linear(bb)
    )
    return (max(lum_fg, lum_bg) + 0.05) / (min(lum_fg, lum_bg) + 0.05)


def apca_lc(fg_hex: str, bg_hex: str) -> float:
    """Compute APCA 0.0.98G-4g signed lightness contrast (Lc)."""
    fr, fg, fb = _hex_to_rgb(fg_hex)
    br, bg, bb = _hex_to_rgb(bg_hex)

    def _y(r: int, g: int, b: int) -> float:
        y = (
            0.2126729 * (r / 255.0) ** 2.4
            + 0.7151522 * (g / 255.0) ** 2.4
            + 0.0721750 * (b / 255.0) ** 2.4
        )
        return y + (0.022 - y) ** 1.414 if y < 0.022 else y

    txt_y = _y(fr, fg, fb)
    bg_y = _y(br, bg, bb)
    if abs(bg_y - txt_y) < 0.0005:
        return 0.0
    if bg_y > txt_y:
        sapc = (bg_y**0.56 - txt_y**0.57) * 1.14
        return 0.0 if sapc < 0.1 else (sapc - 0.027) * 100.0
    sapc = (bg_y**0.65 - txt_y**0.62) * 1.14
    return 0.0 if sapc > -0.1 else (sapc + 0.027) * 100.0


def verify_dual_contrast(tokens: dict[str, Any]) -> list[str]:
    theme_tokens: dict[str, dict[str, Any]] = tokens["color"]["theme"]
    checks = [
        ("text0", "card", 4.5, 75.0),
        ("text1", "card", 4.5, 65.0),
        ("text2", "card", 4.5, 60.0),
        ("text3", "card", 4.5, 45.0),
        ("good", "card", 4.5, 45.0),
        ("warn", "card", 4.5, 45.0),
        ("bad", "card", 4.5, 45.0),
        ("accent", "card", 4.5, 45.0),
    ]
    failures: list[str] = []
    for mode in ("light", "dark", "high-contrast"):
        palette = theme_tokens[mode]
        expect_dark_bg = mode in ("dark", "high-contrast")
        extra_checks = (
            [
                ("text3", "surface4", 4.5, 45.0),
                ("railText", "railBg", 4.5, 75.0),
                ("railMuted", "railBg", 4.5, 45.0),
                ("primaryInk", "primary", 4.5, 60.0),
            ]
            if expect_dark_bg
            else []
        )
        for fg_key, bg_key, min_wcag, min_apca in [*checks, *extra_checks]:
            fg = _format_css_color(palette[fg_key])
            bg = _format_css_color(palette[bg_key])
            ratio = wcag_contrast_ratio(fg, bg)
            lc = apca_lc(fg, bg)
            if ratio < min_wcag:
                failures.append(f"{mode}:{fg_key}/{bg_key} WCAG {ratio:.2f}:1 < {min_wcag}:1")
            signed_ok = (-lc >= min_apca) if expect_dark_bg else (lc >= min_apca)
            if fg_key == "primaryInk" and mode == "high-contrast":
                signed_ok = lc >= min_apca
            if not signed_ok:
                failures.append(
                    f"{mode}:{fg_key}/{bg_key} APCA Lc {lc:.1f} failed polarity/{min_apca}"
                )
    return failures


def _assert_safe_css(css_text: str) -> None:
    lowered = css_text.lower()
    if "</style" in lowered or "<script" in lowered or "url(" in lowered:
        raise ValueError("Unsafe CSS sequence detected in generated token stylesheet")


def render_outputs(tokens: dict[str, Any]) -> tuple[str, str, str]:
    theme_raw = tokens["color"]["theme"]
    light_raw = theme_raw["light"]
    theme_colors = {
        mode: _format_css_color(theme_raw[mode]["canvas"])
        for mode in ("light", "dark", "high-contrast")
    }
    runtime_palette = {
        mode: {k: _format_css_color(v) for k, v in theme_raw[mode].items()}
        for mode in ("dark", "high-contrast")
    }
    storage_key = str(tokens["meta"]["storageKey"]["$value"])
    themes = [t.strip() for t in str(tokens["meta"]["themes"]["$value"]).split(",")]
    spacing = tokens["spacing"]
    offsets = tokens["opticalOffset"]
    density = tokens["density"]
    typo = tokens["typography"]
    lh = typo["lineHeight"]

    def _dim_map(d: dict[str, Any]) -> list[str]:
        card_pad_y = _format_css_dim(d["cardPadY"])
        card_pad_x = _format_css_dim(d["cardPadX"])
        row_pad_y = _format_css_dim(d["rowPadY"])
        row_pad_x = _format_css_dim(d["rowPadX"])
        return [
            f"  --ops-band: {_format_css_dim(d['band'])};",
            f"  --ops-grid-gap: {_format_css_dim(d['gridGap'])};",
            f"  --ops-card-pad: {card_pad_y} {card_pad_x};",
            f"  --ops-row-pad: {row_pad_y} {row_pad_x};",
            f"  --ops-row-h: {_format_css_dim(d['rowH'])};",
            f"  --ops-cell-py: {_format_css_dim(d['cellPy'])};",
            f"  --ops-cell-px: {_format_css_dim(d['cellPx'])};",
            f"  --ops-control-h: {_format_css_dim(d['controlH'])};",
            f"  --ops-topbar-h: {_format_css_dim(d['topbarH'])};",
            f"  --ops-icon-size: {_format_css_dim(d['iconSize'])};",
            f"  --ops-table-font: {_format_css_dim(d['tableFont'])};",
        ]

    def _wrap_css_prop(name: str, value: str) -> str:
        line = f"  {name}: {value};"
        if len(line) <= 100:
            return line
        parts = value.split(", ")
        out: list[str] = [f"  {name}:"]
        current = "   "
        for idx, part in enumerate(parts):
            suffix = "," if idx < len(parts) - 1 else ";"
            candidate = f"{current} {part}{suffix}"
            if len(candidate) > 100 and current.strip():
                out.append(current.rstrip())
                current = f"    {part}{suffix}"
            else:
                current = candidate
        out.append(current.rstrip())
        return "\n".join(out)

    css_lines = [
        ":root {",
        _wrap_css_prop("--ops-font-sans", _format_font_stack(typo["fontSansLtr"])),
        _wrap_css_prop("--ops-font-sans-rtl", _format_font_stack(typo["fontSansRtl"])),
        _wrap_css_prop("--ops-font-mono", _format_font_stack(typo["fontMono"])),
        *[f"  --space-{k}: {_format_css_dim(v)};" for k, v in spacing.items()],
        f"  --offset-icon-text: {_format_css_dim(offsets['iconText'])};",
        f"  --offset-badge-nudge: {_format_css_dim(offsets['badgeNudge'])};",
        f"  --offset-border-align: {_format_css_dim(offsets['borderAlign'])};",
        f"  --lh-tight: {lh['tight']['$value']};",
        f"  --lh-heading: {lh['heading']['$value']};",
        f"  --lh-section: {lh['section']['$value']};",
        f"  --lh-card: {lh['card']['$value']};",
        f"  --lh-body: {lh['body']['$value']};",
        f"  --lh-data: {lh['data']['$value']};",
        f"  --lh-meta: {lh['meta']['$value']};",
        f"  --lh-rtl-body: {lh['rtlBody']['$value']};",
        f"  --lh-rtl-data: {lh['rtlData']['$value']};",
        f"  --lh-rtl-meta: {lh['rtlMeta']['$value']};",
        f"  --bg-0: {_format_css_color(light_raw['canvas']).lower()};",
        f"  --ops-panel: {_format_css_color(light_raw['card']).lower()};",
        f"  --ops-inset: {_format_css_color(light_raw['inset']).lower()};",
        f"  --text-0: {_format_css_color(light_raw['text0']).lower()};",
        f"  --text-1: {_format_css_color(light_raw['text1']).lower()};",
        f"  --text-2: {_format_css_color(light_raw['text2']).lower()};",
        f"  --text-3: {_format_css_color(light_raw['text3']).lower()};",
        f"  --ops-good-ink: {_format_css_color(light_raw['good']).lower()};",
        f"  --ops-warn-ink: {_format_css_color(light_raw['warn']).lower()};",
        f"  --ops-bad-ink: {_format_css_color(light_raw['bad']).lower()};",
        f"  --accent: {_format_css_color(light_raw['accent']).lower()};",
        f"  --ops-focus: {_format_css_color(light_raw['focus']).lower()};",
        *_dim_map(density["default"]),
        "}",
        ':root[data-density="compact"] {',
        *_dim_map(density["compact"]),
        "}",
        ':root[data-density="comfortable"] {',
        *_dim_map(density["comfortable"]),
        "}",
        "",
    ]
    css_block = "\n".join(css_lines)
    _assert_safe_css(css_block)

    def _js_key(key: str) -> str:
        return key if _JS_IDENT_RE.fullmatch(key) else json.dumps(key)

    def _js_obj(obj: dict[str, Any], indent: int = 0) -> str:
        pad = "  " * indent
        inner = "  " * (indent + 1)
        items: list[str] = []
        for k, v in obj.items():
            val = _js_obj(v, indent + 1) if isinstance(v, dict) else json.dumps(v)
            items.append(f"{inner}{_js_key(k)}: {val},")
        return "{\n" + "\n".join(items) + f"\n{pad}}}"

    css_literal = (
        "'"
        + css_block.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        + "'"
    )
    js_lines = [
        f"export const SSRA_THEME_STORAGE_KEY = {json.dumps(storage_key)};",
        f"export const SSRA_THEMES = {json.dumps(themes)};",
        f"export const SSRA_THEME_COLORS = {_js_obj(theme_colors)};",
        f"export const SSRA_PALETTE = {_js_obj(runtime_palette)};",
        "export const SSRA_TOKENS_CSS =",
        f"  {css_literal};",
        "",
    ]
    palette_keys = sorted(runtime_palette["dark"].keys())
    palette_union = "\n".join(f'  | "{k}"' for k in palette_keys)
    dts_lines = [
        "export declare const SSRA_THEME_STORAGE_KEY: string;",
        'export declare const SSRA_THEMES: readonly ("light" | "dark" | "high-contrast")[];',
        "export declare const SSRA_THEME_COLORS: Readonly<",
        '  Record<"light" | "dark" | "high-contrast", string>',
        ">;",
        "export type SsraPaletteKey =",
        f"{palette_union};",
        "export declare const SSRA_PALETTE: Readonly<",
        '  Record<"dark" | "high-contrast", Readonly<Record<SsraPaletteKey, string>>>',
        ">;",
        "export declare const SSRA_TOKENS_CSS: string;",
        "",
    ]
    return "\n".join(js_lines), "\n".join(dts_lines), css_block


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if generated files drift.")
    args = parser.parse_args()

    tokens = json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
    failures = verify_dual_contrast(tokens)
    if failures:
        sys.stderr.write("Dual WCAG 2.2 AA / APCA Lc token contrast failures:\n")
        for f in failures:
            sys.stderr.write(f"  - {f}\n")
        raise SystemExit(1)

    js_text, dts_text, css_text = render_outputs(tokens)
    outputs = [(OUT_JS, js_text), (OUT_DTS, dts_text), (OUT_CSS, css_text)]
    if args.check:
        drifted = [
            str(path.relative_to(ROOT))
            for path, expected in outputs
            if not path.exists() or path.read_text(encoding="utf-8") != expected
        ]
        if drifted:
            raise SystemExit(
                f"Design token artifact drift detected ({', '.join(drifted)}); run tools/build_design_tokens.py"
            )
        print("W3C DTCG 2025.10 tokens & dual WCAG 2.2 AA / APCA Lc contrast check passed.")
        return

    for path, content in outputs:
        path.write_text(content, encoding="utf-8")
    print(f"Generated {len(outputs)} token artifacts and verified WCAG 2.2 AA + APCA Lc contrast.")


if __name__ == "__main__":
    main()
