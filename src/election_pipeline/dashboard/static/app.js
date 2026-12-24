const $ = (id) => document.getElementById(id);
const ns = "http://www.w3.org/2000/svg";
const offices = {
  senate: "U.S. Senate",
  house: "U.S. House",
  governor: "Governor",
};
const methodNames = {
  total_votes: "All reported votes",
  election_day: "Election Day",
  early_voting: "Early in person",
  absentee_by_mail: "Absentee by mail",
  provisional: "Provisional",
  absentee_combined: "Absentee (combined)",
  post_election: "Post-election (late mail)",
  mail: "Mail ballots",
  in_person: "In person",
  // Arizona's own groups, named as it names them.
  early_ballot: "Early ballots",
  early_ars_16_579: "Early (A.R.S. 16-579)",
  late_early: "Late early",
};
// Fills are the theme's tokens (app.css), so the map follows light and dark.
const colors = {
  DEM: "var(--dem)",
  REP: "var(--rep)",
  OTHER: "var(--other)",
  awaiting_votes: "var(--awaiting)",
  no_election: "var(--no-election)",
  not_in_tab: "var(--no-election)",
  not_covered: "url(#uncovered)",
  awaiting_certified: "url(#awaiting-certified)",
  tie: "url(#tie)",
  UNKNOWN: "url(#tie)",
  unavailable: "url(#unavailable)",
  partial: "url(#partial)",
};
const descriptions = {
  awaiting_votes: "Covered · awaiting votes",
  no_election: "No election for this office",
  not_in_tab: "No election of this kind for this seat",
  not_covered: "Election held · outside our coverage",
  awaiting_certified: "Election held · awaiting certified results",
  tie: "Tied vote",
  UNKNOWN: "Leading candidate party unavailable",
  unavailable: "Published data unavailable",
  partial: "Partial county coverage · statewide lead unavailable",
  DEM: "Democratic lead",
  REP: "Republican lead",
  OTHER: "Other party lead",
};
const number = (n) => n.toLocaleString("en-US");
const date = (value) =>
  value ? new Date(value).toLocaleString() : "Unavailable";
// Today's calendar day (YYYY-MM-DD) in Eastern time, which the election dates are kept in.
const today = () =>
  new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" });
// "Runoff pending · December 12" for a race whose November count goes to a runoff, until the
// runoff's day: from then on its own tab holds the count.
const runoffText = (code, race) => {
  const day = data.states[code]?.races?.[race]?.runoff;
  if (!day || day <= today()) return "";
  // The date is a calendar day: read and printed in UTC so no time zone shifts it.
  const when = new Date(day + "T00:00:00Z").toLocaleDateString("en-US", {
    month: "long",
    day: "numeric",
    timeZone: "UTC",
  });
  return `Runoff pending · ${when}`;
};
const view = {
  office: "senate",
  scope: "US",
  race: null,
  county: null,
  // The election shown beside the regular one (a special election, a runoff), or null.
  tab: null,
  method: "total_votes",
};
// Whether a tab was chosen (or came in the address): until one is, each seat shows its current
// race: its runoff from the day it is held, else its regular race (see currentRace).
let tabChosen = false;
// The selected round tab of each ranked-choice race (see roundTabs).
const roundTab = {};
let data,
  details = {},
  geometry = {},
  currentFeatures = [],
  etag,
  fetching = false,
  stale = false,
  autoRefresh = true,
  announced = "",
  zoom = 1;
const element = (tag, text, className) => {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (className) e.className = className;
  return e;
};
function readLocation() {
  let parts;
  try {
    parts = location.hash.slice(1).split("/").map(decodeURIComponent);
  } catch {
    parts = [];
  }
  const [office, scope, race, county, tab] = parts;
  view.office = offices[office] ? office : "senate";
  view.scope =
    scope && (scope === "US" || data?.coverage[scope]) ? scope : "US";
  view.race = race || null;
  view.county = county || null;
  view.tab = tab || null;
  tabChosen = !!tab;
  view.method = "total_votes";
}
function writeLocation() {
  const hash = [
    view.office,
    view.scope,
    view.race || "",
    view.county || "",
    view.tab || "",
  ]
    .map(encodeURIComponent)
    .join("/")
    .replace(/\/+$/, "");
  if (location.hash.slice(1) !== hash) history.pushState(null, "", "#" + hash);
}
// A seat held more than once (a special election, or a runoff beside the November
// race) is shown as tabs, one per race. A race's variant names its seat and its tab.
function variantOf(code, id) {
  return data.states[code]?.races?.[id]?.variant;
}
function seatOf(code, id) {
  return variantOf(code, id)?.seat || id;
}
// A contest id is STATE-LEVEL-OFFICE[-NUMBER][-EXTRAS] (docs/architecture/contest-ids.md).
const officeOf = (id) =>
  /^[A-Z]{2}-US-SEN-/.test(id)
    ? "senate"
    : /^[A-Z]{2}-ST-GOV(-|$)/.test(id)
      ? "governor"
      : "house";
function inOffice(id) {
  return officeOf(id) === view.office;
}
// A contest id as people read it (MN-01, LA-05-R, AK-AL): the id's level and the office's code
// are for data; a banner naming a race that is not yet certified says the district.
function shortId(id) {
  const m =
    /^([A-Z]{2})-(?:US|ST)-(SEN|HOU|GOV)(?:-([0-9]+))?((?:-[SR])*)$/.exec(id);
  if (!m) return id;
  const seat = m[2] === "HOU" ? (m[3] === "00" ? "AL" : m[3]) : m[2];
  return `${m[1]}-${seat}${m[4]}`;
}
// The id of a state's Senate or governor race (a seat has one id; a special or runoff
// beside it is a tab of it).
function statewideSeat(code, office) {
  const ids = Object.keys(data.states[code]?.races || {});
  return (
    ids.find((id) => officeOf(id) === office && seatOf(code, id) === id) ||
    code + (office === "senate" ? "-US-SEN" : "-ST-GOV")
  );
}
// The seats a state's office covers: a special or runoff race is a tab of its seat.
function racesFor(code) {
  return (data.coverage[code] || []).filter(
    (id) => seatOf(code, id) === id && inOffice(id),
  );
}
// Seats nobody opposed (Florida's District 10): no ballot, no votes, listed as seats.
function uncontestedFor(code) {
  return Object.keys(data.states[code]?.uncontested || {}).filter(inOffice);
}
// Every seat of the office the page can show: those with results, then those without.
function seatsFor(code) {
  return [...racesFor(code), ...uncontestedFor(code)].sort();
}
function isSeat(code, id) {
  return (
    !!data.coverage[code]?.includes(id) || uncontestedFor(code).includes(id)
  );
}
// A tab names an election held beside the regular one: a special election, a runoff.
// Chosen on the map it shows each seat's race of that kind (view.tab); a seat with none
// is drawn as not holding one. The regular election is no tab (null).
// A special election with no regular race beside it (Florida's and Ohio's Senate seats) is
// the whole seat and only in its own tab (variant.only).
const tabOf = (code, id) =>
  variantOf(code, id)?.only
    ? variantOf(code, id).tab
    : id === seatOf(code, id)
      ? null
      : variantOf(code, id)?.tab || null;
