"""County bundles built by hand: a county's saved report taken into its state's bundle, a
source's import zip converted to a bundle, Mississippi's House districts turned on.

Each runs offline in the current release's image, on a source the catalog holds enabled
and public (or, for ``convert_import``, paused).
"""

import json

from election_pipeline.deployment import catalog, containers
from election_pipeline.deployment.control import live_results


def import_county(path, county, report, review, prod, config, name=None):
    """Take a county's saved report (``report``: a file, or {role: file} for a county that posts
    several) into its state's bundle: Mississippi's unless ``name`` is another source."""
    from election_pipeline.county_import import selected
    from election_pipeline.states import STATES

    name = name or STATES["MS"].source_id
    with catalog.locked(path):
        value = catalog.read(path)
        entry = value["sources"][name]
        if not entry["enabled"] or not entry["public"]:
            raise ValueError(f"{name} must be enabled and public")
        selected(catalog.configured()[name], county)
        return json.loads(
            containers.import_county(
                value["release"]["image_id"], name, prod, config, county, report, review
            )
        )


def convert_import(path, name, prod, config):
    """Build a source's county bundle from the import zip it holds, offline in the release image.

    The source must be paused, so the worker cannot collect while its first bundle is made, and
    must be an HTTP source (``deploy set-acquisition`` first). Nothing is published: the next run
    parses the bundle, which must give the results the zip did."""
    with catalog.locked(path):
        value = catalog.read(path)
        entry = value["sources"][name]
        if not entry["enabled"] or entry["acquisition"] != "http" or not entry.get("paused"):
            raise ValueError("Convert a paused HTTP source (deploy set-acquisition, then pause)")
        # A zip imported by hand has no collector state: the live publication names its snapshot.
        live = live_results(prod).get(name)
        named = ["--raw-sha256", live[1]] if live and live[1] else []
        return json.loads(
            containers.offline_command(
                value["release"]["image_id"],
                prod,
                config,
                ["convert-import", "--source", name, *named],
            )
        )


def ms_house(path, enabled, allow_missing, prod, config):
    """Turn Mississippi's House districts on (checked) or off, offline in the release image."""
    from election_pipeline.states import STATES

    name = STATES["MS"].source_id
    with catalog.locked(path):
        value = catalog.read(path)
        entry = value["sources"][name]
        if not entry["enabled"] or not entry["public"]:
            raise ValueError("Mississippi must be enabled and public")
        arguments = ["--enable" if enabled else "--disable"]
        for county in allow_missing:
            arguments += ["--allow-missing", county]
        return json.loads(
            containers.offline_command(
                value["release"]["image_id"],
                prod,
                config,
                ["ms-house", "--source", name, *arguments],
            )
        )
