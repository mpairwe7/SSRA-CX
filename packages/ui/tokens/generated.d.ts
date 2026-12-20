export declare const SSRA_THEME_STORAGE_KEY: string;
export declare const SSRA_THEMES: readonly ("light" | "dark" | "high-contrast")[];
export declare const SSRA_THEME_COLORS: Readonly<
  Record<"light" | "dark" | "high-contrast", string>
>;
export type SsraPaletteKey =
  | "accent"
  | "accentPill"
  | "accentSoft"
  | "avatarBg"
  | "avatarInk"
  | "bad"
  | "border0"
  | "border1"
  | "border2"
  | "canvas"
  | "card"
  | "focus"
  | "ghostActive"
  | "ghostHover"
  | "glow"
  | "good"
  | "inset"
  | "popover"
  | "primary"
  | "primaryHover"
  | "primaryInk"
  | "railActive"
  | "railBg"
  | "railCurrent"
  | "railField"
  | "railFieldHover"
  | "railHover"
  | "railMuted"
  | "railText"
  | "rowHover"
  | "scrim"
  | "surface2"
  | "surface3"
  | "surface4"
  | "switchOff"
  | "switchOnKnob"
  | "text0"
  | "text1"
  | "text2"
  | "text3"
  | "tooltipBg"
  | "tooltipInk"
  | "warn";
export declare const SSRA_PALETTE: Readonly<
  Record<"dark" | "high-contrast", Readonly<Record<SsraPaletteKey, string>>>
>;
export declare const SSRA_TOKENS_CSS: string;
