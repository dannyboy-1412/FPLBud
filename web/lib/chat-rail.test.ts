import vm from "node:vm";
import { describe, expect, it } from "vitest";
import { RAIL_BOOT_SCRIPT, clampRail, draggedRail } from "./chat-rail";

function boot(stored: Record<string, string>) {
  const attributes: Record<string, string> = {};
  const style: Record<string, string> = {};
  vm.runInNewContext(RAIL_BOOT_SCRIPT, {
    localStorage: { getItem: (key: string) => stored[key] ?? null },
    document: {
      documentElement: {
        setAttribute: (name: string, value: string) => (attributes[name] = value),
        style: { setProperty: (name: string, value: string) => (style[name] = value) },
      },
    },
  });
  return { attributes, style };
}

describe("chat sidebar", () => {
  it("stays between its limits and leaves room for the conversation", () => {
    expect(clampRail(300.4, 1440)).toBe(300);
    expect(clampRail(180, 1440)).toBe(220);
    expect(clampRail(900, 1440)).toBe(480);
    expect(clampRail(900, 1024)).toBe(464);
  });

  it("closes when dragged well past its narrowest, and keeps its width for reopening", () => {
    const before = { collapsed: false, width: 340 };
    expect(draggedRail(190, 1440, before)).toEqual({ collapsed: false, width: 220 });
    expect(draggedRail(100, 1440, before)).toEqual({ collapsed: true, width: 340 });
  });

  it("restores the saved sidebar before first paint", () => {
    expect(boot({ "fplbud.chat.rail": "collapsed", "fplbud.chat.rail.width": "340" })).toEqual({
      attributes: { "data-chat-rail": "collapsed" },
      style: { "--chat-rail-width": "340px" },
    });
    expect(boot({ "fplbud.chat.rail": "open", "fplbud.chat.rail.width": "1px;color:red" })).toEqual({
      attributes: {},
      style: {},
    });
  });
});
