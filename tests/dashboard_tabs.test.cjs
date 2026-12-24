const { JSDOM } = require("jsdom");
const fs = require("fs");
const assert = require("node:assert/strict");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const base = path.join(__dirname, "../src/election_pipeline/dashboard/static/");
const { test } = require("node:test");

// A state's Senate race: its id names the seat's class (FL-US-SEN-3), so it is found, not built.
const isSenate = (id) => /^[A-Z]{2}-US-SEN-[123]$/.test(id);
const senateId = (payload, c) =>
  Object.keys(payload.states[c]?.races || {}).find(isSenate);

// The demo payloads of every state, as the page would fetch them (one slow Python call).
let demo;
const demoPayload = () => {
  demo ||= execFileSync(
    process.env.PYTHON || "python",
    [
      "-c",
      "import json; from fastapi.testclient import TestClient; from election_pipeline.dashboard.server import create_app; c = TestClient(create_app(demo=True)); n = c.get('/api/national').json(); print(json.dumps({'national': n, 'states': {k: c.get('/api/states/' + k).json() for k in n['states']}}))",
    ],
    { encoding: "utf8", maxBuffer: 10 * 1024 * 1024 },
  );
  return JSON.parse(demo);
};
// The page, loaded over those payloads (which the test may change before a refresh).
async function loadPage(t, payload) {
  const dom = new JSDOM(fs.readFileSync(base + "index.html", "utf8"), {
    runScripts: "outside-only",
    url: "http://localhost/",
  });
  t.after(() => dom.window.close());
  const w = dom.window;
  w.AbortSignal = AbortSignal;
  w.fetch = async (url) => {
    const body =
      url === "/api/national"
        ? payload.national
        : url.startsWith("/api/states/")
          ? payload.states[decodeURIComponent(url.slice(12))]
          : JSON.parse(fs.readFileSync(base + url.split("?")[0], "utf8"));
    return {
      ok: true,
      status: 200,
      json: async () => body,
      headers: { get: () => null },
    };
  };
  // The page reads today's date; hold it before the December 12 runoffs so they read as pending.
  const Real = w.Date;
  const pinned = new Real("2026-12-01T17:00:00Z").getTime();
  w.Date = class extends Real {
    constructor(...args) {
      super(...(args.length ? args : [pinned]));
    }
    static now() {
      return pinned;
    }
  };
  w.eval(fs.readFileSync(base + "app.js", "utf8"));
  const settle = () => new Promise((r) => setTimeout(r, 25));
  await settle();
  const d = w.document;
  const click = (s) => {
    assert(d.querySelector(s), s);
    d.querySelector(s).dispatchEvent(
      new w.MouseEvent("click", { bubbles: true }),
    );
  };
  return { w, d, click, settle };
}

