"""Operator edits of the catalog: pause, mark final or unofficial, move a source to the
acquisition mode the election definition declares, or apply a plan of edits.

Each one changes the catalog under its lock and touches nothing else; none of them starts a
job or reads the database.
"""

import json

from election_pipeline.deployment import catalog

MANUAL_KEYS = (
    "manual_max_age_seconds",
    "manual_final",
    "manual_final_counties",
    "manual_candidate",
)
EDITABLE_KEYS = frozenset(
    {"acquisition", "paused", "final"}
    | {"manual_max_age_seconds", "manual_final", "manual_final_counties"}
)
# What a source's entry holds once it has been prepared, published or imported by hand. An
# entry with any of these has history in the database that its name is the key to.
HISTORY_KEYS = frozenset(
    {"candidate_id", "publication_id", "published_at", "manual_candidate", "manual_snapshot"}
)


def pause(path, name, paused):
    """Stop or restart collecting a source; its last publication stays served either way.
    Resuming also clears ``final``: a collected source is no longer done. A source certified
    with races still pending (see ``certify``) goes back to unofficial collection, so its
    recounted results can land and the whole state be certified again."""

    def change(value):
        entry = value["sources"][name]
        if paused:
            entry["paused"] = True
        else:
            entry.pop("paused", None)
            entry.pop("final", None)
            if entry.pop("pending_contests", None):
                entry["status"] = "unofficial"

    catalog.update(path, change)
    return {"outcome": "paused" if paused else "resumed", "source_id": name}


def set_acquisition(path, name):
    """Move a source's catalog entry to the acquisition mode the election definition declares.

    A release can change how a source is acquired (New Jersey: a hand-imported zip, then its
    counties polled). The catalog holds what a deployment does and nothing else edits that
    field, so this does, and only to what the definition says:

    * to ``http``: the entry must be enabled, and it is left **paused**, so the release collects
      nothing until ``deploy resume``; its last publication stays served, and the keys that
      belong to manual sources are dropped;
    * to ``manual``: the entry must be paused or disabled; it gets the definition's freshness
      limit and final flag, and loses its pause.
    """
    declared = catalog.acquisition().get(name)
    if declared is None:
        raise ValueError(f"{name} is not in the election definition")

    def change(value):
        entry = value["sources"][name]
        if entry["acquisition"] == declared.mode:
            raise ValueError(f"{name} is already {declared.mode} in the catalog")
        if declared.mode == "http":
            if not entry["enabled"]:
                raise ValueError("A disabled source is configured when it is registered")
            for key in MANUAL_KEYS:
                entry.pop(key, None)
            entry.update(acquisition="http", paused=True)
        else:
            if entry["enabled"] and not entry.get("paused"):
                raise ValueError("Pause the source before it goes back to manual import")
            entry.pop("paused", None)
            entry.pop("final", None)
            entry.update(
                acquisition="manual",
                manual_max_age_seconds=declared.max_age_seconds or 21600,
                manual_final=declared.final is True,
            )

    catalog.update(path, change)
    entry = catalog.read(path)["sources"][name]
    return {
        "outcome": "acquisition_set",
        "source_id": name,
        "acquisition": entry["acquisition"],
        "paused": entry.get("paused", False),
    }


