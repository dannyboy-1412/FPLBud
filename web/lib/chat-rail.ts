/** Width and open state of the chat sidebar. Both live on the root element, so they apply before first paint. */

const STATE_KEY = "fplbud.chat.rail";
const WIDTH_KEY = "fplbud.chat.rail.width";
const STATE_ATTRIBUTE = "data-chat-rail";
const WIDTH_PROPERTY = "--chat-rail-width";

export const RAIL_MIN = 220;
export const RAIL_MAX = 480;
export const RAIL_STEP = 16;
/** Dragging narrower than this closes the sidebar. */
const COLLAPSE_BELOW = 150;
/** The conversation always keeps at least this much. The same number is in globals.css. */
const STAGE_MIN = 560;

export type Rail = { collapsed: boolean; width: number | null };

export function railMax(viewport: number): number {
  return Math.max(RAIL_MIN, Math.min(RAIL_MAX, viewport - STAGE_MIN));
}

export function clampRail(width: number, viewport: number): number {
  return Math.round(Math.min(railMax(viewport), Math.max(RAIL_MIN, width)));
}

/** What the sidebar becomes when its edge is dragged to `width`. Closing keeps the width it had. */
export function draggedRail(width: number, viewport: number, before: Rail): Rail {
  if (width < COLLAPSE_BELOW) return { collapsed: true, width: before.width };
  return { collapsed: false, width: clampRail(width, viewport) };
}

export function applyRail(rail: Rail): void {
  const root = document.documentElement;
  if (rail.collapsed) root.setAttribute(STATE_ATTRIBUTE, "collapsed");
  else root.removeAttribute(STATE_ATTRIBUTE);
  if (rail.width != null) root.style.setProperty(WIDTH_PROPERTY, `${rail.width}px`);
}

export function currentRail(): Rail {
  const root = document.documentElement;
  const width = Number.parseInt(root.style.getPropertyValue(WIDTH_PROPERTY), 10);
  return {
    collapsed: root.getAttribute(STATE_ATTRIBUTE) === "collapsed",
    width: Number.isNaN(width) ? null : width,
  };
}

export function saveRail(rail: Rail): void {
  try {
    window.localStorage.setItem(STATE_KEY, rail.collapsed ? "collapsed" : "open");
    if (rail.width != null) window.localStorage.setItem(WIDTH_KEY, String(rail.width));
  } catch {
    /* storage unavailable */
  }
}

/** Runs before first paint, so a saved width never flashes at the default one. */
export const RAIL_BOOT_SCRIPT = `(function(){
  try {
    var root = document.documentElement;
    if (localStorage.getItem(${JSON.stringify(STATE_KEY)}) === "collapsed") root.setAttribute(${JSON.stringify(STATE_ATTRIBUTE)}, "collapsed");
    var width = localStorage.getItem(${JSON.stringify(WIDTH_KEY)});
    if (/^\\d{2,4}$/.test(width || "")) root.style.setProperty(${JSON.stringify(WIDTH_PROPERTY)}, width + "px");
  } catch (e) {}
})();`;