// A seat held more than once (a special election beside the regular race, a runoff beside the
// November one) is shown as tabs, like the rounds of a ranked-choice race.
test("a seat with a special election or a runoff is shown as tabs", async (t) => {
  const payload = demoPayload();
  const { w, d, click, settle } = await loadPage(t, payload);
  const tabs = () =>
    [...d.querySelectorAll(".election-tabs button")].map((b) => [
      b.textContent,
      b.getAttribute("aria-selected"),
    ]);
  // A state with a Senate and a House race, none ranked-choice (whose panel shows rounds).
  const code = Object.keys(payload.national.coverage).find(
    (c) =>
      payload.national.coverage[c].some(isSenate) &&
      payload.national.coverage[c].some((id) => /-US-HOU-[0-9]{2}$/.test(id)) &&
      !Object.values(payload.states[c].races).some((r) => r.ranked_choice),
  );
  assert(code, "a demo state with a Senate race");
  const senate = senateId(payload, code);
  const house = payload.national.coverage[code].find(
    (id) => !/^[A-Z]{2}-(US-SEN|ST-GOV)/.test(id),
  );
  assert(house, "a demo state with a House race");

  // Without a special or runoff there are no tabs.
  click(`path[data-id="${code}"]`);
  await settle();
  assert.equal(d.querySelector("h1").textContent.length > 0, true);
  assert.deepEqual(tabs(), []);

  // The state's special Senate election appears in its payload: two tabs, the regular race first.
  const addRace = (id, seat, tab, baseTab, total) => {
    for (const races of [
      payload.national.states[code].races,
      payload.states[code].races,
    ]) {
      races[id] = JSON.parse(JSON.stringify(races[seat]));
      races[id].variant = { seat, tab };
      races[seat].variant = { seat, tab: baseTab };
      races[id].stats.total_votes.total = total;
    }
    payload.national.coverage[code].push(id);
  };
  addRace(senate + "-S", senate, "Special", "Regular", 424242);
  click("#refresh");
  await settle();
  assert.deepEqual(tabs(), [
    ["Regular", "true"],
    ["Special", "false"],
  ]);
  assert(!d.querySelector("#result-content").textContent.includes("424,242"));

  // Choosing the special shows that race, and the address holds the choice.
  click('.election-tabs [data-tab="Special"]');
  await settle();
  assert.deepEqual(tabs(), [
    ["Regular", "false"],
    ["Special", "true"],
  ]);
  assert(d.querySelector("#result-content").textContent.includes("424,242"));
  assert(w.location.hash.includes(senate + "-S"));
  click('.election-tabs [data-tab=""]');
  await settle();
  assert(!d.querySelector("#result-content").textContent.includes("424,242"));

  // A runoff of a House district is its tab; the district list still lists the district once.
  click('[data-office="house"]');
  await settle();
  const listed = d.querySelectorAll("#race-list button").length;
  assert(listed >= 1);
  addRace(house + "-R", house, "Runoff", "General", 717171);
  click("#refresh");
  await settle();
  assert.equal(
    d.querySelectorAll("#race-list button").length,
    listed,
    "a runoff is a tab of its district, not another district",
  );
  const active = [...d.querySelectorAll("#race-list button")].find((b) =>
    b.classList.contains("active"),
  );
  assert(active);
  click(
    `#race-list button:nth-child(${[...d.querySelectorAll("#race-list button")].findIndex((b) => b.textContent === house) + 1})`,
  );
  await settle();
  assert.deepEqual(tabs(), [
    ["General", "true"],
    ["Runoff", "false"],
  ]);
  click('.election-tabs [data-tab="Runoff"]');
  await settle();
  assert(
    d.querySelector("#result-content").textContent.includes("717,171"),
    JSON.stringify({
      tabs: tabs(),
      hash: w.location.hash,
      content: d.querySelector("#result-content").textContent.slice(0, 300),
    }),
  );
  assert.equal(
    d.querySelectorAll("#race-list button").length,
    listed,
    "the district list is unchanged while its runoff is shown",
  );
  // The seat, not the runoff, is the selected district in the list.
  assert.equal(
    [...d.querySelectorAll("#race-list button")]
      .filter((b) => b.classList.contains("active"))
      .map((b) => b.textContent)
      .join(),
    house,
  );
});

