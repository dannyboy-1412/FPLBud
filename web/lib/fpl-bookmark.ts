/**
 * Runs on the FPL site when the manager clicks their bookmark. FPL shows the lineup for the next
 * deadline only to the signed-in manager, so it is read there and sent here without the login.
 *
 * Kept as text because the build may rewrite a function so that it no longer runs on its own.
 * The payload is read by parseSyncHash in lineup.ts.
 */
const SEND_LINEUP = `async (site) => {
  if (location.hostname !== "fantasy.premierleague.com") {
    location.href = "https://fantasy.premierleague.com/my-team";
    return;
  }
  try {
    let token = "";
    for (const store of [localStorage, sessionStorage]) {
      for (const key of Object.keys(store)) {
        if (key.startsWith("oidc.user:")) token = token || JSON.parse(store.getItem(key)).access_token || "";
      }
    }
    const read = async (path) => {
      const response = await fetch("/api/" + path, {
        headers: token ? { "X-Api-Authorization": "Bearer " + token } : {},
      });
      if (!response.ok) throw new Error(response.status);
      return response.json();
    };
    const entry = (await read("me/")).player.entry;
    const team = await read("my-team/" + entry + "/");
    const money = team.transfers || {};
    const chip = (team.chips || []).find((row) => row.status_for_entry === "active");
    const lineup = {
      at: Date.now(),
      entry,
      picks: team.picks.map((p) => [
        p.element,
        p.position,
        p.is_captain ? 1 : p.is_vice_captain ? 2 : 0,
        p.selling_price,
      ]),
      bank: money.bank,
      ft: money.limit == null ? null : Math.max(0, money.limit - (money.made || 0)),
      chip: chip ? chip.name : null,
    };
    location.href = site + "/sync#" + encodeURIComponent(JSON.stringify(lineup));
  } catch (error) {
    alert("FPLBud couldn't read your team. Sign in to FPL, refresh this page and try again.");
  }
}`;

export function bookmarkHref(site: string): string {
  return `javascript:${encodeURIComponent(`(${SEND_LINEUP})(${JSON.stringify(site)});void 0`)}`;
}