def edited_catalog(value, operations):
    """``value`` with the plan's operations applied to its sources, checked as a whole.

    Each operation is a dict with ``op`` and ``source``:

    * ``set`` (``values``) and ``unset`` (``keys``) change only keys that no other command owns
      (``EDITABLE_KEYS``); ``public``, ``enabled`` and ``status`` move through the dashboard,
      ``register``, ``disable`` and ``certify``, and receipts are written by what makes them;
    * ``add`` registers a configured source as ``register`` does;
    * ``remove`` and ``rename`` need a disabled, private entry with no history, since the
      source's name is what its snapshots and publications are stored under.

    The result must pass ``catalog.validate``, so no edit can leave a catalog the dashboard
    and worker would refuse.
    """
    result = json.loads(json.dumps(value))
    sources = result["sources"]
    for step in operations:
        op, name = step.get("op"), step.get("source")
        if op not in ("set", "unset", "add", "remove", "rename") or not isinstance(name, str):
            raise ValueError(
                f"Each operation needs an op (set, unset, add, remove, rename) and a source: {step}"
            )
        extra = set(step) - {
            "op",
            "source",
            {"set": "values", "unset": "keys", "rename": "to"}.get(op, ""),
        }
        if extra:
            raise ValueError(f"{op} {name}: unexpected {sorted(extra)}")
        if op == "add":
            if name in sources:
                raise ValueError(f"{name} is already in the catalog")
            if catalog.configured().get(name) is None:
                raise ValueError(f"{name} is not a configured source")
            sources[name] = {
                "acquisition": "http",
                "enabled": False,
                "public": False,
                "status": "unofficial",
            }
            continue
        entry = sources.get(name)
        if entry is None:
            raise ValueError(f"{name} is not in the catalog")
        if op in ("set", "unset"):
            keys = step.get("values" if op == "set" else "keys")
            if not keys or not set(keys) <= EDITABLE_KEYS:
                refused = sorted(set(keys or ()) - EDITABLE_KEYS)
                raise ValueError(
                    f"{op} {name}: name keys among {sorted(EDITABLE_KEYS)}"
                    + (f"; {refused} are changed by their own commands" if refused else "")
                )
            if op == "set":
                entry.update(step["values"])
            else:
                for key in keys:
                    entry.pop(key, None)
            continue
        if entry["enabled"] or entry["public"] or HISTORY_KEYS & set(entry):
            raise ValueError(
                f"{op} {name}: only a disabled, private entry with no history can {op}; "
                "its name keys the stored snapshots and publications"
            )
        if op == "remove":
            del sources[name]
        else:
            target = step.get("to")
            if not isinstance(target, str) or target in sources:
                raise ValueError(f"rename {name}: 'to' must be a name not in the catalog")
            sources[target] = sources.pop(name)
    return catalog.validate(result)


def changed_entries(before, after):
    return {
        name: {"before": before["sources"].get(name), "after": after["sources"].get(name)}
        for name in sorted(set(before["sources"]) | set(after["sources"]))
        if before["sources"].get(name) != after["sources"].get(name)
    }


def edit_catalog(path, operations, *, apply=False):
    """Plan, and with ``apply`` make, an edit of the catalog's sources (see ``edited_catalog``).

    Without ``apply`` nothing is written: the result shows each changed entry before and
    after, so the plan can be read before it is run. ``drift`` names the edited sources whose
    acquisition then differs from the election definition's, which the monitor would report.
    """
    declared = catalog.acquisition()
    changes = {}

    def change(value):
        after = edited_catalog(value, operations)
        changes.update(changed_entries(value, after))
        value["sources"] = after["sources"]

    if not operations:
        raise ValueError("The plan has no operations")
    value = catalog.read(path)
    change(value)
    if apply and changes:
        # Run again under the catalog's lock: the plan applied is the plan checked, on the
        # catalog as it is then.
        changes.clear()
        catalog.update(path, change)
    drift = sorted(
        name
        for name, pair in changes.items()
        if pair["after"]
        and name in declared
        and pair["after"]["acquisition"] != declared[name].mode
    )
    return {
        "outcome": ("edited" if apply else "dry_run") if changes else "unchanged",
        "changes": changes,
        **({"drift": drift} if drift else {}),
    }


def mark_final(path, name):
    """Record that a paused collected source's results are final until the state certifies
    (Mississippi, every county certified before the statewide canvass): its pause is then
    no reminder. Certifying it later is unchanged; resuming clears the mark."""

    def change(value):
        entry = value["sources"][name]
        if not entry.get("paused") or entry["acquisition"] != "http":
            raise ValueError("Only a paused HTTP source can be marked final; pause it first")
        entry["final"] = True

    catalog.update(path, change)
    return {"outcome": "marked_final", "source_id": name}


def mark_unofficial(path, name):
    """Label a source that was brought up as ``test`` as the state's unofficial results.

    Only ``test`` moves, and only to ``unofficial``: an official source stays official.
    The worker's next run publishes its current snapshot again under the new status.
    """

    def change(value):
        entry = value["sources"][name]
        if entry["status"] != "test":
            raise ValueError(f"{name} is {entry['status']}, not test")
        entry["status"] = "unofficial"

    catalog.update(path, change)
    return {"outcome": "marked_unofficial", "source_id": name}


def county_final(path, county):
    """Record that a Mississippi county's reviewed manual snapshot is its last before the
    state certifies (its official report is posted): the monitor stops reminding that it
    is over six hours old. A later reviewed import is still possible."""
    from election_pipeline.county_import import selected
    from election_pipeline.states import STATES

    name = STATES["MS"].source_id
    selected(catalog.configured()[name], county)

    def change(value):
        entry = value["sources"][name]
        entry["manual_final_counties"] = sorted({*entry.get("manual_final_counties", []), county})

    catalog.update(path, change)
    return {"outcome": "county_final", "source_id": name, "county": county}