// A House seat nobody opposed (Florida's District 10) is listed as a seat: no ballot, no votes.
// The demo payloads cannot cover every Florida race, so a district of a demo state is taken off
// its ballot here; the definition's real seat is checked in tests/test_uncontested.py.
test("an uncontested seat is counted, drawn and explained", async (t) => {
  const payload = demoPayload();
  const district = (id) => /-US-HOU-[0-9]{2}$/.test(id);
  const code = Object.keys(payload.national.coverage).find(
    (c) =>
      !Object.values(payload.states[c].races).some((r) => r.ranked_choice) &&
      payload.national.coverage[c].filter(district).length >= 2,
  );
  assert(code, "a demo state with two House districts");
  const id = payload.national.coverage[code].find(district);
  const other = payload.national.coverage[code].find(
    (c) => district(c) && c !== id,
  );
  const seat = {
    winner: "Pat Example",
    party: "DEM",
    basis: "Unopposed, so not on the ballot.",
    source: "https://example.org/listing",
  };
  for (const states of [payload.national.states, payload.states]) {
    delete states[code].races[id];
    states[code].uncontested = { [id]: seat };
  }
  payload.national.coverage[code] = payload.national.coverage[code].filter(
    (c) => c !== id,
  );
  const { d, click, settle } = await loadPage(t, payload);
  click('[data-office="house"]');
  await settle();
  const feature = d.querySelector(`path[data-id="${id}"]`);
  assert(feature, "the district is on the map");
  // Coloured by its winner's party, marked, and named in its tooltip.
  assert.equal(feature.dataset.status, "DEM");
  assert.equal(feature.dataset.uncontested, "true");
  const tip = feature.querySelector("title").textContent;
  assert(tip.includes("Pat Example") && tip.includes("unopposed"), tip);
  // The count includes it and says so.
  const label = d.querySelector("#coverage-label").textContent;
  assert(label.includes("(1 uncontested)"), label);
  // A count of one is singular.
  assert(!/\b1 (covered )?races\b/.test(label), label);
  // The national panel counts it too, and its winner's party takes the lead.
  const summary = d.querySelector("#result-content .empty").textContent;
  const total = label.match(/(\d+) races for this office/)[1];
  assert(
    summary.startsWith(`${total} covered races (1 uncontested)`),
    `${summary} / ${label}`,
  );
  assert(Number(d.querySelector(".score strong").textContent) >= 1);
  // Opening it explains it, links the official source, and lists it among the state's seats.
  click(`path[data-id="${id}"]`);
  await settle();
  assert.equal(
    d.querySelector("h1").textContent,
    payload.national.states[code].name,
  );
  const panel = d.querySelector("#result-content");
  assert(panel.textContent.includes("Pat Example (DEM) · unopposed"));
  assert(panel.textContent.includes("No votes were cast or counted"));
  assert.equal(panel.querySelector("a").href, seat.source);
  const listed = [...d.querySelectorAll("#race-list button")].map(
    (b) => b.textContent,
  );
  assert(listed.includes(`${id} · unopposed`), listed.join());
  assert(listed.includes(other), listed.join());
  // A contested district of the same state is unchanged: no marker, its own results.
  click(`path[data-id="${other}"]`);
  await settle();
  assert.equal(
    d.querySelector(`path[data-id="${other}"]`).dataset.uncontested,
    undefined,
  );
  assert(!d.querySelector("#result-content").textContent.includes("unopposed"));
});

// Chosen on the national panel, a tab redraws the map for that kind of election: a state that
// holds one is coloured by it, and every other seat is drawn as holding none.
test("the national map follows the election chosen", async (t) => {
  const payload = demoPayload();
  // Florida and Ohio hold special Senate elections already (they are in the Special tab too).
  const alone = (c) =>
    payload.states[c]?.races?.[senateId(payload, c)]?.variant?.only;
  const standing = Object.keys(payload.national.coverage).filter(alone).length;
  const covered = Object.keys(payload.national.coverage).filter(
    (c) =>
      payload.national.coverage[c].some(isSenate) &&
      !alone(c) &&
      payload.states[c]?.races &&
      !Object.values(payload.states[c].races).some((r) => r.ranked_choice),
  );
  assert(covered.length >= 2, "two demo states with a Senate race");
  const [code, other] = covered;
  const senate = senateId(payload, code);
  for (const races of [
    payload.national.states[code].races,
    payload.states[code].races,
  ]) {
    races[senate + "-S"] = JSON.parse(JSON.stringify(races[senate]));
    races[senate + "-S"].variant = { seat: senate, tab: "Special" };
    races[senate].variant = { seat: senate, tab: "Regular" };
    races[senate + "-S"].stats.total_votes.total = 424242;
  }
  payload.national.coverage[code].push(senate + "-S");
  const { w, d, click, settle } = await loadPage(t, payload);
  const bar = () =>
    [...d.querySelectorAll(".election-tabs button")].map((b) => [
      b.textContent,
      b.getAttribute("aria-selected"),
    ]);
  const status = (id) =>
    d.querySelector(`path[data-id="${id}"]`).dataset.status;
  assert.notEqual(status(code), "not_in_tab");
  assert.deepEqual(bar(), [
    ["Regular", "true"],
    ["Special", "false"],
  ]);
  assert.notEqual(status(other), "not_in_tab");
  const count = () =>
    d.querySelector("#result-content .empty").textContent.split(" ")[0];
  assert(Number(count()) >= 2);

  // The special: its state is drawn by it, every other seat holds none.
  click('.election-tabs [data-tab="Special"]');
  await settle();
  assert.deepEqual(bar(), [
    ["Regular", "false"],
    ["Special", "true"],
  ]);
  assert.notEqual(status(code), "not_in_tab");
  assert.equal(status(other), "not_in_tab");
  assert.equal(count(), String(1 + standing));
  assert(w.location.hash.endsWith("/Special"), w.location.hash);

  // Opening the state shows its special race; the state's own tabs agree.
  click(`path[data-id="${code}"]`);
  await settle();
  assert(d.querySelector("#result-content").textContent.includes("424,242"));
  assert.deepEqual(
    [...d.querySelectorAll(".election-tabs button")].map((b) => [
      b.textContent,
      b.getAttribute("aria-selected"),
    ]),
    [
      ["Regular", "false"],
      ["Special", "true"],
    ],
  );

  // Another office starts from its regular election.
  click('[data-office="house"]');
  await settle();
  assert.equal(w.location.hash.includes("Special"), false);
  assert.equal(d.querySelectorAll(".election-tabs").length, 0);
});