// The elections of the office: across the country, or in one state (``only``).
function electionTabs(only) {
  const labels = new Set();
  let base = "Regular";
  for (const code of only ? [only] : Object.keys(data.coverage))
    for (const id of data.coverage[code] || []) {
      if (!inOffice(seatOf(code, id))) continue;
      const tab = tabOf(code, id);
      if (tab) labels.add(tab);
      else if (variantOf(code, id)?.tab) base = variantOf(code, id).tab;
    }
  return { base, labels: [...labels].sort() };
}
// The race a seat shows while no tab is chosen: its runoff from the day it is held (the count
// that is news then), else its regular race. Choosing the regular election's tab shows the
// regular race of every seat.
function currentRace(code, seat) {
  if (tabChosen) return seat;
  const held = (data.coverage[code] || []).find((id) => {
    const v = variantOf(code, id);
    return (
      id !== seat &&
      seatOf(code, id) === seat &&
      v?.tab === "Runoff" &&
      v.date &&
      v.date <= today()
    );
  });
  return held || seat;
}
// The race of a seat under the chosen tab: its current race with none chosen, null when the
// seat holds no election of that kind.
function raceInTab(code, seat) {
  const own = variantOf(code, seat);
  // A special-only seat is its state's one election of the office, so the default view shows
  // it as well as its own tab; any other tab holds none there.
  if (own?.only) return !view.tab || view.tab === own.tab ? seat : null;
  if (!view.tab) return currentRace(code, seat);
  return (
    (data.coverage[code] || []).find(
      (id) =>
        id !== seat &&
        seatOf(code, id) === seat &&
        variantOf(code, id)?.tab === view.tab,
    ) || null
  );
}
const partyGroup = (party) =>
  party === "DEM" || party === "REP" ? party : "OTHER";
const uncontestedText = (name, seat) =>
  `${name}: ${seat.winner} (${seat.party}) · unopposed, not on the ballot`;
