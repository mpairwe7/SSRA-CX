import {
  SSRA_PALETTE,
  SSRA_THEME_COLORS,
  SSRA_THEME_STORAGE_KEY,
  SSRA_THEMES,
  SSRA_TOKENS_CSS,
} from "./tokens/generated.js";

export { SSRA_PALETTE, SSRA_THEME_COLORS, SSRA_THEME_STORAGE_KEY, SSRA_THEMES, SSRA_TOKENS_CSS };

function escapeScriptJson(value) {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

/** Sets `data-theme` and `theme-color` metas before first paint. */
export function renderThemeBootstrapScript() {
  const validMap = Object.fromEntries(SSRA_THEMES.map((t) => [t, 1]));
  return `(function(){try{var d=document.documentElement,ok=${escapeScriptJson(validMap)},t=null;try{t=localStorage.getItem(${escapeScriptJson(SSRA_THEME_STORAGE_KEY)});if(t!=="system"&&!ok[t]){var s=JSON.parse(localStorage.getItem("ssra-chat-store-v2")||"null");t=s&&s.theme;if(!ok[t])t=localStorage.getItem("ssra-ops-theme");}}catch(e){}if(!ok[t]){var m=window.matchMedia;t=m&&m("(prefers-contrast: more)").matches?"high-contrast":m&&m("(prefers-color-scheme: light)").matches?"light":"dark";}d.setAttribute("data-theme",t);var c=${escapeScriptJson(SSRA_THEME_COLORS)}[t],ms=document.querySelectorAll('meta[name="theme-color"]');for(var i=0;i<ms.length;i++)ms[i].setAttribute("content",c);}catch(e){}})();`;
}