// A special election with no regular race beside it (Florida's and Ohio's Senate seats) keeps its
// ordinary ID, says what it is in the payload (variant.only), and is in the default view and the
// Special tab, no other.
test("a state whose only Senate race is a special election is in the default view and its own tab", async (t) => {
  const payload = demoPayload();
  // Florida and Ohio are such states already where the demo has their data.
  const alone = (c) =>
    payload.states[c]?.races?.[senateId(payload, c)]?.variant?.only;
  const standing = Object.keys(payload.national.coverage).filter(alone).length;
  const covered = Object.keys(payload.national.coverage).filter(
    (c) =>
      payload.national.coverage[c].some(isSenate) &&
      !alone(c) &&
      payload.states[c]?.races &&
      !Object.values(payload.states[c].races).some((r) => r.ranked_choice),
  );
  assert(covered.length >= 2, "two demo states with a Senate race");
  const [code, other] = covered;
  const senate = senateId(payload, code);
  for (const races of [
    payload.national.states[code].races,
    payload.states[code].races,
  ]) {
    races[senate].kind = "special";
    races[senate].variant = { seat: senate, tab: "Special", only: true };
    races[senate].stats.total_votes.total = 424242;
  }
  const { w, d, click, settle } = await loadPage(t, payload);
  const bar = () =>
    [...d.querySelectorAll(".election-tabs button")].map((b) => [
      b.textContent,
      b.getAttribute("aria-selected"),
    ]);
  const status = (id) =>
    d.querySelector(`path[data-id="${id}"]`).dataset.status;
  const count = () =>
    d.querySelector("#result-content .empty").textContent.split(" ")[0];

  // The default view shows it: it is its state's one Senate election, as every other
  // state's race is theirs.
  assert.deepEqual(bar(), [
    ["Regular", "true"],
    ["Special", "false"],
  ]);
  assert.notEqual(status(code), "not_in_tab");
  assert.notEqual(status(other), "not_in_tab");

  // The Special tab draws it (and any other special seat) by its race, and no regular state.
  click('.election-tabs [data-tab="Special"]');
  await settle();
  assert.deepEqual(bar(), [
    ["Regular", "false"],
    ["Special", "true"],
  ]);
  assert.notEqual(status(code), "not_in_tab");
  assert.equal(status(other), "not_in_tab");
  assert.equal(count(), String(1 + standing));
  assert(w.location.hash.endsWith("/Special"), w.location.hash);

  // Opening the state shows its race; the state holds one election, so there is no bar at all.
  click(`path[data-id="${code}"]`);
  await settle();
  assert(d.querySelector("#result-content").textContent.includes("424,242"));
  assert.equal(d.querySelectorAll(".variant-tabs").length, 0);
  // With no tab to say so, the title says it is a special election.
  assert(
    d.querySelector("#result-title").textContent.endsWith("Special election"),
    d.querySelector("#result-title").textContent,
  );
});