// The race shown: its seat's regular race, or the tab chosen for the seat (view.race).
function raceFor(code) {
  const seat =
    view.office === "house"
      ? seatsFor(code).includes(seatOf(code, view.race))
        ? seatOf(code, view.race)
        : seatsFor(code)[0]
      : statewideSeat(code, view.office);
  const chosen =
    view.race || (view.tab || !tabChosen ? raceInTab(code, seat) : null);
  return chosen &&
    seatOf(code, chosen) === seat &&
    data.coverage[code]?.includes(chosen)
    ? chosen
    : seat;
}
// No election-night source is collected; results come from the certified canvass.
function awaitingCertified(code) {
  return (data.calendar.awaiting_certified || []).includes(code);
}
function isElection(code) {
  return (
    view.office === "house" ||
    data.calendar[view.office + "_states"].includes(code)
  );
}
// The round a ranked-choice race is shown at (its selected tab, the final round until
// one is chosen), or null for first choices and every other race.
function selectedRound(contest, race) {
  const ranked = contest?.ranked_choice;
  if (!ranked) return null;
  const tab = roundTab[race] || ranked.final_round;
  return tab === "first" ? null : tab;
}
// One round of a tabulation in the shape of a race's first-choice stats.
function roundStats(round) {
  const [first, second] = round.candidates;
  return {
    total: round.continuing,
    status: round.status,
    candidates: round.candidates,
    leader: round.leader,
    margin: second ? first.votes - second.votes : null,
    round: round.round,
  };
}
function statusFor(code, race, county = null) {
  if (!isElection(code)) return { status: "no_election" };
  const unopposed = data.states[code]?.uncontested?.[race];
  if (unopposed)
    return { status: partyGroup(unopposed.party), uncontested: unopposed };
  if (!(data.coverage[code] || []).includes(race))
    return {
      status: awaitingCertified(code) ? "awaiting_certified" : "not_covered",
    };
  const state = data.states[code];
  if (!state || state.availability !== "available")
    return { status: "unavailable" };
  const contest = state.races[race];
  if (county && state.county_detail === false) return { status: "unavailable" };
  // County detail arrives with the state's own snapshot; until then nothing is shown.
  if (county && !contest?.counties) return { status: "unavailable" };
  // The state hid a small count here for voter privacy; the county is left blank.
  if (county && contest?.county_privacy_masked && !contest.counties?.[county])
    return { status: "unavailable", masked: true };
  const feed = county ? state.county_feeds?.[county] : null;
  if (feed?.collection_status === "not_collected")
    return { status: "not_covered" };
  if (feed?.collection_status === "unavailable")
    return { status: "unavailable" };
  // A ranked-choice race is shown at its selected round wherever the state reports the
  // rounds for that place; a place without them shows its first choices.
  const round = selectedRound(contest, race);
  const rounds = round
    ? county
      ? contest.ranked_choice.counties?.[county]
      : contest.ranked_choice.rounds
    : null;
  const stats = rounds
    ? roundStats(rounds[round - 1])
    : county
      ? contest?.counties?.[county]?.stats[view.method]
      : contest?.stats[view.scope === "US" ? "total_votes" : view.method];
  // A House district from certified county recaps is partial while a county is missing.
  const incomplete = contest?.missing_counties
    ? contest.missing_counties.length > 0
    : !state.county_collection?.complete;
  if (!county && state.publication && state.county_collection && incomplete)
    return { status: "partial", stats };
  if (!state.publication || !stats || stats.total == null || stats.total === 0)
    return { status: "awaiting_votes", stats };
  return {
    status: stats.status === "tie" ? "tie" : stats.leader || "UNKNOWN",
    stats,
    staleCounty:
      feed?.collection_status === "stale" &&
      feed.acquisition !== "certified" &&
      feed.acquisition !== "final",
  };
}
async function loadGeometry(code) {
  if (geometry[code]) return true;
  try {
    const response = await fetch("/" + code.toLowerCase() + "-map.json");
    if (!response.ok) throw Error("Map unavailable");
    geometry[code] = await response.json();
    return true;
  } catch (error) {
    $("notice").textContent = "State map unavailable. Refresh to retry.";
    return false;
  }
}
// The national snapshot omits county detail; a state's full snapshot is loaded when it is
// viewed, with its own ETag so unchanged polls are 304s.
async function loadState(code) {
  const cached = details[code];
  const response = await fetch("/api/states/" + encodeURIComponent(code), {
    cache: "no-store",
    headers: cached?.etag ? { "If-None-Match": cached.etag } : {},
    signal: AbortSignal.timeout(10000),
  });
  const changed = response.status !== 304;
  if (changed) {
    if (!response.ok) throw Error("State unavailable");
    const state = await response.json();
    if (!state.races) throw Error("Invalid state snapshot");
    details[code] = { etag: response.headers.get("etag"), state };
  }
  if (details[code] && data.states[code]?.availability === "available")
    data.states[code] = { ...data.states[code], ...details[code].state };
  return changed;
}
async function loadDetail(code) {
  try {
    await loadState(code);
  } catch (error) {
    $("notice").textContent =
      "County detail is unavailable right now. Retrying automatically.";
  }
}
async function selectState(code, race = null) {
  if (!data.coverage[code] || !(await loadGeometry(code))) return;
  await loadDetail(code);
  view.scope = code;
  view.race = race;
  view.county = null;
  view.method = "total_votes";
  zoom = 1;
  writeLocation();
  render();
}
function selectedFeature(f) {
  if (view.scope === "US") return false;
  return view.office === "house"
    ? f.id === seatOf(view.scope, raceFor(view.scope))
    : f.id === view.county;
}
function featureStatus(f) {
  if (view.scope === "US") {
    const code = view.office === "house" ? f.state : f.id;
    const seat =
      view.office === "house" ? f.id : statewideSeat(code, view.office);
    const race = raceInTab(code, seat);
    if (race) return statusFor(code, race);
    return { status: isElection(code) ? "not_in_tab" : "no_election" };
  }
  if (
    data.states[view.scope].county_detail === false &&
    view.office !== "house"
  )
    return statusFor(view.scope, raceFor(view.scope));
  if (view.office === "house") {
    const race = raceInTab(view.scope, f.id);
    return race ? statusFor(view.scope, race) : { status: "not_in_tab" };
  }
  return statusFor(view.scope, raceFor(view.scope), f.id);
}
function activateFeature(f) {
  if (view.scope === "US") {
    if (view.office === "house" && !isSeat(f.state, f.id)) return;
    selectState(
      view.office === "house" ? f.state : f.id,
      view.office === "house" ? raceInTab(f.state, f.id) || f.id : null,
    );
  } else if (view.office === "house") {
    if (seatsFor(view.scope).includes(f.id)) {
      view.race = raceInTab(view.scope, f.id) || f.id;
      view.county = null;
      writeLocation();
      render();
    }
  } else {
    if (data.states[view.scope].county_detail === false) return;
    view.county = f.id;
    writeLocation();
    render();
  }
}
function drawMap() {
  const geo = geometry[view.scope];
  currentFeatures =
    view.scope === "US"
      ? view.office === "house"
        ? geo.districts
        : geo.states
      : view.office === "house"
        ? geo.districts
        : data.states[view.scope].county_detail === false
          ? [geo.outline]
          : geo.counties;
  const [x, y, w, h] = geo.viewBox;
  $("map").setAttribute(
    "viewBox",
    [
      x + (w * (1 - 1 / zoom)) / 2,
      y + (h * (1 - 1 / zoom)) / 2,
      w / zoom,
      h / zoom,
    ].join(" "),
  );
  $("map").setAttribute(
    "aria-label",
    `${view.scope === "US" ? "United States" : data.states[view.scope].name} ${offices[view.office]} results map`,
  );
  const shapes = document.createDocumentFragment(),
    labels = document.createDocumentFragment();
  for (const f of currentFeatures) {
    const result = featureStatus(f),
      p = document.createElementNS(ns, "path");
    const code =
      view.scope === "US"
        ? view.office === "house"
          ? f.state
          : f.id
        : view.scope;
    const clickable =
      view.scope === "US"
        ? view.office === "house"
          ? isSeat(f.state, f.id)
          : !!data.coverage[f.id]
        : view.office === "house"
          ? seatsFor(view.scope).includes(f.id)
          : data.states[view.scope].county_detail !== false;
    p.setAttribute("d", f.path);
    p.style.fill = colors[result.status];
    p.setAttribute(
      "class",
      "feature" +
        (clickable ? " clickable" : "") +
        (selectedFeature(f) ? " selected" : ""),
    );
    p.dataset.id = f.id;
    p.dataset.status = result.status;
    if (result.uncontested) p.dataset.uncontested = "true";
    if (result.staleCounty) p.dataset.stale = "true";
    const firstChoice =
      data.states[code]?.vote_basis === "first_choice_listed_candidates";
    const partial = data.states[code]?.county_collection;
    const partialText =
      result.status === "partial"
        ? ` · ${partial.with_results}/${partial.expected} counties with accepted counts`
        : "";
    const runoff = view.office === "house" ? runoffText(code, f.id) : "";
    const description = result.uncontested
      ? uncontestedText(f.name, result.uncontested)
      : `${f.name}: ${descriptions[result.status]}${runoff ? " · " + runoff : ""}${partialText}${result.staleCounty ? " · stale county source" : ""}${result.stats?.round ? " · ranked-choice round " + result.stats.round : firstChoice ? " · listed candidates, first choice only" : ""}${result.stats?.total ? " · " + number(result.stats.total) + " votes" : ""}`;
    const title = document.createElementNS(ns, "title");
    title.textContent = description;
    p.append(title);
    p.setAttribute("aria-label", description);
    p.setAttribute("role", clickable ? "button" : "img");
    if (clickable) p.setAttribute("tabindex", "0");
    p.addEventListener("click", () => activateFeature(f));
    p.addEventListener("keydown", (e) => {
      if (clickable && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault();
        activateFeature(f);
      }
    });
    p.addEventListener("pointermove", (e) => {
      const box = $("map-stage").getBoundingClientRect();
      $("tooltip").textContent = description;
      $("tooltip").hidden = false;
      $("tooltip").style.left =
        Math.min(e.clientX - box.left + 12, box.width - 200) + "px";
      $("tooltip").style.top = Math.max(0, e.clientY - box.top - 45) + "px";
    });
    p.addEventListener("pointerleave", () => {
      $("tooltip").hidden = true;
    });
    shapes.append(p);
    if (view.scope === "US" && view.office !== "house") {
      const t = document.createElementNS(ns, "text");
      // A state too small for its label has it off the coast, joined by a leader line.
      const [x, y] = f.callout || f.center;
      if (f.callout) {
        const leader = document.createElementNS(ns, "line");
        leader.setAttribute("x1", f.center[0]);
        leader.setAttribute("y1", f.center[1]);
        leader.setAttribute("x2", x - 3);
        leader.setAttribute("y2", y - 4);
        leader.setAttribute("class", "map-leader");
        labels.append(leader);
      }
      t.setAttribute("x", x);
      t.setAttribute("y", y);
      // A label on a party's fill is white, which reads better there than a dark label with a
      // halo; one off the coast (a callout) or on a light fill stays dark.
      const onFill =
        !f.callout && (result.status === "DEM" || result.status === "REP");
      t.setAttribute(
        "class",
        "map-label" +
          (f.callout ? " callout" : "") +
          (onFill ? " on-fill" : ""),
      );
      t.textContent = shortId(f.id);
      labels.append(t);
    }
  }
  $("shapes").replaceChildren(shapes);
  $("map-labels").replaceChildren(labels);
  $("tooltip").hidden = true;
}
function renderNationalPanel() {
  $("result-scope").textContent = "OUR COVERAGE";
  $("result-title").textContent = offices[view.office];
  $("result-subtitle").textContent = "United States · Reported leads only";
  $("result-runoff").hidden = true;
  const target = $("result-content");
  target.replaceChildren();
  const tabs = electionTabBar();
  if (tabs) target.append(tabs);
  let count = 0,
    uncontested = 0,
    waiting = 0,
    unavailable = 0,
    partial = 0;
  const leads = { DEM: 0, REP: 0, OTHER: 0 };
  for (const code of Object.keys(data.coverage))
    // Every seat of the office, those nobody opposed too: they have no results, but a known
    // winner, and the map draws them in that party's colour.
    for (const seat of seatsFor(code)) {
      const race = raceInTab(code, seat);
      if (!race) continue;
      count++;
      if (data.states[code]?.uncontested?.[seat]) uncontested++;
      const s = statusFor(code, race).status;
      if (s in leads) leads[s]++;
      else if (s === "unavailable") unavailable++;
      else if (s === "partial") partial++;
      else waiting++;
    }
  target.append(
    element(
      "p",
      `${count} covered ${count === 1 ? "race" : "races"}${uncontested ? ` (${uncontested} uncontested)` : ""} · ${waiting} awaiting votes or tied${partial ? " · " + partial + " with partial county coverage" : ""}${unavailable ? " · " + unavailable + " unavailable" : ""}`,
      "empty",
    ),
  );
  if (count) {
    const score = element("div", undefined, "score");
    for (const [party, label] of [
      ["DEM", "Democratic"],
      ["REP", "Republican"],
      ["OTHER", "Other"],
    ]) {
      const box = element("div");
      box.style.borderTopColor = colors[party];
      box.append(
        element("strong", String(leads[party])),
        element("span", label),
      );
      score.append(box);
    }
    target.append(score);
    target.append(
      element(
        "p",
        "Counts reflect only the races we cover. Partial county aggregates are excluded from party lead counts. These counts do not indicate chamber control or elected winners.",
        "empty",
      ),
    );
  } else
    target.append(
      element(
        "p",
        "We are not collecting governor results yet. The map shows which states have an election.",
        "empty",
      ),
    );
  for (const [code, state] of Object.entries(data.states)) {
    const ids = racesFor(code).filter((seat) => raceInTab(code, seat));
    const b = element("button", state.name, "state-card");
    b.dataset.card = code;
    b.append(
      element(
        "span",
        ids.length
          ? `${ids.length} covered ${ids.length === 1 ? "race" : "races"} · ${state.availability === "unavailable" ? "Data unavailable" : state.publication ? { test: "Test publication", official: "Official results" }[state.publication.status] || "Unofficial publication" : "Awaiting first publication"}`
          : isElection(code)
            ? descriptions[
                awaitingCertified(code) ? "awaiting_certified" : "not_covered"
              ]
            : "No election for this office",
      ),
    );
    b.addEventListener("click", () => selectState(code));
    target.append(b);
  }
}
function renderStatePanel() {
  const code = view.scope,
    state = data.states[code],
    race = raceFor(code),
    contest = state.races[race];
  $("result-scope").textContent = view.county
    ? "COUNTY RESULTS"
    : "STATE RESULTS";
  // A seat that is a special election and nothing else (Florida's and Ohio's Senate seats) has
  // no tab to say so: its title does.
  $("result-title").textContent =
    (view.office === "house"
      ? shortId(race) || offices[view.office]
      : offices[view.office]) +
    (contest?.kind === "special" ? " · Special election" : "");
  const county = contest?.counties?.[view.county];
  const feed = state.county_feeds?.[view.county];
  const partial = state.county_collection;
  if (!view.county && partial)
    $("result-scope").textContent = "COLLECTED COUNTY TOTALS";
  // A town (Vermont) or House district (Alaska) is named alone; a county is named as one.
  const unit =
    state.local_unit === "county" || !state.local_unit ? " County" : "";
  $("result-subtitle").textContent =
    (county || feed ? (county?.name || feed.name) + unit + " · " : "") +
    state.name;
  const runoff = view.office === "house" ? runoffText(code, race) : "";
  $("result-runoff").textContent = runoff;
  $("result-runoff").hidden = !runoff;
  const target = $("result-content");
  target.replaceChildren();
  // One bar: the state's elections to switch between, which the map and the open seat follow.
  // A state with one election has none; a seat held more than once there keeps its own.
  const tabs = electionTabBar(code) || variantTabs(code, race);
  if (tabs) target.append(tabs);
  const result = statusFor(code, race, view.county),
    stats = result.stats;
  if (result.uncontested) {
    const seat = result.uncontested;
    target.append(
      element(
        "p",
        `${seat.winner} (${seat.party}) · unopposed`,
        "uncontested-winner",
      ),
      element(
        "p",
        `${seat.basis} No votes were cast or counted for this seat.`,
        "uncontested-note",
      ),
    );
    const link = element("a", "Official candidate listing ↗", "text-button");
    link.href = seat.source;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    target.append(link);
    return;
  }
  if (result.status === "no_election") {
    target.append(
      element(
        "p",
        `${state.name} has no ${view.office === "governor" ? "governor" : "Senate"} election on November 3, 2026.`,
        "empty",
      ),
    );
    return;
  }
  if (result.status === "awaiting_certified") {
    target.append(
      element(
        "p",
        "This state's election-night results are not collected here. Its results will be added from the state's certified canvass.",
        "empty",
      ),
    );
    return;
  }
  if (result.status === "not_covered") {
    target.append(
      element(
        "p",
        feed?.collection_status === "not_collected"
          ? "This county source has not been collected. Its votes are unknown and excluded from the displayed aggregate."
          : "This office is outside our coverage in this state.",
        "empty",
      ),
    );
    return;
  }
  if (result.status === "unavailable") {
    target.append(
      element(
        "p",
        result.masked
          ? `${state.name} hid a small vote count in this county for voter privacy, so its county result for this race is not shown. The statewide total includes it.`
          : feed?.collection_status === "unavailable"
            ? "This county has no accepted report. Its votes are unknown and excluded from the displayed aggregate."
            : "Published results are unavailable. Retry shortly; this is not a zero-vote report.",
        "empty",
      ),
    );
    if (feed?.collection_status === "unavailable") {
      target.append(
        element(
          "p",
          "Last attempted check: " +
            date(feed.last_attempt_at) +
            ". " +
            (feed.issue === "review_required"
              ? "Changed scanned report requires review."
              : "County source check failed."),
          "empty",
        ),
      );
      if (feed.source_url) {
        const link = element("a", "Original county report ↗", "text-button");
        link.href = feed.source_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        target.append(link);
      }
    }
    return;
  }
  if (!state.publication) {
    target.append(
      element(
        "p",
        "Coverage is enabled. Awaiting the first validated publication.",
        "empty",
      ),
    );
    return;
  }
  const total = element("div", undefined, "total");
  const firstChoice = state.vote_basis === "first_choice_listed_candidates";
  const countyBasis = state.vote_basis === "covered_counties_named_candidates";
  // Wisconsin: each county's own results report, collected county by county.
  const collected = partial?.basis === "collected_county_reports";
  if (contest?.missing_counties && !view.county)
    target.append(
      element(
        "p",
        collected
          ? contest.missing_counties.length
            ? `PARTIAL · Summed from the counties' own results reports. Not yet collected: ${contest.missing_counties.join(", ")}.`
            : "Summed from every county's own results report."
          : contest.missing_counties.length
            ? `PARTIAL · Summed from certified county recaps. No certified recap yet for ${contest.missing_counties.join(", ")}.`
            : "Summed from every county's certified recap.",
        "empty",
      ),
    );
  else if (collected && !view.county)
    target.append(
      element(
        "p",
        `${partial.with_results} of ${partial.expected} counties collected, each from its own results report (its canvass where posted, otherwise its election-night results). ${partial.complete ? "Every county is in." : "This is a partial county aggregate, not a statewide total."}`,
        "empty",
      ),
    );
  else if (partial && !view.county)
    target.append(
      element(
        "p",
        `${partial.with_results} of ${partial.expected} counties have accepted counts; ${partial.certified || 0} certified county recaps, ${partial.current} sources currently confirmed, ${partial.manual || 0} manual snapshots, ${partial.stale - (partial.manual || 0) - (partial.certified || 0)} stale, ${partial.unavailable} unavailable. This is a partial county aggregate, not a statewide total.`,
        "empty",
      ),
    );
  if (state.statewide_only_votes && !view.county)
    target.append(
      element(
        "p",
        `The statewide total includes ${state.statewide_only_votes}, so the House districts add up to less than it.`,
        "empty",
      ),
    );
  if (contest?.county_privacy_masked && !view.county)
    target.append(
      element(
        "p",
        `${state.name} hides some small county counts for voter privacy. Counties with a hidden count are left out of this race's county detail, so they add up to less than the statewide total shown here.`,
        "empty",
      ),
    );
  if (countyBasis && !contest?.missing_counties)
    target.append(
      element(
        "p",
        "Named Senate candidates only. Percentages exclude write-ins; reported write-in tallies are shown separately for each county. Precinct reporting is not the percentage of all ballots counted.",
        "empty",
      ),
    );
  if (feed && collected)
    target.append(
      element(
        "p",
        "From the county's own results report, imported by hand. Write-ins are shown as one line.",
        "empty",
      ),
    );
  if (feed && !collected) {
    target.append(
      element(
        "p",
        (feed.acquisition === "certified"
          ? "CERTIFIED · The county election commission's Official Recapitulation, filed with the Secretary of State. "
          : feed.acquisition === "final"
            ? "FINAL · The county's canvass, read once; it is not checked again. "
            : feed.acquisition === "manual"
              ? "MANUAL SNAPSHOT · A new reviewed import is required to update these counts. "
              : feed.collection_status === "stale"
                ? "STALE SOURCE · Last accepted counts retained. "
                : "") +
          (feed.acquisition === "certified" || feed.acquisition === "manual"
            ? "Imported report observed: "
            : "Last successful check: ") +
          date(feed.last_success_at) +
          ". Report: " +
          (feed.report_generated_at
            ? date(feed.report_generated_at)
            : feed.report_date || "time unavailable") +
          ".",
        "empty",
      ),
    );
    if (feed.issue === "review_required")
      target.append(
        element(
          "p",
          "Changed scanned report requires review; these counts are from the last accepted file.",
          "empty",
        ),
      );
    if (feed.source_note)
      target.append(element("p", feed.source_note, "empty"));
    const scope = [];
    if (feed.absentee_scope === "excluded")
      scope.push("Absentee ballots excluded");
    else if (feed.absentee_scope === "included")
      scope.push("Absentee votes included");
    if (feed.affidavit_scope === "excluded")
      scope.push("Affidavit ballots excluded");
    if (scope.length) target.append(element("p", scope.join(" · "), "empty"));
    target.append(
      element(
        "p",
        feed.write_in_votes == null
          ? "Write-in tally not supplied."
          : `${feed.write_in_label || "Write-ins"}: ${number(feed.write_in_votes)} · excluded from named-candidate percentages.`,
        "empty",
      ),
    );
    if (feed.source_url) {
      const link = element("a", "Original county report ↗", "text-button");
      link.href = feed.source_url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      target.append(link);
    }
  }
  // A race decided by ranked-choice tabulation (Alaska's House race): tabs switch the
  // candidates, and the map, between each round of the tabulation and the precinct
  // first choices. A county or district has tabs where the state reports its rounds.
  const ranked = contest?.ranked_choice;
  const placeRounds = !ranked
    ? null
    : view.county
      ? ranked.counties?.[view.county]
      : ranked.rounds;
  const tab = placeRounds ? roundTab[race] || ranked.final_round : null;
  const shown = placeRounds && tab !== "first" ? placeRounds[tab - 1] : null;
  if (placeRounds) target.append(roundTabs(race, ranked, tab));
  if (shown) {
    const out = ranked.rounds[shown.round - 1].candidates
      .filter((c) => c.outcome === "eliminated")
      .map((c) => c.name)
      .join(", ");
    const note =
      shown.round === ranked.final_round
        ? `${ranked.elected} elected in the final round.`
        : `Round ${shown.round} of ${ranked.final_round}. ${out} eliminated after this round; their ballots pass to the next ranking.`;
    target.append(
      element(
        "p",
        `RANKED-CHOICE TABULATION · ${note} Shares are of the round's continuing ballots${view.county ? " here" : ""}.`,
        "ranked-choice",
      ),
    );
  }
  if (firstChoice && !shown)
    target.append(
      element(
        "p",
        ranked
          ? "First-choice votes · precinct results · CSV-listed candidates. The tabulation's first round differs slightly: it passes a write-in or a single skipped first ranking to the next ranking. Percentages use listed candidate votes; unlisted vote categories are excluded."
          : "First-choice votes · Round 1 · CSV-listed candidates. Later ranked-choice tabulations are not included. Percentages use listed candidate votes; unlisted vote categories are excluded.",
        "empty",
      ),
    );
  const leader = shown ? shown.candidates[0] : null;
  total.append(
    element(
      "span",
      shown
        ? `Continuing ballots · round ${shown.round}`
        : firstChoice
          ? "Listed first-choice candidate votes"
          : countyBasis
            ? "Named candidate votes · collected counties"
            : methodNames[view.method] + " · candidate votes",
    ),
    element(
      "strong",
      shown
        ? number(shown.continuing)
        : stats?.total == null
          ? "—"
          : number(stats.total),
    ),
  );
  const leadText = shown
    ? leader.outcome === "elected"
      ? `${leader.name} elected with ${(leader.share * 100).toFixed(1)}% of continuing ballots`
      : `${leader.name} leads round ${shown.round} with ${(leader.share * 100).toFixed(1)}%`
    : result.status === "awaiting_votes"
      ? "Awaiting reported votes"
      : result.status === "tie"
        ? "The leading candidates are tied"
        : !stats?.total
          ? "No reported votes among the collected named candidates"
          : `${stats.candidates[0].name} leads${firstChoice ? " among listed candidates in first-choice votes" : countyBasis && !view.county ? " within the collected counties" : ""}${stats.margin !== null ? " by " + number(stats.margin) + " votes" : ""}`;
  total.append(element("p", leadText));
  target.append(total);
  for (const candidate of shown ? shown.candidates : stats?.candidates || []) {
    const box = element("div", undefined, "candidate"),
      head = element("div", undefined, "candidate-head"),
      name = element("div", candidate.name, "candidate-name"),
      votes = element(
        "div",
        candidate.votes == null ? "—" : number(candidate.votes),
        "candidate-votes",
      );
    name.append(
      element(
        "div",
        (candidate.party || "Party unavailable") +
          (candidate.outcome && candidate.outcome !== "continuing"
            ? " · " + candidate.outcome
            : ""),
        "party",
      ),
    );
    votes.append(
      element(
        "span",
        candidate.share === null
          ? "—"
          : (candidate.share * 100).toFixed(1) + "%",
      ),
    );
    head.append(name, votes);
    const bar = element("div", undefined, "bar"),
      fill = element("i");
    fill.style.width = 100 * (candidate.share || 0) + "%";
    fill.style.background = colors[candidate.group];
    bar.append(fill);
    box.append(head, bar);
    if (candidate.outcome && candidate.outcome !== "continuing")
      box.dataset.outcome = candidate.outcome;
    target.append(box);
  }
  if (shown)
    target.append(
      element(
        "p",
        `Not continuing in round ${shown.round}: ${number(shown.exhausted)} exhausted ballots, ${number(shown.blanks)} blank, ${number(shown.overvotes)} overvoted.`,
        "empty",
      ),
    );
  if (state.method_note)
    target.append(element("p", state.method_note, "empty"));
  if (state.county_detail === false)
    target.append(
      element(
        "p",
        (state.methods || []).length > 1
          ? "Race totals only. County results are unavailable in this adapter."
          : "Race totals only. County results and vote-method breakdowns are unavailable in this adapter.",
        "empty",
      ),
    );
}
// The tabs of a seat held more than once: its regular race, then each special election
// or runoff, labelled as the election definition names them. Choosing one shows that race
// (view.race, so the address holds it). A seat with one race has none.
function variantTabs(code, race) {
  const seat = seatOf(code, race);
  const ids = (data.coverage[code] || [])
    .filter((id) => seatOf(code, id) === seat)
    .sort((a, b) => (b === seat) - (a === seat));
  if (ids.length < 2) return null;
  const tabs = element("div", undefined, "tabs variant-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "Elections for this seat");
  for (const id of ids) {
    const button = element("button", variantOf(code, id)?.tab || id);
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", String(id === race));
    button.dataset.race = id;
    button.addEventListener("click", () => {
      view.race = id;
      view.tab = tabOf(code, id);
      tabChosen = true;
      view.county = null;
      writeLocation();
      render();
    });
    tabs.append(button);
  }
  return tabs;
}
// The elections of the office, on the national panel or one state's: the regular one, then each
// kind of special election or runoff held. Choosing one redraws the map for it.
function electionTabBar(only) {
  const { base, labels } = electionTabs(only);
  if (!labels.length) return null;
  // A state with one election of the office (Florida's and Ohio's special Senate seats) has
  // nothing to switch between: no bar.
  if (only) {
    const regular = (data.coverage[only] || []).some(
      (id) => inOffice(seatOf(only, id)) && !tabOf(only, id),
    );
    if (labels.length + (regular ? 1 : 0) < 2) return null;
  }
  const tabs = element("div", undefined, "tabs variant-tabs election-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "Election shown on the map");
  for (const label of [null, ...labels]) {
    const button = element("button", label || base);
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", String(view.tab === label));
    button.dataset.tab = label || "";
    button.addEventListener("click", () => {
      // In a state the open seat stays open: it moves to its race of the chosen election.
      const seat = only ? seatOf(only, raceFor(only)) : null;
      view.tab = label;
      tabChosen = true;
      view.race = only ? raceInTab(only, seat) || seat : null;
      view.county = null;
      writeLocation();
      render();
    });
    tabs.append(button);
  }
  return tabs;
}
// The round tabs of a ranked-choice race: each round of the tabulation, then the
// precinct first choices. The choice is kept per race while the page is open.
function roundTabs(race, ranked, tab) {
  const tabs = element("div", undefined, "tabs round-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "Ranked-choice rounds");
  for (const value of [...ranked.rounds.map((r) => r.round), "first"]) {
    const button = element(
      "button",
      value === "first"
        ? "First choices"
        : value === ranked.final_round
          ? `Round ${value} · final`
          : `Round ${value}`,
    );
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", String(value === tab));
    button.dataset.round = String(value);
    button.addEventListener("click", () => {
      roundTab[race] = value;
      render();
    });
    tabs.append(button);
  }
  return tabs;
}
function renderMetadata() {
  const national = view.scope === "US",
    state = national ? null : data.states[view.scope],
    publication = state?.publication,
    manual = state?.acquisition?.method === "manual",
    official = publication?.status === "official",
    // Races a state has not certified (a recount) stay unofficial inside an official state.
    pending = official
      ? (publication.attestation?.pending_contests || []).map(shortId)
      : [],
    pendingNote = publication?.attestation?.pending_note,
    anyManual = Object.values(data.states).some(
      (s) => s.acquisition?.method === "manual",
    ),
    anyOfficial = Object.values(data.states).some(
      (s) => s.publication?.status === "official",
    );
  const test =
    data.mode === "demo" ||
    (national
      ? Object.values(data.states).some((s) => s.publication?.status === "test")
      : publication?.status === "test");
  $("publication-status").textContent =
    data.mode === "demo"
      ? "SIMULATED DEMO"
      : test
        ? "TEST PUBLICATIONS"
        : publication
          ? official
            ? pending.length
              ? "OFFICIAL RESULTS · " + pending.join(", ") + " PENDING"
              : "OFFICIAL RESULTS"
            : manual
              ? "UNOFFICIAL · MANUAL SNAPSHOT"
              : "UNOFFICIAL RETURNS"
          : national
            ? "OFFICIAL-SOURCE RETURNS"
            : "AWAITING PUBLICATION";
  $("published-time").textContent = national
    ? "Each state publishes independently"
    : publication
      ? "Published " +
        date(publication.published_at) +
        (publication.votes_changed_at
          ? " · votes last changed " + date(publication.votes_changed_at)
          : "")
      : "Awaiting a validated state release";
  $("notice").textContent = stale
    ? "Refresh failed. Showing the last successful snapshot; displayed results may be stale."
    : data.mode === "demo"
      ? "SIMULATED DEMO — All vote counts and candidate names are examples."
      : test
        ? "TEST DATA — These publications are for pipeline validation. Do not interpret them as live Election Day returns."
        : official
          ? "Official results as certified by the state" +
            (publication.attestation?.certified_on
              ? " on " + publication.attestation.certified_on
              : "") +
            (pending.length
              ? ", except " +
                pending.join(", ") +
                (pendingNote ? " (" + pendingNote + ")" : "") +
                ", which " +
                (pending.length > 1 ? "are" : "is") +
                " not certified yet and may change"
              : "") +
            ". A party lead is not a race call."
          : manual
            ? "Manually imported results from official sources. Source report: " +
              date(publication?.source_modified_at) +
              ". Results update when a new file is imported. A party lead is not a race call."
            : "Unofficial returns from official election sources. A party lead is not a race call. Gray and patterned regions are explained in the legend." +
              (national && anyManual
                ? " Includes manually updated states; select a state for its report timestamp."
                : "") +
              (national && anyOfficial
                ? " States whose results are certified show their official results."
                : "");
  $("results-note").textContent =
    "Reported candidate votes are not ballot turnout. " +
    (official
      ? pending.length
        ? "These are the state's certified official results, except " +
          pending.join(", ") +
          ", which " +
          (pending.length > 1 ? "are" : "is") +
          " unofficial until the state certifies."
        : "These are the state's certified official results."
      : "These are unofficial returns; no projections or race calls.");
  if (
    (national &&
      Object.values(data.states).some(
        (s) => s.vote_basis === "first_choice_listed_candidates",
      )) ||
    state?.vote_basis === "first_choice_listed_candidates"
  )
    $("notice").textContent +=
      " Alaska shows first-choice votes for CSV-listed candidates; a race decided by ranked-choice tabulation also shows its rounds. Unlisted vote categories are not included.";
  const partialStates = (
    national
      ? Object.values(data.states).filter(
          (s) => s.county_collection && !s.county_collection.complete,
        )
      : state?.county_collection && !state.county_collection.complete
        ? [state]
        : []
  ).map((s) => s.name || s.state);
  if (partialStates.length)
    $("notice").textContent +=
      ` ${partialStates.join(" and ")} ${partialStates.length > 1 ? "have" : "has"} partial county collection. The national map does not assign ${partialStates.length > 1 ? "them" : "it"} a statewide party lead; select the state to inspect collected counties.`;
  $("notice").classList.toggle("alert", stale || test);
  showConnection();
  $("observed-time").textContent = national
    ? "Per-state timestamps"
    : date(publication?.first_observed_at);
  $("publication-id").textContent = national
    ? "Independent state releases"
    : publication?.publication_id || "None yet";
  $("source-link").textContent = national
    ? "Official state election agencies ↗"
    : state.name + " election results ↗";
  $("source-link").href = national
    ? "https://www.fec.gov/introduction-campaign-finance/election-results-and-voting-information/"
    : state.source_page;
}
function showConnection() {
  const manual =
    view.scope !== "US" &&
    data?.states[view.scope]?.acquisition?.method === "manual";
  $("connection").textContent = stale
    ? "Refresh failed · stale view"
    : !autoRefresh
      ? "Automatic updates paused"
      : manual
        ? "Connected · results updated manually"
        : "Updated " + new Date().toLocaleTimeString();
}
function renderControls() {
  const national = view.scope === "US",
    state = data.states[view.scope];
  const aggregate =
    !national && state.county_detail === false && view.office !== "house";
  if (aggregate) view.county = null;
  $("page-title").textContent = national ? "United States" : state.name;
  document.title = `${national ? "United States" : state.name} · ${offices[view.office]} · 2026 Results`;
  for (const b of document.querySelectorAll("[data-office]"))
    b.setAttribute("aria-selected", String(b.dataset.office === view.office));
  $("scope").value = view.scope;
  $("national").hidden = national;
  $("overview").hidden = national || !view.county;
  $("overview").textContent = state?.county_collection
    ? "Collected county totals"
    : "Statewide results";
  $("map-title").textContent =
    `${offices[view.office]} · ${national ? "National results" : view.office === "house" ? "District results" : aggregate ? "State totals · county detail unavailable" : state.local_unit === "house_district" ? "House district results" : "County results"}`;
  $("map-description").textContent = national
    ? "Select a covered state to explore its returns."
    : state.county_collection
      ? "County colors show named-candidate leads in collected reports. Patterned counties are outside collection or unavailable; stale sources have dashed borders."
      : state.vote_basis === "first_choice_listed_candidates"
        ? "Color shows the first-choice leader among CSV-listed candidates. A race decided by ranked-choice tabulation lists its rounds with the results."
        : "Color shows the leading candidate’s party, not a race call.";
  // A ranked-choice race at a selected round: the map follows the round where the
  // state reports it for each place shown.
  const shownRace = national ? null : raceFor(view.scope);
  const round = national
    ? null
    : selectedRound(state.races?.[shownRace], shownRace);
  if (round)
    $("map-description").textContent =
      view.office !== "house" && !state.races[shownRace].ranked_choice.counties
        ? `Colors show first choices: ${state.name} reports this race’s ranked-choice rounds statewide only.`
        : `Color shows each place’s leader in ranked-choice round ${round}.`;
  const methods = national ? ["total_votes"] : state.methods || ["total_votes"];
  if (!methods.includes(view.method)) view.method = "total_votes";
  $("method").replaceChildren(
    ...methods.map((m) => new Option(methodNames[m], m)),
  );
  $("method").value = view.method;
  $("method").disabled = national;
  const options = currentFeatures.filter((f) =>
    national
      ? view.office === "house"
        ? isSeat(f.state, f.id)
        : !!data.coverage[f.id]
      : view.office !== "house" || seatsFor(view.scope).includes(f.id),
  );
  $("area").replaceChildren(
    new Option(
      national
        ? "Select a covered area…"
        : view.office === "house"
          ? "Select a district…"
          : data.states[view.scope]?.local_unit === "town"
            ? "Select a town…"
            : data.states[view.scope]?.local_unit === "house_district"
              ? "Select a House district…"
              : "Select a county…",
      "",
    ),
    ...options
      .slice()
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((f) => new Option(f.name, f.id)),
  );
  $("area").value = national
    ? ""
    : view.office === "house"
      ? seatOf(view.scope, raceFor(view.scope))
      : view.county || "";
  $("area").disabled = aggregate;
  const unopposed = Object.keys(data.coverage).flatMap(uncontestedFor).length;
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  $("coverage-label").textContent = national
    ? `${plural(Object.keys(data.coverage).length, "state")} covered · ${plural(Object.keys(data.coverage).flatMap(seatsFor).length, "race")} for this office${unopposed ? ` (${unopposed} uncontested)` : ""}`
    : state.county_collection && view.office === "senate"
      ? `${state.name} · ${state.county_collection.with_results}/${state.county_collection.expected} counties with accepted counts`
      : `${state.name} · ${plural(racesFor(view.scope).length, "covered race")} for this office${uncontestedFor(view.scope).length ? ` · ${uncontestedFor(view.scope).length} unopposed` : ""}`;
  const list = $("race-list");
  list.replaceChildren();
  if (!national && view.office === "house")
    for (const id of seatsFor(view.scope)) {
      const active = id === seatOf(view.scope, raceFor(view.scope));
      const b = element(
        "button",
        uncontestedFor(view.scope).includes(id) ? `${id} · unopposed` : id,
        active ? "active" : "",
      );
      b.dataset.seat = id;
      b.setAttribute("aria-pressed", String(active));
      b.addEventListener("click", () => {
        view.race = id;
        view.county = null;
        writeLocation();
        render();
      });
      list.append(b);
    }
}
// Rendering replaces the map's regions and the panel's buttons. The control that had focus is
// found again by what it stands for (its id or data attribute) and given focus back; one that
// no longer exists (a state's region after moving into the state) hands focus to the results.
const focusKeys = ["id", "tab", "race", "round", "office", "card", "seat"];
function focusKey() {
  const a = document.activeElement;
  if (!a || a === document.body) return null;
  if (a.id) return "#" + a.id;
  for (const key of focusKeys)
    if (a.dataset?.[key] !== undefined)
      return `${a.tagName.toLowerCase()}[data-${key}=${JSON.stringify(a.dataset[key])}]`;
  return null;
}
function restoreFocus(selector) {
  if (!selector) return;
  const a = document.activeElement;
  if (a && a !== document.body && a.isConnected) return;
  const target = document.querySelector(selector) || $("result-title");
  try {
    target.focus({ preventScroll: true });
  } catch {
    // An element that cannot take focus: leave focus where the browser put it.
  }
}
// Tabs follow the ARIA pattern: one tab stop per tab list (the selected tab), arrow keys move
// between tabs.
function rovingTabs() {
  for (const list of document.querySelectorAll('[role="tablist"]')) {
    const tabs = [...list.querySelectorAll('[role="tab"]')];
    const selected =
      tabs.find((t) => t.getAttribute("aria-selected") === "true") || tabs[0];
    for (const t of tabs) t.tabIndex = t === selected ? 0 : -1;
  }
}
// A screen reader hears which race is shown when it changes, not the whole panel on every poll.
function announce() {
  const text = [
    $("result-title").textContent,
    $("result-subtitle").textContent,
    $("result-runoff").hidden ? "" : $("result-runoff").textContent,
  ]
    .filter(Boolean)
    .join(", ");
  if (text !== announced) {
    announced = text;
    $("announce").textContent = text;
  }
}
function render() {
  if (!data) return;
  const focus = focusKey();
  // The tabs are the country's, or the open state's.
  const only = view.scope === "US" ? undefined : view.scope;
  if (view.tab && !electionTabs(only).labels.includes(view.tab))
    view.tab = null;
  drawMap();
  renderControls();
  renderMetadata();
  if (view.scope === "US") renderNationalPanel();
  else renderStatePanel();
  rovingTabs();
  announce();
  restoreFocus(focus);
}
async function refresh() {
  if (fetching) return;
  fetching = true;
  try {
    const response = await fetch("/api/national", {
      cache: "no-store",
      headers: etag ? { "If-None-Match": etag } : {},
      signal: AbortSignal.timeout(10000),
    });
    let changed = stale;
    if (response.status !== 304) {
      if (!response.ok) throw Error("API unavailable");
      const fresh = await response.json();
      if (!fresh.states || !fresh.calendar || !fresh.coverage)
        throw Error("Invalid snapshot");
      data = fresh;
      etag = response.headers.get("etag");
      changed = true;
    }
    // A new national snapshot drops the open state's detail; loadState merges it back in.
    if (view.scope !== "US") changed = (await loadState(view.scope)) || changed;
    stale = false;
    // An unchanged poll redraws nothing, so focus, scroll and a screen reader are left alone.
    if (changed) render();
    else showConnection();
  } catch (error) {
    stale = true;
    if (data) renderMetadata();
    else {
      $("notice").textContent =
        "Published results are unavailable. Retrying automatically. This is not a zero-vote report.";
      $("notice").classList.add("alert");
      $("connection").textContent = "Data unavailable";
    }
  } finally {
    fetching = false;
  }
}
async function start() {
  try {
    const response = await fetch("/us-map.json");
    if (!response.ok) throw Error("Map unavailable");
    geometry.US = await response.json();
    await refresh();
    if (!data) throw Error("Results unavailable");
    $("scope").append(
      ...geometry.US.states
        .slice()
        .sort((a, b) => a.name.localeCompare(b.name))
        .map((f) => {
          const o = new Option(f.name, f.id);
          o.disabled = !data.coverage[f.id];
          return o;
        }),
    );
    readLocation();
    if (view.scope !== "US") await loadDetail(view.scope);
    if (view.scope === "US" || (await loadGeometry(view.scope))) render();
  } catch (error) {
    $("notice").textContent = "Unable to load the dashboard. Refresh to retry.";
  }
  // Results update every 15 seconds unless the reader pauses them (WCAG 2.2.2).
  setInterval(() => autoRefresh && refresh(), 15000);
}
for (const b of document.querySelectorAll("[data-office]"))
  b.addEventListener("click", () => {
    view.office = b.dataset.office;
    view.race = null;
    view.tab = null;
    tabChosen = false;
    view.county = null;
    zoom = 1;
    writeLocation();
    render();
  });
$("scope").addEventListener("change", () => {
  const code = $("scope").value;
  if (code === "US") {
    view.scope = "US";
    view.race = null;
    view.county = null;
    zoom = 1;
    writeLocation();
    render();
  } else selectState(code);
});
$("national").addEventListener("click", () => {
  view.scope = "US";
  view.race = null;
  view.county = null;
  zoom = 1;
  writeLocation();
  render();
});
$("overview").addEventListener("click", () => {
  view.county = null;
  writeLocation();
  render();
});
$("area").addEventListener("change", () => {
  const feature = currentFeatures.find((f) => f.id === $("area").value);
  if (feature) activateFeature(feature);
});
$("method").addEventListener("change", () => {
  view.method = $("method").value;
  render();
});
$("refresh").addEventListener("click", refresh);
$("auto-refresh").addEventListener("click", () => {
  autoRefresh = !autoRefresh;
  $("auto-refresh").textContent = autoRefresh
    ? "Pause automatic updates"
    : "Resume automatic updates";
  if (autoRefresh) refresh();
  else showConnection();
});
// The skip link moves focus to the results without touching the address, which holds the view.
document.querySelector(".skip-link").addEventListener("click", (e) => {
  e.preventDefault();
  $("result-title").focus();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") $("tooltip").hidden = true;
  const tab = e.target.closest?.('[role="tab"]');
  if (!tab) return;
  const tabs = [...tab.parentElement.querySelectorAll('[role="tab"]')];
  const i = tabs.indexOf(tab);
  const next = {
    ArrowRight: tabs[(i + 1) % tabs.length],
    ArrowLeft: tabs[(i - 1 + tabs.length) % tabs.length],
    Home: tabs[0],
    End: tabs[tabs.length - 1],
  }[e.key];
  if (!next) return;
  e.preventDefault();
  next.focus();
  next.click();
});
// Light or dark: the system setting until the reader picks one, which is kept (theme.js).
const darkQuery = window.matchMedia?.("(prefers-color-scheme: dark)");
const isDark = () =>
  (document.documentElement.dataset.theme ||
    (darkQuery?.matches ? "dark" : "light")) === "dark";
const showTheme = () =>
  $("theme-toggle").setAttribute("aria-pressed", String(isDark()));
$("theme-toggle").addEventListener("click", () => {
  const theme = isDark() ? "light" : "dark";
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem("theme", theme);
  } catch {
    // Storage blocked: the choice lasts until the page is closed.
  }
  showTheme();
});
darkQuery?.addEventListener?.("change", showTheme);
showTheme();
for (const [id, change] of [
  ["zoom-in", 1.4],
  ["zoom-out", 1 / 1.4],
  ["reset-map", 0],
])
  $(id).addEventListener("click", () => {
    zoom = change ? Math.max(1, Math.min(5, zoom * change)) : 1;
    drawMap();
  });
async function restoreLocation() {
  readLocation();
  zoom = 1;
  if (view.scope !== "US") await loadDetail(view.scope);
  if (view.scope === "US" || (await loadGeometry(view.scope))) render();
}
window.addEventListener("popstate", restoreLocation);
window.addEventListener("hashchange", restoreLocation);
start();