// From the day a runoff is held the page opens on it, until a tab is chosen; before that day it
// opens on the regular election. In a state the same tabs are there, and the map moves with them.
function louisiana(payload, day) {
  for (const races of [
    payload.national.states.LA.races,
    payload.states.LA.races,
  ])
    for (const id of ["LA-US-HOU-05-R", "LA-US-HOU-06-R"]) {
      assert(races[id], id);
      races[id].variant.date = day;
    }
}
test("each seat opens on its current race: a held runoff, else its regular race", async (t) => {
  const payload = demoPayload();
  louisiana(payload, "2000-01-01"); // already held
  const { d, click, settle } = await loadPage(t, payload);
  click('[data-office="house"]');
  await settle();
  const selected = () =>
    [...d.querySelectorAll(".election-tabs button")].find(
      (b) => b.getAttribute("aria-selected") === "true",
    ).textContent;
  const status = (id) =>
    d.querySelector(`path[data-id="${id}"]`).dataset.status;
  // A seat's two races are told apart by their totals, in the district's tooltip.
  const total = (id) =>
    payload.national.states.LA.races[id].stats.total_votes.total;
  const votes = (id) => `${total(id).toLocaleString("en-US")} votes`;
  const tip = (id) =>
    d.querySelector(`path[data-id="${id}"] title`).textContent;
  const shows = (seat, race) => tip(seat).includes(votes(race));
  // The districts with a held runoff open on it; every other seat on its regular race.
  assert.equal(selected(), "General");
  assert(shows("LA-US-HOU-05", "LA-US-HOU-05-R"));
  assert(shows("LA-US-HOU-06", "LA-US-HOU-06-R"));
  assert(shows("LA-US-HOU-01", "LA-US-HOU-01"));
  assert.notEqual(status("LA-US-HOU-01"), "not_in_tab");
  // The Runoff tab draws only the runoffs.
  click('.election-tabs [data-tab="Runoff"]');
  await settle();
  assert.equal(status("LA-US-HOU-01"), "not_in_tab");
  // Choosing the general election sticks: every seat shows its regular race, and a refresh
  // does not take it back to the runoff.
  click('.election-tabs [data-tab=""]');
  await settle();
  assert.equal(selected(), "General");
  assert(shows("LA-US-HOU-05", "LA-US-HOU-05"));
  click("#refresh");
  await settle();
  assert.equal(selected(), "General");
  assert(shows("LA-US-HOU-05", "LA-US-HOU-05"));
  // Another office starts from its own default again.
  click('[data-office="senate"]');
  await settle();
  assert.equal(
    d.querySelectorAll(".election-tabs [aria-selected=true]").length > 0,
    true,
  );
});
test("before the runoff is held the page opens on the regular election", async (t) => {
  const payload = demoPayload();
  louisiana(payload, "2999-12-31"); // not yet held
  const { d, click, settle } = await loadPage(t, payload);
  click('[data-office="house"]');
  await settle();
  const selected = [...d.querySelectorAll(".election-tabs button")].find(
    (b) => b.getAttribute("aria-selected") === "true",
  ).textContent;
  assert.equal(selected, "General");
});
test("a state opens each of its seats on its current race", async (t) => {
  const payload = demoPayload();
  louisiana(payload, "2000-01-01"); // already held
  const { d, click, settle } = await loadPage(t, payload);
  click('[data-office="house"]');
  await settle();
  click('path[data-id="LA-US-HOU-01"]');
  await settle();
  const races = payload.states.LA.races;
  const tip = (id) =>
    d.querySelector(`path[data-id="${id}"] title`).textContent;
  const votes = (id) =>
    `${races[id].stats.total_votes.total.toLocaleString("en-US")} votes`;
  assert(tip("LA-US-HOU-05").includes(votes("LA-US-HOU-05-R")));
  assert(tip("LA-US-HOU-01").includes(votes("LA-US-HOU-01")));
  // Opening a district shows the race its colour came from.
  click('path[data-id="LA-US-HOU-05"]');
  await settle();
  const top = races["LA-US-HOU-05-R"].stats.total_votes.candidates[0].votes;
  const shown = d.querySelector("#result-content").textContent;
  assert(shown.includes(top.toLocaleString("en-US")), shown);
});
test("a state's election tabs switch its map", async (t) => {
  const payload = demoPayload();
  louisiana(payload, "2999-12-31");
  const { w, d, click, settle } = await loadPage(t, payload);
  click('[data-office="house"]');
  await settle();
  click('path[data-id="LA-US-HOU-01"]');
  await settle();
  const tabs = () =>
    [...d.querySelectorAll(".election-tabs button")].map((b) => [
      b.textContent,
      b.getAttribute("aria-selected"),
    ]);
  const status = (id) =>
    d.querySelector(`path[data-id="${id}"]`).dataset.status;
  // One bar, the state's: the general election, then the runoff. The seat has none of its own.
  assert.equal(d.querySelectorAll(".variant-tabs").length, 1);
  assert.deepEqual(tabs(), [
    ["General", "true"],
    ["Runoff", "false"],
  ]);
  assert.notEqual(status("LA-US-HOU-01"), "not_in_tab");
  click('.election-tabs [data-tab="Runoff"]');
  await settle();
  assert.deepEqual(tabs(), [
    ["General", "false"],
    ["Runoff", "true"],
  ]);
  // The map moved with the tab: only the two districts with a runoff are drawn by it.
  assert.notEqual(status("LA-US-HOU-05"), "not_in_tab");
  assert.notEqual(status("LA-US-HOU-06"), "not_in_tab");
  assert.equal(status("LA-US-HOU-01"), "not_in_tab");
  assert(w.location.hash.endsWith("/Runoff"), w.location.hash);
});
// Keyboard and screen-reader use (WCAG 2.1.1, 2.4.3, 2.2.2, 4.1.3).
test("tabs take arrow keys, focus survives a redraw, updates can pause", async (t) => {
  const payload = demoPayload();
  const { w, d, click, settle } = await loadPage(t, payload);
  const key = (el, k) =>
    el.dispatchEvent(new w.KeyboardEvent("keydown", { key: k, bubbles: true }));
  const office = (o) => d.querySelector(`[data-office="${o}"]`);
  // One tab stop per tab list: the selected tab.
  assert.equal(office("senate").tabIndex, 0);
  assert.equal(office("house").tabIndex, -1);
  office("senate").focus();
  key(office("senate"), "ArrowRight");
  await settle();
  assert.equal(office("house").getAttribute("aria-selected"), "true");
  assert.equal(d.activeElement, office("house"));
  assert.equal(office("house").tabIndex, 0);
  key(office("house"), "Home");
  await settle();
  assert.equal(office("senate").getAttribute("aria-selected"), "true");
  // A region chosen from the keyboard: the state's map replaces it, so focus goes to the results.
  const code = Object.keys(payload.national.coverage).find(
    (c) =>
      payload.national.coverage[c].some(isSenate) &&
      payload.states[c].county_detail !== false &&
      !payload.states[c].county_collection,
  );
  const region = d.querySelector(`path[data-id="${code}"]`);
  region.focus();
  click(`path[data-id="${code}"]`);
  await settle();
  assert.equal(d.activeElement, d.querySelector("#result-title"));
  assert(
    d
      .querySelector("#announce")
      .textContent.includes(payload.national.states[code].name),
  );
  // A county chosen from the keyboard keeps focus on its redrawn region.
  const county = d.querySelector("path.feature.clickable");
  const id = county.dataset.id;
  county.focus();
  click(`path[data-id="${id}"]`);
  await settle();
  assert.equal(d.activeElement.dataset.id, id);
  assert.notEqual(d.activeElement, county, "the region was redrawn");
  // Automatic updates can be paused and resumed.
  click("#auto-refresh");
  assert.equal(
    d.querySelector("#auto-refresh").textContent.trim(),
    "Resume automatic updates",
  );
  assert.equal(
    d.querySelector("#connection").textContent,
    "Automatic updates paused",
  );
  click("#auto-refresh");
  await settle();
  assert.equal(
    d.querySelector("#auto-refresh").textContent.trim(),
    "Pause automatic updates",
  );
});
